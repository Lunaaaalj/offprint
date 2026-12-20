"""Take the papers of a Zotero collection to the Kindle: one pass, and the loop around it.

For each new or changed item: resolve → convert → send if it passed QA, or queue it for review →
tell Zotero. Every step is saved before the next, so a pass that stops halfway goes on from there.
Whatever goes wrong with one paper is recorded, and tried again later. It never stops the others:
this runs unattended, and a paper that can't be handled would block all that come after it.
"""

import contextlib
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from offprint.delivery import AlreadySent, Delivery, DeliveryError
from offprint.ir import Meta
from offprint.review import ReviewError, ReviewQueue
from offprint.sources import ArxivId, Doi, Resolution, SourceError
from offprint.zotero.api import EPUB_TYPE
from offprint.zotero.config import ZoteroConfig
from offprint.zotero.errors import ZoteroApiError, ZoteroError
from offprint.zotero.library import ZoteroItem, read_collection
from offprint.zotero.state import ItemState, State, has_changed, paper_name, paper_names, pdf_prints

if TYPE_CHECKING:
    from offprint.pipeline import Conversion

_TIERS = ("latex", "jats", "pdf", "ml")
_FIRST_RETRY = 3600.0
_LAST_RETRY = 24 * 3600.0
_MIN_INTERVAL = 60
_PATIENCE = 2
"""How many tries wait for what may be over later, before making do with a PDF."""

type Report = Callable[[str], None]


class WriteBack(Protocol):
    """What `ZoteroApi` does, for a pass to call."""

    def set_status(self, item: str, status: str | None) -> None: ...

    def create_attachment(self, parent: str, name: str, content_type: str) -> str: ...

    def upload(self, attachment: str, file: Path) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Stages:
    """The rest of offprint, as this uses it. Tests put their own here."""

    resolve: Callable[[str, bool], Resolution]
    """Looks an identifier up. With `True`, it asks again and doesn't use the cache."""
    convert: Callable[..., "Conversion"]
    send: Callable[[Path], Delivery | None] | None
    """Emails a book that passed QA, or raises `DeliveryError`. `None` leaves books unsent."""
    queue: ReviewQueue
    api: WriteBack | None = None
    """`None` without a Zotero key: nothing is written back."""
    now: Callable[[], float] = time.time


def retry_delay(attempts: int) -> float:
    """An hour after the first failure, then twice as long each time, up to a day. Pure."""
    return min(_FIRST_RETRY * 2 ** max(attempts - 1, 0), _LAST_RETRY)


def parse_interval(text: str) -> float:
    """`30s`, `10m` or `2h` in seconds. At least a minute: every pass copies the database. Pure."""
    found = re.fullmatch(r"(\d+)\s*([smh])", text.strip())
    seconds = int(found.group(1)) * {"s": 1, "m": 60, "h": 3600}[found.group(2)] if found else 0
    if seconds < _MIN_INTERVAL:
        raise ValueError(f"{text!r} isn't an interval of at least a minute, such as 10m or 1h")
    return float(seconds)


@contextlib.contextmanager
def only_one(work_dir: Path) -> Iterator[None]:
    """Let one `watch` run at a time: two would send the same papers. Ends with the process."""
    work_dir.mkdir(parents=True, exist_ok=True)
    with (work_dir / "lock").open("w") as handle:
        try:
            import fcntl
        except ModuleNotFoundError:  # Windows has no flock. The state file still avoids repeats.
            yield
            return
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ZoteroError("another `offprint watch` is running") from None
        yield


class Watcher:
    def __init__(
        self, collection: str, config: ZoteroConfig, stages: Stages, report: Report
    ) -> None:
        self._collection = collection
        self._config = config
        self._stages = stages
        self.report = report
        self._state = State(config.work_dir / "state.json")

    def waiting(self) -> tuple[ZoteroItem, ...]:
        """The items a pass would convert or send. Changes nothing."""
        items = read_collection(self._config.data_dir, self._collection)
        return tuple(item for item in items if self._is_new(item) or self._is_unsent(item))

    def run_pass(self) -> None:
        """Go through the collection once."""
        for item in read_collection(self._config.data_dir, self._collection):
            try:
                self._handle(item)
            except ZoteroError:
                raise  # The state can't be saved, so going on could send papers twice.
            except Exception as error:
                self.report(f"{item.title}: {_describe(error)}")

    def _is_new(self, item: ZoteroItem) -> bool:
        state = self._state.get(item.key)
        if state is None or has_changed(item, state):
            return True
        if state.outcome == "unsent" and not (state.epub and Path(state.epub).is_file()):
            return True  # Its book is gone. Make it again.
        return state.outcome == "failed" and self._stages.now() >= state.retry_at

    def _is_unsent(self, item: ZoteroItem) -> bool:
        state = self._state.get(item.key)
        due = state is not None and self._stages.now() >= state.retry_at
        return due and state is not None and state.outcome == "unsent"

    def _handle(self, item: ZoteroItem) -> None:
        if self._is_new(item):
            self._convert(item)
        state = self._state.get(item.key)
        assert state is not None
        if state.outcome == "review":
            self._pick_up_repair(item, state)
        elif self._stages.send is not None and self._is_unsent(item):
            self._send(item, state)
        self._note_names(item)
        self._write_back(item)

    def _note_names(self, item: ZoteroItem) -> None:
        """Remember an identifier the item got later, so that it can lose the first one."""
        state = self._state.get(item.key)
        assert state is not None
        if new := [name for name in paper_names(item) if name not in state.names]:
            self._state.change(item.key, names=(*state.names, *new))

    # Making the book

    def _convert(self, item: ZoteroItem) -> None:
        before = self._state.get(item.key)
        again = before is not None and not has_changed(item, before)
        fresh = ItemState(
            names=paper_names(item),
            pdfs=pdf_prints(item),
            from_pdf=True,
            outcome="failed",
            title=item.title,
            attempts=before.attempts if before and again else 0,
            tagged=before.tagged if before else None,
        )
        try:
            conversion, made_from = self._make_book(item, fresh.attempts)
        except Exception as error:
            self._fail(item, fresh, _describe(error))
            return
        fresh = replace(
            fresh,
            epub=str(conversion.path),
            from_pdf=made_from is None,
            made_from=made_from,
            attempts=0,
        )
        if conversion.report.verdict == "review":
            try:
                entry = self._stages.queue.capture(conversion)
            except Exception as error:
                self._fail(item, fresh, _describe(error))
                return
            checks = ", ".join(entry.failed_checks)
            message = f"needs review ({checks}): offprint review show {entry.id}"
            self._state.put(
                item.key, replace(fresh, outcome="review", review_id=entry.id, message=message)
            )
            self.report(f"{item.title}: {message}")
            return
        with contextlib.suppress(ReviewError, OSError):
            self._stages.queue.resolve(conversion)
        self._send(item, self._state.put(item.key, replace(fresh, outcome="unsent")))

    def _make_book(self, item: ZoteroItem, attempts: int) -> tuple["Conversion", str | None]:
        """Convert the best source that works: what the resolver finds, then the item's PDF.

        If something went wrong that may be over later, there may be a better source than a PDF,
        so the first tries wait for it. Returns the conversion, and the identifier it came from,
        or `None` for the item's PDF.
        """
        from offprint.pipeline import ConvertError

        outdir = self._config.work_dir / "books" / item.key
        reasons: list[str] = []
        best, registry, wait = self._resolve(item, reasons)
        if best is not None and not (wait and attempts < _PATIENCE):
            try:
                return self._stages.convert(_spell(best), outdir), paper_name(best)
            except ConvertError as error:
                reasons.append(str(error))
            except Exception as error:
                reasons.append(_describe(error))
                wait = True
        if wait and attempts < _PATIENCE:
            raise _NoBook("; ".join(reasons))
        for pdf in item.pdfs:
            try:
                return self._stages.convert(str(pdf.path), outdir, registry=registry), None
            except Exception as error:
                reason = str(error) if isinstance(error, ConvertError) else _describe(error)
                reasons.append(f"{pdf.path.name}: {reason}")
        if not item.identifiers and not item.pdfs:
            reasons.append("it has no DOI, no arXiv id and no PDF on this computer")
        raise _NoBook("; ".join(reasons))

    def _resolve(
        self, item: ZoteroItem, reasons: list[str]
    ) -> tuple[Doi | ArxivId | None, Meta | None, bool]:
        """The identifier with the best source, and what the registries know about the paper.

        Also whether to wait: nothing better than a PDF was found, and somebody who may know of
        something couldn't be reached.
        """
        found: list[tuple[int, int]] = []
        registry: Meta | None = None
        unreachable = False
        for index, identifier in enumerate(item.identifiers):
            name = _spell(identifier)
            try:
                resolution = self._stages.resolve(name, False)
            except Exception as error:
                expected = isinstance(error, SourceError)
                reasons.append(str(error) if expected else _describe(error))
                unreachable = True
                continue
            if resolution.from_cache and _may_improve(resolution):
                # The cache would only repeat that somebody couldn't be reached.
                try:
                    newer = self._stages.resolve(name, True)
                    resolution = newer if newer.path is not None else resolution
                except Exception as error:
                    reasons.append(_describe(error))
            if problem := _outage(resolution):
                unreachable = True
                reasons.append(problem)
            registry = registry or resolution.meta
            if resolution.path is None or resolution.tier is None:
                reasons.append(f"no source found for {name}")
                continue
            found.append((_TIERS.index(resolution.tier), index))
            if resolution.tier == "latex":
                break  # Nothing beats it.
        tier, index = min(found, default=(len(_TIERS), -1))
        best = item.identifiers[index] if found else None
        return best, registry, unreachable and tier >= _TIERS.index("pdf")

    def _fail(self, item: ZoteroItem, state: ItemState, reason: str) -> None:
        attempts = state.attempts + 1
        wait = retry_delay(attempts)
        retry_at = self._stages.now() + wait
        self._state.put(
            item.key, replace(state, message=reason, attempts=attempts, retry_at=retry_at)
        )
        self.report(f"{item.title}: {reason}. Trying again in {wait / 3600:.0f} h")

    # Sending it

    def _send(self, item: ZoteroItem, state: ItemState) -> None:
        if state.epub is None:
            return
        if self._stages.send is None:
            self.report(f"{item.title}: made {state.epub}, not sent")
            return
        # If this can't be saved, what comes after the email can't either, and it would go again.
        self._state.put(item.key, replace(state, outcome="unsent"))
        done = None
        try:
            done = self._stages.send(Path(state.epub))
        except AlreadySent:
            pass  # It's on the Kindle, which is all that matters here.
        except Exception as error:
            reason = f"couldn't send it: {_describe(error)}"
            self._fail(item, replace(state, outcome="unsent"), reason)
            return
        self._state.put(
            item.key, replace(state, outcome="sent", message="sent to the Kindle", attempts=0)
        )
        self.report(f"{item.title}: sent to the Kindle")
        if done is not None and done.log_error is not None:
            self.report(f"{item.title}: the delivery log couldn't be written: {done.log_error}")

    def _pick_up_repair(self, item: ZoteroItem, state: ItemState) -> None:
        """Go on with a paper whose review was resolved."""
        try:
            status, epub = self._stages.queue.outcome(state.review_id or "")
        except ReviewError:
            return  # Its entry is gone. The paper is as it was left.
        if epub is not None:
            repaired = replace(state, outcome="unsent", epub=str(epub), attempts=0)
            self._send(item, self._state.put(item.key, repaired))
        elif status == "resolved":
            self._convert(item)  # By converting it again, and not by a retry that kept a book.

    # Telling Zotero

    def _write_back(self, item: ZoteroItem) -> None:
        """Tag the item and attach its files. What fails is tried again on the next pass."""
        api = self._stages.api
        state = self._state.get(item.key)
        if api is None or state is None:
            return
        # A paper with no book, or one that wasn't sent, mustn't keep the tag of an earlier one.
        tag = state.outcome if state.outcome in ("sent", "review") else None
        steps: list[Callable[[], None]] = []
        if state.tagged != tag:
            steps.append(lambda: self._tag(api, item.key, tag))
        for file, content_type in self._files(state):
            if file.name not in state.attached:
                steps.append(partial(self._attach, api, item.key, file, content_type))
        errors = []
        for step in steps:
            # One by one: a full Zotero storage is no reason not to set the tag.
            try:
                step()
            except Exception as error:
                errors.append(_describe(error))
        reason = "; ".join(dict.fromkeys(errors)) or None
        if reason != state.write_back_error:
            # Said once, not on every pass.
            if reason is not None:
                self.report(f"{item.title}: couldn't update Zotero: {reason}")
            self._state.change(item.key, write_back_error=reason)

    def _tag(self, api: WriteBack, item: str, tag: str | None) -> None:
        api.set_status(item, tag)
        self._state.change(item, tagged=tag)

    def _files(self, state: ItemState) -> Iterator[tuple[Path, str]]:
        if state.epub is None:
            return
        epub = Path(state.epub)
        if state.outcome == "sent" and self._config.attach and epub.is_file():
            yield epub, EPUB_TYPE
        report = epub.with_suffix(".qa.md")
        if state.outcome == "review" and self._config.attach_report and report.is_file():
            yield report, "text/markdown"

    def _attach(self, api: WriteBack, item: str, file: Path, content_type: str) -> None:
        state = self._state.get(item)
        assert state is not None
        key = state.started.get(file.name)
        if key is None:
            key = api.create_attachment(item, file.name, content_type)
            # Saved before the upload, or a failed one would leave an empty attachment each time.
            self._state.change(item, started={**state.started, file.name: key})
        api.upload(key, file)
        state = self._state.get(item)
        assert state is not None
        started = {name: value for name, value in state.started.items() if name != file.name}
        self._state.change(item, attached=(*state.attached, file.name), started=started)


def _outage(resolution: Resolution) -> str | None:
    """What went wrong in a way that may be over later."""
    tried = (*resolution.lookups, *resolution.attempts)
    return next((one.reason for one in tried if one.temporary), None)


def _may_improve(resolution: Resolution) -> bool:
    return _outage(resolution) is not None and resolution.tier not in ("latex", "jats")


class _NoBook(Exception):
    """None of an item's sources became a book."""


_EXPECTED = (_NoBook, DeliveryError, ReviewError, ZoteroApiError, OSError)


def _describe(error: Exception) -> str:
    """What to say about a failure. One that nobody expected also says what kind it is."""
    text = " ".join(str(error).split())
    return text if isinstance(error, _EXPECTED) and text else f"{type(error).__name__}: {text}"


def _spell(identifier: Doi | ArxivId) -> str:
    return str(identifier) if isinstance(identifier, Doi) else f"arxiv:{identifier}"


def watch(
    watcher: Watcher, interval: float | None, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Run one pass, or with an interval one after another until interrupted."""
    while True:
        try:
            watcher.run_pass()
        except Exception as error:
            if interval is None:
                raise
            # Zotero may be busy. The next pass may not find it so.
            watcher.report(str(error) if isinstance(error, ZoteroError) else _describe(error))
        if interval is None:
            return
        sleep(interval)
