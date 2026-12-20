"""A pass over a collection: what each paper's outcome is, and that nothing happens twice."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner
from zotero_support import Library

from offprint import pipeline, sources
from offprint.cli import app
from offprint.delivery import AlreadySent, Delivery, DeliveryError
from offprint.ir import Meta
from offprint.pipeline import ConvertError
from offprint.review import ReviewError, ReviewQueue
from offprint.sources import Attempt, Resolution, SourceError
from offprint.zotero import (
    Stages,
    Watcher,
    ZoteroApiError,
    ZoteroConfig,
    ZoteroError,
    only_one,
    parse_interval,
    watch,
)
from offprint.zotero.watch import retry_delay

ITEM = "AAAAAAAA"
HOUR = 3600.0
type Pass = Callable[[], list[str]]


@dataclass
class World:
    """The rest of offprint and the outside, as a pass sees them."""

    library: Library
    work_dir: Path
    tiers: dict[str, str | None] = field(default_factory=dict)
    """What the resolver finds, by identifier. One that isn't here is an error."""
    verdicts: dict[str, str] = field(default_factory=dict)
    """The verdict for each source. `pass` by default, and `error` for no book."""
    calls: list[str] = field(default_factory=list)
    """Everything that happened, in order."""
    lines: list[str] = field(default_factory=list)
    time: float = 1_000_000.0
    send_error: Exception | None = None
    api_errors: dict[str, ZoteroApiError] = field(default_factory=dict)
    repaired: Path | None = None
    review_status: str = "pending"
    cache: dict[str, Resolution] = field(default_factory=dict)
    silent: set[str] = field(default_factory=set)
    """Identifiers that some service didn't answer about."""
    crash: dict[str, Exception] = field(default_factory=dict)
    """What goes wrong that nobody expected, by the start of the call."""
    sending: bool = True
    key: bool = True
    settings: dict[str, bool] = field(default_factory=dict)

    def resolve(self, name: str, refresh: bool = False) -> Resolution:
        self._call(f"resolve {name}{' again' if refresh else ''}")
        if not refresh and name in self.cache:
            return replace(self.cache[name], from_cache=True)
        if name not in self.tiers:
            raise SourceError(f"{name} can't be looked up")
        tier = self.tiers[name]
        path = Path("source") if tier else None
        failed = Attempt("latex", "arXiv", "failed", "arxiv.org timed out", temporary=True)
        attempts = (failed,) if name in self.silent else ()
        meta = Meta(title=name)
        found = Resolution(input=name, attempts=attempts, meta=meta, path=path, tier=tier)
        if path is not None:
            self.cache[name] = found
        return found

    def _call(self, text: str) -> None:
        self.calls.append(text)
        for start, error in self.crash.items():
            if text.startswith(start):
                raise error

    def convert(self, source: str, outdir: Path, registry: Meta | None = None) -> SimpleNamespace:
        known = f" knowing {registry.title}" if registry else ""
        self._call(f"convert {Path(source).name}{known}")
        verdict = self.verdicts.get(Path(source).name, "pass")
        if verdict == "error":
            raise ConvertError("no profile matches")
        outdir.mkdir(parents=True, exist_ok=True)
        epub = outdir / "book.epub"
        epub.write_bytes(b"book")
        epub.with_suffix(".qa.md").write_text("report")
        return SimpleNamespace(path=epub, report=SimpleNamespace(verdict=verdict))

    def send(self, epub: Path) -> None:
        self._call(f"send {epub.name}")
        if self.send_error is not None:
            raise self.send_error

    # The review queue

    def capture(self, _: object) -> SimpleNamespace:
        self._call("queue")
        return SimpleNamespace(id="0123456789", failed_checks=("table.width",))

    def outcome(self, _: str) -> tuple[str, Path | None]:
        return self.review_status, self.repaired

    # Zotero's Web API

    def _api(self, name: str, text: str) -> None:
        self._call(text)
        if name in self.api_errors:
            raise self.api_errors[name]

    def set_status(self, item: str, status: str | None) -> None:
        self._api("tag", f"tag {item} {status}")

    def create_attachment(self, parent: str, name: str, content_type: str) -> str:
        self._api("create", f"create {name}")
        return "NEWKEY00"

    def upload(self, attachment: str, file: Path) -> None:
        self._api("upload", f"upload {file.name} to {attachment}")

    # Running

    def watcher(self) -> Watcher:
        """A new one each time, as after a restart: only the state file is kept."""
        queue = SimpleNamespace(capture=self.capture, resolve=lambda _: (), outcome=self.outcome)
        stages = Stages(
            resolve=self.resolve,
            convert=self.convert,
            send=self.send if self.sending else None,
            queue=queue,  # type: ignore[arg-type]
            api=self if self.key else None,
            now=lambda: self.time,
        )
        config = ZoteroConfig(
            data_dir=self.library.data_dir, work_dir=self.work_dir, **self.settings
        )
        return Watcher("→ Kindle", config, stages, self.lines.append)

    def run(self) -> list[str]:
        """What one pass does."""
        self.calls.clear()
        self.lines.clear()
        self.watcher().run_pass()
        return list(self.calls)


@pytest.fixture
def world(library: Library, tmp_path: Path) -> World:
    return World(library, tmp_path / "watch")


@pytest.fixture
def paper(world: World) -> World:
    """One item with a DOI that has JATS."""
    world.library.item(ITEM, "KINDLE00", title="Paper", DOI="10.1234/a")
    world.tiers["10.1234/a"] = "jats"
    return world


SENT = ["resolve 10.1234/a", "convert a", "send book.epub"]
TOLD = [f"tag {ITEM} sent", "create book.epub", "upload book.epub to NEWKEY00"]


def test_a_paper_that_passes_is_sent_and_zotero_is_told(paper: World) -> None:
    assert paper.run() == [*SENT, *TOLD]
    assert paper.lines == ["Paper: sent to the Kindle"]


def test_running_again_does_nothing(paper: World) -> None:
    paper.run()

    assert paper.run() == []
    assert paper.lines == []
    assert paper.watcher().waiting() == ()


def test_only_the_new_paper_is_converted(paper: World) -> None:
    paper.run()
    paper.library.item("BBBBBBBB", "KINDLE00", title="Second", DOI="10.1234/b")
    paper.tiers["10.1234/b"] = "jats"

    assert paper.run()[:2] == ["resolve 10.1234/b", "convert b"]


def test_a_paper_in_review_is_queued_and_never_sent(paper: World) -> None:
    paper.verdicts["a"] = "review"

    assert paper.run() == ["resolve 10.1234/a", "convert a", "queue", f"tag {ITEM} review"]
    assert paper.lines == ["Paper: needs review (table.width): offprint review show 0123456789"]
    assert paper.run() == []


def test_its_report_is_attached_only_if_asked_for(paper: World) -> None:
    paper.verdicts["a"] = "review"
    paper.settings["attach_report"] = True

    assert "upload book.qa.md to NEWKEY00" in paper.run()


def test_a_repaired_paper_is_sent(paper: World, tmp_path: Path) -> None:
    paper.verdicts["a"] = "review"
    paper.run()
    paper.review_status = "resolved"
    paper.repaired = tmp_path / "fixed.epub"
    paper.repaired.write_bytes(b"fixed")

    assert paper.run() == [
        "send fixed.epub", f"tag {ITEM} sent", "create fixed.epub", "upload fixed.epub to NEWKEY00",
    ]  # fmt: skip
    assert paper.run() == []


def test_a_review_that_was_deleted_changes_nothing(paper: World) -> None:
    paper.verdicts["a"] = "review"
    paper.run()

    def gone(_: str) -> tuple[str, Path | None]:
        raise ReviewError("no paper has that id")

    paper.outcome = gone  # type: ignore[method-assign]
    assert paper.run() == []


# Sources


def test_the_best_of_two_identifiers_is_used(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", DOI="10.1234/a", url="https://arxiv.org/abs/2401.01234")
    world.tiers |= {"10.1234/a": "pdf", "arxiv:2401.01234": "latex"}

    assert world.run()[:3] == [
        "resolve 10.1234/a", "resolve arxiv:2401.01234", "convert arxiv:2401.01234",
    ]  # fmt: skip


def test_latex_from_the_first_ends_the_search(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", DOI="10.1234/a", url="https://arxiv.org/abs/2401.01234")
    world.tiers["10.1234/a"] = "latex"

    assert world.run()[:2] == ["resolve 10.1234/a", "convert a"]


def test_the_items_pdf_is_the_fallback_with_what_the_registry_knows(paper: World) -> None:
    paper.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    paper.verdicts["a"] = "error"

    assert paper.run()[:3] == [
        "resolve 10.1234/a", "convert a", "convert paper.pdf knowing 10.1234/a",
    ]  # fmt: skip


def test_an_item_with_only_a_pdf(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Scan")
    world.library.pdf("PDFPDF00", ITEM, b"%PDF-1")

    assert world.run()[:2] == ["convert paper.pdf", "send book.epub"]


def test_a_pdf_that_arrives_later_doesnt_send_the_paper_twice(paper: World) -> None:
    # Zotero often downloads it after the book from the paper's LaTeX was sent.
    paper.run()
    paper.library.pdf("PDFPDF00", ITEM, b"%PDF-1")

    assert paper.run() == []


def test_a_new_pdf_counts_if_the_book_was_made_from_one(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Scan")
    path = world.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    world.run()
    path.write_bytes(b"%PDF-2")

    assert world.run()[0] == "convert paper.pdf"


def test_one_more_identifier_is_still_the_same_paper(world: World) -> None:
    # A preprint gets a DOI when it's published, and may lose its arXiv address later.
    world.library.item(ITEM, "KINDLE00", url="https://arxiv.org/abs/2401.01234v1")
    world.tiers |= {"arxiv:2401.01234v1": "latex"}
    world.run()

    world.library.set(ITEM, DOI="10.1234/a")
    assert world.run() == []
    world.library.set(ITEM, url="https://arxiv.org/abs/2401.01234")
    assert world.run() == []
    world.library.set(ITEM, url="https://example.org")
    assert world.run() == []


def test_a_pdf_that_goes_away_and_comes_back_changes_nothing(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Scan")
    path = world.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    world.run()

    path.rename(path.with_name("away"))
    assert world.run() == []
    path.with_name("away").rename(path)
    assert world.run() == []


def test_a_new_identifier_is_worth_a_try_for_a_paper_with_no_book(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Bare")
    world.run()
    world.library.set(ITEM, DOI="10.1234/a")
    world.tiers["10.1234/a"] = "jats"

    assert world.run() == [*SENT, *TOLD]


@pytest.mark.parametrize("tier", [None, "pdf"])
def test_a_service_that_doesnt_answer_is_asked_again_before_using_a_pdf(
    paper: World, tier: str | None
) -> None:
    # A Mac that has just woken up has no network yet.
    paper.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    paper.tiers["10.1234/a"] = tier
    paper.silent.add("10.1234/a")

    assert paper.run() == ["resolve 10.1234/a"]
    assert "arxiv.org timed out" in paper.lines[0]
    paper.time += HOUR
    assert paper.run() == ["resolve 10.1234/a", *(["resolve 10.1234/a again"] if tier else [])]
    paper.time += 2 * HOUR
    expected = "convert a" if tier else "convert paper.pdf knowing 10.1234/a"
    assert expected in paper.run()


def test_the_better_source_is_used_once_the_service_is_back(paper: World) -> None:
    paper.tiers["10.1234/a"] = "pdf"
    paper.silent.add("10.1234/a")
    paper.run()
    paper.silent.clear()
    paper.tiers["10.1234/a"] = "latex"
    paper.time += HOUR

    assert paper.run()[:3] == ["resolve 10.1234/a", "resolve 10.1234/a again", "convert a"]


def test_a_cached_pdf_is_used_if_asking_again_goes_wrong(paper: World) -> None:
    paper.tiers["10.1234/a"] = "pdf"
    paper.silent.add("10.1234/a")
    paper.run()
    paper.crash["resolve 10.1234/a again"] = KeyError("title")
    paper.time += HOUR
    paper.run()
    paper.time += 2 * HOUR

    assert "convert a" in paper.run()


def test_a_good_source_in_the_cache_isnt_looked_up_again(paper: World) -> None:
    # It failed for another reason, and the network may know less now.
    paper.silent.add("10.1234/a")
    paper.crash["convert a"] = RuntimeError("Page.goto: Timeout")
    paper.run()
    paper.crash.clear()
    paper.time += HOUR

    assert paper.run() == [*SENT, *TOLD]


def test_another_doi_for_the_same_preprint_changes_nothing(world: World) -> None:
    # The book came from the DOI. The published version has its own.
    world.library.item(ITEM, "KINDLE00", DOI="10.1234/a", url="https://arxiv.org/abs/2401.01234")
    world.tiers |= {"10.1234/a": "latex", "arxiv:2401.01234": "pdf"}
    world.run()

    world.library.set(ITEM, DOI="10.1234/b")

    assert world.run() == []


def test_a_paper_that_only_has_a_pdf_isnt_held_up(paper: World) -> None:
    paper.tiers["10.1234/a"] = "pdf"

    assert paper.run() == [*SENT, *TOLD]


def test_a_best_source_that_always_crashes_gives_way_to_the_pdf(paper: World) -> None:
    paper.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    paper.crash["convert a"] = RuntimeError("bug")

    assert "convert paper.pdf knowing 10.1234/a" not in paper.run()
    paper.time += HOUR
    paper.run()
    paper.time += 2 * HOUR
    assert "convert paper.pdf knowing 10.1234/a" in paper.run()


def test_a_wrong_identifier_that_is_corrected_is_another_paper(world: World) -> None:
    # The DOI stays, so only what the book was made from tells.
    world.library.item(ITEM, "KINDLE00", DOI="10.1234/a", url="https://arxiv.org/abs/2401.00009")
    world.tiers |= {"10.1234/a": "pdf", "arxiv:2401.00009": "latex", "arxiv:2401.01234": "latex"}
    world.run()

    world.library.set(ITEM, url="https://arxiv.org/abs/2401.01234")

    assert "convert arxiv:2401.01234" in world.run()


def test_a_pdf_that_cant_be_read_now_changes_nothing(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Scan")
    path = world.library.pdf("PDFPDF00", ITEM, b"%PDF-1")
    other = world.library.pdf("PDFPDF11", ITEM, b"%PDF-2", name="other.pdf")
    world.run()

    other.unlink()
    path.unlink()
    path.mkdir()  # Reading it is an error, whoever runs the tests.
    assert world.run() == []


def test_a_state_that_cant_be_saved_stops_before_the_email(
    paper: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper.sending = False
    paper.run()
    paper.sending = True

    def full(*_: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(Path, "replace", full)

    with pytest.raises(ZoteroError, match="No space left"):
        paper.run()
    assert paper.calls == []


def test_a_broken_delivery_log_is_reported(paper: World) -> None:
    done = Delivery(result="sent", to="me", message_bytes=1, log_error="disk full")
    paper.send = lambda _: done  # type: ignore[method-assign]

    paper.run()

    assert paper.lines[-1] == "Paper: the delivery log couldn't be written: disk full"


def test_a_good_source_is_used_even_if_another_service_is_silent(paper: World) -> None:
    paper.silent.add("10.1234/a")

    assert paper.run()[:2] == ["resolve 10.1234/a", "convert a"]


def test_an_item_that_now_points_to_another_paper_is_converted(paper: World) -> None:
    paper.run()
    paper.library.set(ITEM, title="Paper, renamed")
    assert paper.run() == []

    paper.library.set(ITEM, DOI="10.1234/b")
    paper.tiers["10.1234/b"] = "jats"
    assert paper.run()[:2] == ["resolve 10.1234/b", "convert b"]


# Failures


def test_a_paper_without_a_source_is_tried_again_later_and_later(paper: World) -> None:
    del paper.tiers["10.1234/a"]

    assert paper.run() == ["resolve 10.1234/a"]
    assert paper.lines == ["Paper: 10.1234/a can't be looked up. Trying again in 1 h"]
    assert paper.run() == []
    paper.time += HOUR
    assert paper.run() == ["resolve 10.1234/a"]
    assert paper.lines[0].endswith("in 2 h")
    paper.tiers["10.1234/a"] = "jats"
    paper.time += 2 * HOUR
    assert paper.run() == [*SENT, *TOLD]


def test_how_long_it_waits() -> None:
    assert [retry_delay(n) / HOUR for n in (1, 2, 3, 5, 6, 60)] == [1, 2, 4, 16, 24, 24]


def test_an_item_with_nothing_to_convert_says_so(world: World) -> None:
    world.library.item(ITEM, "KINDLE00", title="Bare")

    assert world.run() == []
    assert "it has no DOI, no arXiv id and no PDF" in world.lines[0]


def test_a_failed_email_sends_the_same_book_later(paper: World) -> None:
    paper.send_error = DeliveryError("no connection")

    assert paper.run() == SENT
    assert "couldn't send it: no connection" in paper.lines[0]
    paper.send_error = None
    assert paper.run() == []
    paper.time += HOUR
    assert paper.run() == ["send book.epub", *TOLD]


def test_a_book_sent_before_counts_as_sent(paper: World) -> None:
    paper.send_error = AlreadySent("sent yesterday")

    assert paper.run() == [*SENT, *TOLD]
    assert paper.run() == []


@pytest.mark.parametrize("where", ["resolve 10.1234/a", "convert a", "queue", "send"])
def test_something_nobody_expected_is_one_papers_problem(paper: World, where: str) -> None:
    if where == "queue":
        paper.verdicts["a"] = "review"
    paper.crash[where] = RuntimeError("Page.goto: Timeout")
    paper.library.item("BBBBBBBB", "KINDLE00", title="Second")
    paper.library.pdf("PDFPDF00", "BBBBBBBB", b"%PDF-1")

    calls = paper.run()

    assert "convert paper.pdf" in calls
    assert any("RuntimeError: Page.goto: Timeout. Trying again in 1 h" in n for n in paper.lines)
    assert where not in paper.run()  # Not before the hour is over.


def test_a_tag_from_an_earlier_paper_goes_away(paper: World) -> None:
    paper.run()
    paper.library.set(ITEM, DOI="10.1234/b")  # Nothing is found for it.

    assert paper.run() == ["resolve 10.1234/b", f"tag {ITEM} None"]


def test_a_paper_repaired_by_converting_it_again_is_sent(paper: World) -> None:
    paper.verdicts["a"] = "review"
    paper.run()
    paper.verdicts.clear()
    paper.review_status = "resolved"

    assert paper.run() == [*SENT, *TOLD]


def test_a_dismissed_paper_stays_where_it_is(paper: World) -> None:
    paper.verdicts["a"] = "review"
    paper.run()
    paper.review_status = "dismissed"

    assert paper.run() == []


def test_an_unsent_book_that_disappeared_is_made_again(paper: World) -> None:
    paper.sending = False
    paper.run()
    (paper.work_dir / "books" / ITEM / "book.epub").unlink()
    paper.sending = True

    assert paper.run() == [*SENT, *TOLD]


def test_one_papers_failure_doesnt_stop_the_next(paper: World) -> None:
    paper.verdicts["a"] = "error"
    paper.library.item("BBBBBBBB", "KINDLE00", title="Second", DOI="10.1234/b")
    paper.tiers["10.1234/b"] = "jats"

    assert "tag BBBBBBBB sent" in paper.run()


# Telling Zotero


def test_without_a_key_zotero_is_left_alone(paper: World) -> None:
    paper.key = False
    assert paper.run() == SENT

    paper.key = True
    assert paper.run() == TOLD


def test_a_failed_upload_is_finished_without_a_second_attachment(paper: World) -> None:
    paper.api_errors["upload"] = ZoteroApiError("the Zotero storage is full", 413)
    paper.run()
    assert paper.lines[-1] == "Paper: couldn't update Zotero: the Zotero storage is full"
    assert paper.run() == ["upload book.epub to NEWKEY00"]
    assert paper.lines == []  # It said so once.

    paper.api_errors.clear()
    assert paper.run() == ["upload book.epub to NEWKEY00"]
    assert paper.run() == []


def test_a_full_storage_doesnt_stop_the_tag(paper: World) -> None:
    paper.api_errors["create"] = ZoteroApiError("the Zotero storage is full", 413)

    assert f"tag {ITEM} sent" in paper.run()
    assert paper.run() == ["create book.epub"]


def test_attaching_can_be_turned_off(paper: World) -> None:
    paper.settings["attach"] = False

    assert paper.run() == [*SENT, f"tag {ITEM} sent"]


def test_books_made_without_sending_wait_and_arent_called_sent(paper: World) -> None:
    paper.sending = False
    assert paper.run() == SENT[:2]
    assert paper.run() == []

    paper.sending = True
    assert paper.run() == ["send book.epub", *TOLD]


# The state


def test_a_damaged_state_stops_the_pass(paper: World) -> None:
    # Starting from nothing would send every paper again.
    paper.run()
    (paper.work_dir / "state.json").write_text("{")

    with pytest.raises(ZoteroError, match="can't read .*state.json"):
        paper.run()


def test_the_state_is_saved_before_the_email_goes(paper: World) -> None:
    paper.send_error = KeyboardInterrupt()  # type: ignore[assignment]

    with pytest.raises(KeyboardInterrupt):
        paper.run()

    state = json.loads((paper.work_dir / "state.json").read_text())["items"][ITEM]
    assert state["outcome"] == "unsent"
    paper.send_error = None
    assert paper.run() == ["send book.epub", *TOLD]


def test_only_one_runs_at_a_time(tmp_path: Path) -> None:
    with only_one(tmp_path), pytest.raises(ZoteroError, match="another"):
        with only_one(tmp_path):
            pass
    with only_one(tmp_path):
        pass


# The loop and the command


def test_the_loop_goes_on_after_a_pass_that_failed(paper: World) -> None:
    naps: list[float] = []

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 1:
            (paper.library.data_dir / "zotero.sqlite").rename(paper.library.data_dir / "away")
        elif len(naps) == 2:
            (paper.library.data_dir / "away").rename(paper.library.data_dir / "zotero.sqlite")
        else:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        watch(paper.watcher(), 600.0, sleep)

    assert naps == [600.0] * 3
    assert paper.calls.count("send book.epub") == 1
    assert any("no Zotero database" in line for line in paper.lines)


@pytest.mark.parametrize(("text", "seconds"), [("10m", 600), ("1h", 3600), ("90s", 90)])
def test_intervals(text: str, seconds: int) -> None:
    assert parse_interval(text) == seconds


@pytest.mark.parametrize("text", ["10", "1d", "", "5s", "-1m", "0h"])
def test_intervals_that_arent(text: str) -> None:
    with pytest.raises(ValueError, match="at least a minute"):
        parse_interval(text)


@pytest.fixture
def command(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., object]:
    """Run `offprint watch` on the small library, with the conversion faked and no key."""
    world = World(library, tmp_path / "watch", tiers={"10.1234/a": "jats"})
    library.item(ITEM, "KINDLE00", title="Paper", DOI="10.1234/a")
    config = tmp_path / "config.toml"
    config.write_text(f'[zotero]\ndata_dir = "{library.data_dir}"\n')
    monkeypatch.setenv("OFFPRINT_CONFIG_FILE", str(config))
    monkeypatch.setenv("OFFPRINT_WATCH_DIR", str(world.work_dir))
    monkeypatch.setattr("keyring.get_password", lambda *_: None)
    monkeypatch.setattr(sources, "resolve", world.resolve)
    monkeypatch.setattr(pipeline, "convert_to_epub", world.convert)
    monkeypatch.setattr(ReviewQueue, "resolve", lambda *_: ())

    def run(*arguments: str) -> object:
        return CliRunner().invoke(app, ["watch", "--zotero-collection", "→ Kindle", *arguments])

    return run


def test_a_dry_run_only_lists(command, tmp_path: Path) -> None:
    result = command("--dry-run")

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{ITEM}  Paper\n"
    assert "1 papers are waiting" in result.stderr
    assert not (tmp_path / "watch" / "state.json").exists()


def test_books_waiting_to_be_sent_are_listed_too(command) -> None:
    command("--no-send")

    assert "1 papers are waiting" in command("--dry-run").stderr


def test_one_pass_without_sending(command) -> None:
    result = command("--no-send")

    assert result.exit_code == 0, result.output
    assert "Paper: made" in result.stdout
    assert "nothing is written back" in result.stderr
    assert "made" not in command("--no-send").stdout


def test_sending_needs_to_be_set_up_first(command, tmp_path: Path) -> None:
    result = command()

    assert result.exit_code == 1
    assert "missing the [kindle] section" in result.stderr
    assert not (tmp_path / "watch" / "state.json").exists()


def test_a_wrong_interval_is_a_usage_error(command) -> None:
    assert command("--interval", "soon").exit_code == 2
