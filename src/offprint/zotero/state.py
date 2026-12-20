"""What `watch` has done with each item, so that a pass with nothing new does nothing.

One JSON file, replaced whole after every step. A paper that was sent is done for as long as the
item points to it, and its PDF is the same if the book was made from one. A PDF doesn't count
otherwise: Zotero often downloads one after the book from the paper's LaTeX was sent. Neither does
one more identifier: a preprint gets a DOI when it's published. Tags and other attachments never
count, because `watch` adds those itself.
"""

import contextlib
import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Literal

from offprint.sources import ArxivId, Doi
from offprint.zotero.errors import ZoteroError
from offprint.zotero.library import ZoteroItem

STATE_VERSION = 1
type Outcome = Literal["sent", "review", "failed", "unsent"]
"""`unsent` is a book that passed QA and couldn't be emailed. `failed` means there is no book."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemState:
    names: tuple[str, ...]
    """Every identifier the item has had for this paper. See `paper_names`."""
    pdfs: tuple[str, ...]
    """What its PDFs were. See `pdf_prints`."""
    made_from: str | None = None
    """The identifier its book was made from, if it was one. As in `names`."""
    from_pdf: bool
    """Whether the PDFs matter: the book was made from one, or there is no book."""
    outcome: Outcome
    title: str
    message: str = ""
    epub: str | None = None
    review_id: str | None = None
    attempts: int = 0
    retry_at: float = 0.0
    """When to try again what failed, in seconds since the epoch."""
    tagged: str | None = None
    """The status tag the item has in Zotero."""
    attached: tuple[str, ...] = ()
    """The names of the files that are in Zotero."""
    started: Mapping[str, str] = field(default_factory=dict)
    """Attachments made in Zotero whose file hasn't arrived: file name to attachment key."""
    write_back_error: str | None = None


def paper_name(identifier: Doi | ArxivId) -> str:
    """An identifier, without the version of an arXiv id: `v2` is the same paper."""
    if isinstance(identifier, ArxivId):
        return f"arxiv:{identifier.base}"
    return f"doi:{identifier}"


def paper_names(item: ZoteroItem) -> tuple[str, ...]:
    return tuple(map(paper_name, item.identifiers))


def pdf_prints(item: ZoteroItem) -> tuple[str, ...]:
    """The content of each PDF, without any that can't be read now: that says nothing new."""
    prints = []
    for pdf in item.pdfs:
        with contextlib.suppress(OSError):
            prints.append(hashlib.sha256(pdf.path.read_bytes()).hexdigest())
    return tuple(prints)


def has_changed(item: ZoteroItem, state: ItemState) -> bool:
    """Whether there's something new to convert."""
    names = paper_names(item)
    new_pdf = state.from_pdf and not set(pdf_prints(item)) <= set(state.pdfs)
    if state.outcome in ("sent", "unsent"):
        return new_pdf or _is_another_paper(names, state)
    # There's no book yet, or one that needs review: anything new may help.
    return new_pdf or not set(names) <= set(state.names)


def _is_another_paper(names: tuple[str, ...], state: ItemState) -> bool:
    if names and state.names and not set(names) & set(state.names):
        return True
    # The arXiv id the book came from was replaced by another, as when it was wrong. One that is
    # only gone says nothing, and neither does another DOI: the preprint and the published paper
    # each have one.
    source = state.made_from or ""
    replaced = source.startswith("arxiv:") and source not in names
    return replaced and any(name.startswith("arxiv:") for name in names)


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._items = self._load()

    def _load(self) -> dict[str, ItemState]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] != STATE_VERSION:
                raise ValueError(f"version {data['version']}")
            return {key: _decode(value) for key, value in data["items"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # Starting again from nothing would send every paper a second time.
            raise ZoteroError(f"can't read {self.path}: {error}. Fix it or move it away") from error

    def get(self, key: str) -> ItemState | None:
        return self._items.get(key)

    def put(self, key: str, state: ItemState) -> ItemState:
        self._items[key] = state
        data = {
            "version": STATE_VERSION,
            "items": {name: asdict(value) for name, value in self._items.items()},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".json.tmp")
            text = json.dumps(data, indent=2, ensure_ascii=False)
            temporary.write_text(text + "\n", encoding="utf-8")
            temporary.replace(self.path)
        except OSError as error:
            raise ZoteroError(f"can't write {self.path}: {error}") from error
        return state

    def change(self, key: str, **changes: Any) -> ItemState:
        return self.put(key, replace(self._items[key], **changes))


def _decode(value: Mapping[str, Any]) -> ItemState:
    known = {item.name for item in fields(ItemState)}
    data = {name: content for name, content in value.items() if name in known}
    lists = {name: tuple(data.get(name, ())) for name in ("attached", "names", "pdfs")}
    return ItemState(**{**data, **lists})
