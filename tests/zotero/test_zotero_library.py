"""Reading a collection from a copy of Zotero's database, while Zotero has it open."""

import hashlib
from pathlib import Path

import pytest
from zotero_support import Library

from offprint.sources import ArxivId, Doi
from offprint.zotero import ZoteroError, read_collection
from offprint.zotero.library import attachment_path, read_identifiers


def snapshot(folder: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.iterdir()
        if path.is_file()
    }


def test_the_papers_of_a_collection(library: Library) -> None:
    library.item("AAAAAAAA", "KINDLE00", title="One", DOI="10.1234/One")
    library.item(
        "BBBBBBBB", "KINDLE00", "preprint", title="Two", url="http://arxiv.org/abs/2401.01234"
    )
    stored = library.pdf("CCCCCCCC", "BBBBBBBB", b"%PDF-")
    library.pdf("DDDDDDDD", "BBBBBBBB", None)

    one, two = read_collection(library.data_dir, "→ Kindle")

    assert (one.key, one.title, one.identifiers, one.pdfs) == (
        "AAAAAAAA", "One", (Doi("10.1234/one"),), (),
    )  # fmt: skip
    assert two.identifiers == (ArxivId("2401.01234"),)
    assert [(pdf.key, pdf.path) for pdf in two.pdfs] == [("CCCCCCCC", stored)]


def test_changes_still_in_the_log_are_read_and_nothing_is_written(library: Library) -> None:
    # The library stays open, so all of it is in the write-ahead log and not in the main file.
    library.item("AAAAAAAA", "KINDLE00", title="New")
    before = snapshot(library.data_dir)
    assert (library.data_dir / "zotero.sqlite-wal").stat().st_size > 0

    assert [item.title for item in read_collection(library.data_dir, "→ Kindle")] == ["New"]

    assert snapshot(library.data_dir) == before


def test_what_isnt_a_paper_is_left_out(library: Library) -> None:
    library.item("AAAAAAAA", "KINDLE00", title="Trashed")
    library.trash("AAAAAAAA")
    library.item("BBBBBBBB", "KINDLE00", "note")
    library.item("CCCCCCCC", "KINDLE00", "attachment")
    library.item("DDDDDDDD", "KINDLE00", title="Kept")
    library.pdf("EEEEEEEE", "DDDDDDDD", b"%PDF-")
    library.trash("EEEEEEEE")

    [item] = read_collection(library.data_dir, "→ Kindle")

    assert (item.title, item.pdfs) == ("Kept", ())


def test_a_collection_is_found_by_name_path_or_key(library: Library) -> None:
    library.collection("READING0", "Reading")
    library.collection("INNER000", "→ Kindle", parent="READING0")
    library.collection("GROUPS00", "Shared", library=2)
    library.item("AAAAAAAA", "INNER000", title="Inner")

    assert [item.title for item in read_collection(library.data_dir, "Reading/→ Kindle")] == [
        "Inner"
    ]
    assert [item.title for item in read_collection(library.data_dir, "INNER000")] == ["Inner"]
    # The exact path of the outer one, which has no parent.
    assert read_collection(library.data_dir, "→ Kindle") == ()
    with pytest.raises(ZoteroError, match="no collection 'Shared'"):
        read_collection(library.data_dir, "Shared")


def test_two_collections_with_one_name_need_the_key(library: Library) -> None:
    for parent, inner in (("PARENT00", "INNER000"), ("PARENT11", "INNER111")):
        library.collection(parent, parent)
        library.collection(inner, "Same", parent=parent)

    with pytest.raises(ZoteroError, match="several collections .* Use the key"):
        read_collection(library.data_dir, "Same")


def test_no_database_names_the_setting(tmp_path: Path) -> None:
    with pytest.raises(ZoteroError, match="zotero.data_dir"):
        read_collection(tmp_path, "x")


def test_a_damaged_database_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "zotero.sqlite").write_bytes(b"not a database" * 100)

    with pytest.raises(ZoteroError, match="kept changing"):
        read_collection(tmp_path, "x")


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"DOI": "10.1234/A"}, ["10.1234/a"]),
        ({"DOI": "https://doi.org/10.1234/a"}, ["10.1234/a"]),
        ({"DOI": "10.48550/arXiv.2401.01234"}, ["2401.01234"]),
        ({"url": "https://arxiv.org/abs/2401.01234v2"}, ["2401.01234v2"]),
        ({"extra": "Some note\narXiv: 2401.01234 [cs.AI]\nother: x"}, ["2401.01234"]),
        ({"extra": "DOI: 10.1234/b"}, ["10.1234/b"]),
        ({"extra": "arXiv: 2401.01234, v2"}, ["2401.01234"]),
        ({"extra": "Comment: longer version of arXiv:2301.00001"}, []),
        ({"archiveID": "arXiv:2401.01234", "DOI": "10.1234/a"}, ["10.1234/a", "2401.01234"]),
        ({"url": "https://example.org/paper", "extra": "nothing"}, []),
        ({"DOI": "not a doi"}, []),
        ({}, []),
    ],
)
def test_identifiers_from_wherever_they_are(fields: dict[str, str], expected: list[str]) -> None:
    assert [str(found) for found in read_identifiers(fields)] == expected


@pytest.mark.parametrize(
    ("mode", "path", "expected"),
    [
        (0, "storage:a b.pdf", "/z/storage/KEY/a b.pdf"),
        (1, "storage:a.pdf", "/z/storage/KEY/a.pdf"),
        (2, "/papers/a.pdf", "/papers/a.pdf"),
        (2, "attachments:a.pdf", None),
        (0, "storage:../../a.pdf", None),
        (0, "storage:..", None),
        (3, "https://example.org/a.pdf", None),
        (0, None, None),
    ],
)
def test_where_an_attachment_is(mode: int, path: str | None, expected: str | None) -> None:
    found = attachment_path(Path("/z"), "KEY", mode, path)

    assert found == (Path(expected) if expected else None)
