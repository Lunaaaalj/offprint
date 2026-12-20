"""Papers that failed QA, each in a directory with what it takes to fix it.

A retry runs the conversion again. It never runs a repair agent and never sends email.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from offprint.ir import Document, IRFormatError, Meta, from_json, to_json
from offprint.qa import write_report
from offprint.review.evidence import copy_source, save_evidence
from offprint.review.model import RetryResult, ReviewEntry, ReviewError

if TYPE_CHECKING:
    from offprint.pipeline import Conversion

QUEUE_SCHEMA_VERSION = 1
_ID_LENGTH = 20
_ID = re.compile(rf"[0-9a-f]{{{_ID_LENGTH}}}")
_PREFIX = re.compile(rf"[0-9a-f]{{4,{_ID_LENGTH}}}")
_STATUSES = ("pending", "resolved", "dismissed")
_STAGE, _SCRATCH, _BACKUP = ".capture-", ".retry-", ".previous-"
_ABANDONED = 3600.0
"""Seconds after which a temporary folder isn't in use any more."""
_ORIGIN = frozenset({"source_input", "original_source", "book_stem", "profile_path", "own_profile"})
_KEYS = frozenset(
    (*_ORIGIN, "title", "names", "failed_checks", "cover", "notes", "created_at", "attempts")
)
"""What every entry needs, besides what `_read` checks one by one."""
_RESOLVED = "resolved"
"""The folder in an entry for the book that passed."""

type Converter = Callable[..., "Conversion"]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def default_root(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if configured := env.get("OFFPRINT_REVIEW_DIR"):
        return Path(configured).expanduser()
    home = Path(env.get("HOME") or Path.home())
    return Path(env.get("XDG_DATA_HOME") or home / ".local" / "share") / "offprint" / "review"


def paper_names(conversion: "Conversion") -> tuple[str, ...]:
    """Every name a paper has: its DOI, its arXiv id, and the content of its source.

    Two conversions that share one are the same paper. A path isn't a name: another paper can be
    saved over the first. Which names are known changes, as when `resolve` finds the DOI.
    """
    names: dict[str, None] = {}
    known = (conversion.document.meta, conversion.registry)
    dois = [meta.doi for meta in known if meta is not None and meta.doi]
    arxiv_ids = [meta.arxiv_id for meta in known if meta is not None and meta.arxiv_id]
    names |= {f"doi:{doi.lower()}": None for doi in dois}
    names |= {f"arxiv:{re.sub(r'v[0-9]+$', '', found.lower())}": None for found in arxiv_ids}
    digest = hashlib.sha256(Path(conversion.source_path).read_bytes()).hexdigest()
    return (*names, f"sha256:{digest}")


def entry_id(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:_ID_LENGTH]


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


class _Closed(Exception):
    """An entry stopped being pending while a retry was at work."""


class ReviewQueue:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or default_root()).expanduser().resolve()

    # Reading

    def _find(self, given: str) -> Path:
        """The directory for an id or the start of one. Never outside the queue."""
        if not _PREFIX.fullmatch(given):
            raise ReviewError(f"invalid review id {given!r}: expected one from `review list`")
        names = [name for name in self._names() if name.startswith(given)]
        if not names:
            raise ReviewError(f"no paper in the queue has the id {given}")
        if len(names) > 1:
            raise ReviewError(f"{len(names)} papers have an id that starts with {given}")
        return self.root / names[0]

    def _names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            path.name
            for path in self.root.iterdir()
            if _ID.fullmatch(path.name) and not path.is_symlink()
        )

    def show(self, given: str) -> ReviewEntry:
        return self._read(self._find(given))

    @staticmethod
    def _read(directory: Path) -> ReviewEntry:
        try:
            metadata = json.loads((directory / "entry.json").read_text(encoding="utf-8"))
            if (
                metadata["schema_version"] != QUEUE_SCHEMA_VERSION
                or metadata["id"] != directory.name
                or metadata["status"] not in _STATUSES
                or Path(metadata["source_name"]).name != metadata["source_name"]
            ):
                raise ValueError("invalid entry.json")
            if missing := _KEYS - set(metadata):
                raise ValueError(f"entry.json has no {sorted(missing)[0]!r}")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ReviewError(f"can't read {directory}: {error}") from error
        return ReviewEntry(directory.name, directory, metadata)

    def list_entries(
        self, *, include_inactive: bool = False
    ) -> tuple[tuple[ReviewEntry, ...], tuple[str, ...]]:
        """The entries, oldest first, and what's wrong with any that can't be read."""
        self._recover()
        entries: list[ReviewEntry] = []
        unreadable: list[str] = []
        for name in self._names():
            try:
                entry = self._read(self.root / name)
            except ReviewError as error:
                unreadable.append(str(error))
                continue
            if include_inactive or entry.status == "pending":
                entries.append(entry)
        entries.sort(key=lambda entry: (entry.metadata["created_at"], entry.id))
        return tuple(entries), tuple(unreadable)

    def prompt(self, given: str) -> str:
        from offprint.review.prompt import repair_prompt

        return repair_prompt(self.show(given))

    # Writing

    def capture(self, conversion: "Conversion") -> ReviewEntry:
        """Keep a conversion that needs review. The same paper replaces its earlier evidence."""
        return self._capture(conversion, None)

    def _still_pending(self, entry: ReviewEntry) -> None:
        """A retry takes a while, and somebody may dismiss the paper or retry it as well."""
        status = self._read(entry.directory).status
        if status != "pending":
            raise _Closed(f"was {status} in the meantime")

    def _find_paper(self, names: tuple[str, ...]) -> list[ReviewEntry]:
        """The entries of a paper with any of these names, pending ones first.

        There can be more than one: what joins two names may only be known later.
        """
        entries, _ = self.list_entries(include_inactive=True)
        same = [entry for entry in entries if set(names) & set(entry.metadata["names"])]
        return sorted(same, key=lambda entry: entry.status != "pending")

    def _capture(self, conversion: "Conversion", retried: ReviewEntry | None) -> ReviewEntry:
        """`retried` is the entry whose copy of the source this converted."""
        if conversion.report.verdict != "review":
            raise ReviewError("only a conversion with a review verdict belongs in the queue")
        self._recover()
        source = Path(conversion.source_path)
        profile = conversion.profile_path
        stage: Path | None = None
        try:
            names = paper_names(conversion)
            earlier = retried or next(iter(self._find_paper(names)), None)
            before = earlier.metadata if earlier is not None else {}
            destination = self.root / (earlier.id if earlier is not None else entry_id(names[0]))
            self.root.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=_STAGE, dir=self.root))
            notes = copy_source(source, stage / "source")
            shutil.copy2(conversion.path, stage / "book.epub")
            ir = to_json(conversion.document, stage / "assets")
            (stage / "ir.json").write_text(ir, encoding="utf-8")
            if conversion.registry is not None:
                record = to_json(Document(meta=conversion.registry), stage / "assets")
                (stage / "registry.json").write_text(record, encoding="utf-8")
            for suffix in ("json", "md"):
                report = conversion.path.with_suffix(f".qa.{suffix}")
                shutil.copy2(report, stage / f"qa.{suffix}")
            if profile is not None:
                shutil.copy2(profile, stage / "profile.yaml")
            notes += save_evidence(stage, stage / "source" / source.name, conversion.report)
            failed = [c.id for c in conversion.report.checks if c.status == "fail"]
            metadata = {
                "schema_version": QUEUE_SCHEMA_VERSION,
                "id": destination.name,
                "status": "pending",
                "title": conversion.report.title or source.name,
                "names": list(dict.fromkeys((*before.get("names", ()), *names))),
                "failed_checks": failed,
                "source_name": source.name,
                "source_input": conversion.source_input,
                "original_source": str(source.resolve()),
                "book_stem": conversion.path.stem,
                "profile_path": str(profile.resolve()) if profile is not None else None,
                "own_profile": conversion.own_profile,
                "cover": conversion.cover,
                "notes": notes,
                "created_at": before.get("created_at", _now()),
                "updated_at": _now(),
                "attempts": before.get("attempts", 0),
            }
            if retried is not None:
                # The retry saw the entry's copies. These say where they came from.
                kept = _ORIGIN if before["own_profile"] else _ORIGIN - {"profile_path"}
                metadata |= {key: before[key] for key in kept}
            _write_json(stage / "entry.json", metadata)
            if retried is not None:
                self._still_pending(retried)  # The evidence took a while to make.
            self._replace(destination, stage)
        except (OSError, ValueError) as error:
            raise ReviewError(f"can't keep the evidence: {error}") from error
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
        return self._read(destination)

    @staticmethod
    def _replace(destination: Path, stage: Path) -> None:
        """Swap an entry for its new version, keeping the old one until the new one is there."""
        backup = destination.with_name(f"{_BACKUP}{destination.name}")
        if destination.exists():
            shutil.rmtree(backup, ignore_errors=True)
            destination.rename(backup)
        try:
            stage.rename(destination)
        except BaseException:  # Ctrl-C too: the entry has to be somewhere.
            if backup.exists():
                backup.rename(destination)
            raise
        shutil.rmtree(backup, ignore_errors=True)

    def _recover(self) -> None:
        """Clean up after a process that was killed, and put back an entry it was replacing."""
        if not self.root.is_dir():
            return
        for path in self.root.iterdir():
            with contextlib.suppress(OSError):
                if not path.name.startswith((_BACKUP, _STAGE, _SCRATCH)):
                    continue
                if time.time() - path.stat().st_ctime < _ABANDONED:
                    continue  # Another process may be using it.
                home = self.root / path.name.removeprefix(_BACKUP)
                if path.name.startswith(_BACKUP) and not home.exists():
                    path.rename(home)
                else:
                    shutil.rmtree(path)

    def _update(self, entry: ReviewEntry, **changes: Any) -> ReviewEntry:
        try:
            metadata = {**entry.metadata, **changes, "updated_at": _now()}
            _write_json(entry.directory / "entry.json", metadata)
        except OSError as error:
            raise ReviewError(f"can't update {entry.id}: {error}") from error
        return self._read(entry.directory)

    def dismiss(self, given: str) -> ReviewEntry:
        return self._update(self.show(given), status="dismissed")

    def resolve(self, conversion: "Conversion") -> tuple[ReviewEntry, ...]:
        """Close the entries of a paper that now passes, if it has any waiting."""
        try:
            entries = self._find_paper(paper_names(conversion))
        except OSError as error:
            raise ReviewError(f"can't read {conversion.source_path}: {error}") from error
        pending = [entry for entry in entries if entry.status == "pending"]
        return tuple(self._update(entry, status="resolved") for entry in pending)

    def outcome(self, given: str) -> tuple[str, Path | None]:
        """An entry's status, and the book if a retry got it through."""
        entry = self.show(given)
        epub = entry.directory / _RESOLVED / f"{entry.metadata['book_stem']}.epub"
        return entry.status, epub if entry.status == "resolved" and epub.is_file() else None

    def retry(self, given: str, *, converter: Converter | None = None) -> RetryResult:
        """Convert the entry's own copy of the source with the code and profile as they are now."""
        entry = self.show(given)
        if entry.status != "pending":
            raise ReviewError(f"{entry.id} is {entry.status}, not pending")
        if converter is None:
            from offprint.pipeline import convert_to_epub

            converter = convert_to_epub
        # A failed retry mustn't damage the evidence, so it writes somewhere else.
        with tempfile.TemporaryDirectory(prefix=_SCRATCH, dir=self.root) as scratch:
            conversion: Conversion | None = None
            failure = ""
            try:
                conversion = converter(
                    str(entry.source),
                    Path(scratch),
                    cover=entry.metadata["cover"],
                    profile=self._profile(entry),
                    registry=self._registry(entry),
                    copy_of=entry.metadata["source_input"],
                )
            except Exception as error:
                # Any failure of one paper must leave it queued, and not stop the others.
                failure = f"the conversion failed: {error}"
            try:
                self._still_pending(entry)
                if conversion is None:
                    result = RetryResult(entry.id, "failed", failure)
                else:
                    result = self._finish(self._read(entry.directory), conversion)
                self._still_pending(entry)
            except _Closed as error:
                return RetryResult(entry.id, "closed", str(error))
        self._update(
            self._read(entry.directory),
            status="resolved" if result.status == "resolved" else "pending",
            attempts=entry.metadata["attempts"] + 1,
            last_retry={"status": result.status, "message": result.message, "time": _now()},
        )
        return result

    def retry_all(self, *, converter: Converter | None = None) -> tuple[RetryResult, ...]:
        """Retry every pending paper. One that can't be is a result like the others."""
        entries, unreadable = self.list_entries()
        results: list[RetryResult] = []
        for entry in entries:
            try:
                if (status := self._read(entry.directory).status) != "pending":
                    message = f"was {status} in the meantime"
                    results.append(RetryResult(entry.id, "closed", message))
                    continue
                results.append(self.retry(entry.id, converter=converter))
            except ReviewError as error:
                results.append(RetryResult(entry.id, "failed", str(error)))
        results += [RetryResult("unreadable", "failed", problem) for problem in unreadable]
        return tuple(results)

    def _finish(self, entry: ReviewEntry, conversion: "Conversion") -> RetryResult:
        try:
            if conversion.report.verdict == "review":
                latest = self._capture(conversion, entry)
                failed = ", ".join(latest.failed_checks)
                return RetryResult(entry.id, "pending", f"still needs review: {failed}")
            # Under its own name and with its report beside it, so `offprint send` takes it.
            folder = entry.directory / _RESOLVED
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
            epub = folder / f"{entry.metadata['book_stem']}.epub"
            shutil.copy2(conversion.path, epub)
            write_report(conversion.report, folder, entry.metadata["book_stem"])
            return RetryResult(entry.id, "resolved", "passed QA", epub)
        except (ReviewError, OSError) as error:
            return RetryResult(entry.id, "failed", f"the result couldn't be kept: {error}")

    @staticmethod
    def _profile(entry: ReviewEntry) -> Path | None:
        """The user's own profile, where it was, since that's the one a repair edits, or its copy.

        `None` for a packaged one: offprint picks it again, from its profiles as they are now.
        """
        if not entry.metadata["own_profile"]:
            return None
        original = Path(entry.metadata["profile_path"])
        return original if original.is_file() else entry.directory / "profile.yaml"

    @staticmethod
    def _registry(entry: ReviewEntry) -> Meta | None:
        path = entry.directory / "registry.json"
        if not path.is_file():
            return None
        try:
            return from_json(path.read_text(encoding="utf-8"), entry.directory / "assets").meta
        except IRFormatError:
            return None  # From an older version. The cache may have a newer record anyway.
