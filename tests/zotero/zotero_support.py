"""A small Zotero library with the tables of a real one (Zotero 10, userdata schema 131)."""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT NOT NULL);
CREATE TABLE collections (
    collectionID INTEGER PRIMARY KEY, collectionName TEXT NOT NULL,
    parentCollectionID INT DEFAULT NULL, libraryID INT NOT NULL, key TEXT NOT NULL,
    UNIQUE (libraryID, key));
CREATE TABLE collectionItems (
    collectionID INT NOT NULL, itemID INT NOT NULL, orderIndex INT NOT NULL DEFAULT 0,
    PRIMARY KEY (collectionID, itemID));
CREATE TABLE items (
    itemID INTEGER PRIMARY KEY, itemTypeID INT NOT NULL,
    dateAdded TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    libraryID INT NOT NULL, key TEXT NOT NULL, UNIQUE (libraryID, key));
CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
CREATE TABLE itemData (itemID INT, fieldID INT, valueID, PRIMARY KEY (itemID, fieldID));
CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value UNIQUE);
CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
CREATE TABLE itemAttachments (
    itemID INTEGER PRIMARY KEY, parentItemID INT, linkMode INT, contentType TEXT, path TEXT);
CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
INSERT INTO libraries VALUES (1, 'user'), (2, 'group');
INSERT INTO itemTypes VALUES (1, 'journalArticle'), (2, 'preprint'), (3, 'attachment'), (4, 'note');
INSERT INTO fields VALUES (1, 'title'), (2, 'DOI'), (3, 'url'), (4, 'extra'), (5, 'archiveID'),
    (6, 'abstractNote');
"""
_TYPES = {"journalArticle": 1, "preprint": 2, "attachment": 3, "note": 4}
_FIELDS = {"title": 1, "DOI": 2, "url": 3, "extra": 4, "archiveID": 5, "abstractNote": 6}


@dataclass
class Library:
    """Stays connected, as Zotero does, so that its changes are in the write-ahead log."""

    data_dir: Path
    connection: sqlite3.Connection = field(init=False)

    def __post_init__(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.data_dir / "zotero.sqlite")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA wal_autocheckpoint = 0")
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def collection(self, key: str, name: str, parent: str | None = None, library: int = 1) -> None:
        found = self.connection.execute(
            "SELECT collectionID FROM collections WHERE key = ?", (parent,)
        ).fetchone()
        self.connection.execute(
            "INSERT INTO collections (collectionName, parentCollectionID, libraryID, key) "
            "VALUES (?, ?, ?, ?)",
            (name, found[0] if found else None, library, key),
        )
        self.connection.commit()

    def item(self, key: str, collection: str, kind: str = "journalArticle", **fields: str) -> None:
        cursor = self.connection.execute(
            "INSERT INTO items (itemTypeID, libraryID, key) VALUES (?, 1, ?)", (_TYPES[kind], key)
        )
        self.connection.execute(
            "INSERT INTO collectionItems (collectionID, itemID) "
            "SELECT collectionID, ? FROM collections WHERE key = ?",
            (cursor.lastrowid, collection),
        )
        self.set(key, **fields)

    def set(self, key: str, **fields: str) -> None:
        for name, value in fields.items():
            self.connection.execute(
                "INSERT OR IGNORE INTO itemDataValues (value) VALUES (?)", (value,)
            )
            self.connection.execute(
                "INSERT OR REPLACE INTO itemData (itemID, fieldID, valueID) VALUES "
                "((SELECT itemID FROM items WHERE key = ?), ?, "
                "(SELECT valueID FROM itemDataValues WHERE value = ?))",
                (key, _FIELDS[name], value),
            )
        self.connection.commit()

    def pdf(self, key: str, parent: str, content: bytes | None, name: str = "paper.pdf") -> Path:
        """A stored PDF. Without content, it's one that Zotero hasn't downloaded."""
        cursor = self.connection.execute(
            "INSERT INTO items (itemTypeID, libraryID, key) VALUES (3, 1, ?)", (key,)
        )
        self.connection.execute(
            "INSERT INTO itemAttachments VALUES "
            "(?, (SELECT itemID FROM items WHERE key = ?), 0, 'application/pdf', ?)",
            (cursor.lastrowid, parent, f"storage:{name}"),
        )
        self.connection.commit()
        path = self.data_dir / "storage" / key / name
        if content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return path

    def trash(self, key: str) -> None:
        self.connection.execute(
            "INSERT INTO deletedItems SELECT itemID FROM items WHERE key = ?", (key,)
        )
        self.connection.commit()
