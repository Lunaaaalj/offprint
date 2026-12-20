"""Read a Zotero collection from a copy of its database.

Zotero also has a local API, but it only answers while Zotero is open and a setting is on, and
`watch` runs in the background. Zotero asks that other programs never write to its database, and
it holds a lock on it while open. So this copies the file, with the write-ahead log that has the
latest changes, and reads the copy. The original is only ever opened for reading, as bytes.
"""

import contextlib
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from offprint.sources import ArxivId, Doi, InputError, detect_input
from offprint.zotero.errors import ZoteroError

DATABASE = "zotero.sqlite"
_TRIES = 3
_STORED_FILES = (0, 1)
"""`imported_file` and `imported_url`: files Zotero keeps in its own `storage` folder."""
_LINKED_FILE = 2
# At the start of a line, as Zotero writes it. A comment can mention another paper's.
_ARXIV_IN_EXTRA = re.compile(r"^\s*arxiv\s*:\s*([^\s,;]+)", re.IGNORECASE | re.MULTILINE)
_DOI_IN_EXTRA = re.compile(r"^\s*doi\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)
_FIELDS = ("title", "DOI", "url", "extra", "archiveID")


@dataclass(frozen=True, slots=True)
class PdfAttachment:
    key: str
    path: Path


@dataclass(frozen=True, slots=True)
class ZoteroItem:
    key: str
    title: str
    identifiers: tuple[Doi | ArxivId, ...]
    """What the resolver can look up, the DOI first."""
    pdfs: tuple[PdfAttachment, ...]
    """The PDFs that are on this computer."""


@contextlib.contextmanager
def open_snapshot(data_dir: Path) -> Iterator[sqlite3.Connection]:
    """A connection to a private copy of the database, deleted afterwards."""
    source = data_dir / DATABASE
    if not source.is_file():
        raise ZoteroError(f"no Zotero database at {source}: set zotero.data_dir in the config file")
    with tempfile.TemporaryDirectory(prefix="offprint-zotero-") as folder:
        copy = Path(folder) / DATABASE
        _copy(source, copy)
        connection = sqlite3.connect(copy)
        try:
            yield connection
        except sqlite3.DatabaseError as error:
            raise ZoteroError(f"can't read {source}: {error}") from error
        finally:
            connection.close()


def _copy(source: Path, copy: Path) -> None:
    """Copy the database and its log as they are at one moment, or fail."""
    for _ in range(_TRIES):
        before = _stamps(source)
        try:
            for suffix in ("", "-wal", "-journal"):
                part = source.with_name(source.name + suffix)
                target = copy.with_name(copy.name + suffix)
                target.unlink(missing_ok=True)
                if part.is_file():
                    shutil.copyfile(part, target)
        except OSError as error:
            raise ZoteroError(f"can't copy {source}: {error}") from error
        if _stamps(source) == before and _is_sound(copy):
            return
    raise ZoteroError(f"{source} kept changing while it was copied. The next pass tries again")


def _stamps(source: Path) -> list[tuple[int, int] | None]:
    stamps: list[tuple[int, int] | None] = []
    for suffix in ("", "-wal", "-journal"):
        try:
            found = source.with_name(source.name + suffix).stat()
        except FileNotFoundError:
            stamps.append(None)
        else:
            stamps.append((found.st_mtime_ns, found.st_size))
    return stamps


def _is_sound(copy: Path) -> bool:
    connection = sqlite3.connect(copy)
    try:
        return connection.execute("PRAGMA quick_check").fetchone() == ("ok",)
    except sqlite3.DatabaseError:
        return False
    finally:
        connection.close()


def read_collection(data_dir: Path, name: str) -> tuple[ZoteroItem, ...]:
    """The papers in a collection of the user's own library, by name or by key.

    `Parent/Child` names a collection inside another. Items in the trash, notes and lone
    attachments aren't papers.
    """
    with open_snapshot(data_dir) as database:
        collection = _find_collection(database, name)
        rows = database.execute(
            """
            SELECT items.itemID, items.key
            FROM collectionItems
            JOIN items USING (itemID)
            JOIN itemTypes USING (itemTypeID)
            WHERE collectionItems.collectionID = ?
              AND itemTypes.typeName NOT IN ('attachment', 'note', 'annotation')
              AND items.itemID NOT IN (SELECT itemID FROM deletedItems)
            ORDER BY items.dateAdded, items.itemID
            """,
            (collection,),
        ).fetchall()
        return tuple(_read_item(database, data_dir, item_id, key) for item_id, key in rows)


def _find_collection(database: sqlite3.Connection, name: str) -> int:
    rows = database.execute(
        """
        SELECT collections.collectionID, collections.parentCollectionID,
               collections.collectionName, collections.key
        FROM collections
        JOIN libraries USING (libraryID)
        WHERE libraries.type = 'user'
        """
    ).fetchall()
    by_id = {row[0]: row for row in rows}

    def path(row: tuple) -> str:
        names = [row[2]]
        seen = {row[0]}
        parent = by_id.get(row[1])
        while parent is not None and parent[0] not in seen:
            seen.add(parent[0])
            names.append(parent[2])
            parent = by_id.get(parent[1])
        return "/".join(reversed(names))

    for matches in (
        [row for row in rows if row[3] == name],
        [row for row in rows if path(row) == name],
        [row for row in rows if row[2] == name],
    ):
        if len(matches) == 1:
            return matches[0][0]
        if matches:
            found = ", ".join(f"{path(row)} ({row[3]})" for row in matches)
            raise ZoteroError(f"several collections are called {name!r}: {found}. Use the key")
    raise ZoteroError(f"your Zotero library has no collection {name!r}")


def _read_item(database: sqlite3.Connection, data_dir: Path, item_id: int, key: str) -> ZoteroItem:
    marks = ", ".join("?" * len(_FIELDS))
    fields = dict(
        database.execute(
            f"""
            SELECT fields.fieldName, itemDataValues.value
            FROM itemData
            JOIN fields USING (fieldID)
            JOIN itemDataValues USING (valueID)
            WHERE itemData.itemID = ? AND fields.fieldName IN ({marks})
            """,
            (item_id, *_FIELDS),
        ).fetchall()
    )
    attachments = database.execute(
        """
        SELECT items.key, itemAttachments.linkMode, itemAttachments.path
        FROM itemAttachments
        JOIN items USING (itemID)
        WHERE itemAttachments.parentItemID = ?
          AND itemAttachments.contentType = 'application/pdf'
          AND items.itemID NOT IN (SELECT itemID FROM deletedItems)
        ORDER BY items.dateAdded, items.itemID
        """,
        (item_id,),
    ).fetchall()
    located = (
        (key_, attachment_path(data_dir, key_, mode, path)) for key_, mode, path in attachments
    )
    return ZoteroItem(
        key=key,
        title=str(fields.get("title") or "Untitled"),
        identifiers=read_identifiers({name: str(value) for name, value in fields.items()}),
        pdfs=tuple(PdfAttachment(k, path) for k, path in located if path and path.is_file()),
    )


def attachment_path(data_dir: Path, key: str, link_mode: int, path: str | None) -> Path | None:
    """Where an attachment's file is, or `None` if it isn't one this computer can find. Pure.

    `storage:paper.pdf` is in the attachment's own folder. A linked file has its own path, unless
    it's relative to a base folder (`attachments:`), which is a setting this doesn't read.
    """
    if not path:
        return None
    if link_mode in _STORED_FILES and path.startswith("storage:"):
        name = path.removeprefix("storage:")
        if not name or PurePosixPath(name).name != name or "\\" in name or name == "..":
            return None
        return data_dir / "storage" / key / name
    if link_mode == _LINKED_FILE and Path(path).is_absolute():
        return Path(path)
    return None


def read_identifiers(fields: dict[str, str]) -> tuple[Doi | ArxivId, ...]:
    """The DOI and the arXiv id of an item, from wherever Zotero or the user put them. Pure."""
    extra = fields.get("extra", "")
    candidates = [
        *_prefixed("doi:", [fields.get("DOI", "")]),
        *_prefixed("doi:", _DOI_IN_EXTRA.findall(extra)),
        fields.get("url", ""),
        fields.get("archiveID", ""),
        *_prefixed("arxiv:", _ARXIV_IN_EXTRA.findall(extra)),
    ]
    found: dict[type, Doi | ArxivId] = {}
    for candidate in candidates:
        try:
            target = detect_input(candidate)
        except InputError:
            continue
        if isinstance(target, Doi | ArxivId):
            found.setdefault(type(target), target)
    return tuple(found[kind] for kind in (Doi, ArxivId) if kind in found)


def _prefixed(prefix: str, values: Sequence[str]) -> list[str]:
    """Say what a value is, unless it says so itself, as a DOI written as a URL does."""
    return [value if ":" in value else prefix + value for value in map(str.strip, values) if value]
