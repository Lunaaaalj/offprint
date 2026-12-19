"""Reading a source archive, which is untrusted, into memory."""

import gzip
import io
import tarfile

import pytest
from latex_support import paper

from offprint.adapters.latex.archive import clean_path, decode, find_main, unpack
from offprint.adapters.latex.errors import LatexError


def tar(files: dict[str, bytes], *, links: dict[str, str] | None = None) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        for name, target in (links or {}).items():
            member = tarfile.TarInfo(name)
            member.type, member.linkname = tarfile.SYMTYPE, target
            archive.addfile(member)
    return packed.getvalue()


def test_a_tarball_is_read_by_path() -> None:
    files = unpack(tar({"main.tex": b"a", "./figures/b.png": b"c"}))

    assert files == {"main.tex": b"a", "figures/b.png": b"c"}


def test_a_single_gzipped_file_is_the_main_one() -> None:
    assert unpack(gzip.compress(paper("Hi."))) == {"main.tex": paper("Hi.")}


def test_names_that_leave_the_archive_and_links_are_skipped() -> None:
    data = tar(
        {"main.tex": b"a", "../up.tex": b"b", "/etc/passwd": b"c"}, links={"l.tex": "/etc/passwd"}
    )

    assert unpack(data) == {"main.tex": b"a"}


def test_a_source_that_unpacks_to_too_much_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("offprint.adapters.latex.archive.MAX_BYTES", 10)

    with pytest.raises(LatexError, match="more than 10 bytes"):
        unpack(tar({"main.tex": b"a" * 11}))
    with pytest.raises(LatexError, match="more than 10 bytes"):
        unpack(gzip.compress(b"a" * 11))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"%PDF-1.7", "is a PDF"),
        (b"source", "neither a tar archive nor a LaTeX file"),
        (gzip.compress(b"hello", mtime=0), "neither a tar archive nor a LaTeX file"),
        (gzip.compress(paper("Hi."), mtime=0)[:30], "damaged"),
    ],
)
def test_what_isnt_a_source_is_refused(data: bytes, message: str) -> None:
    with pytest.raises(LatexError, match=message):
        unpack(data)


def test_the_main_file_is_the_one_arxiv_names() -> None:
    readme = b'{"sources": [{"usage": "toplevel", "filename": "b.tex"}, {"usage": "ignore"}]}'
    files = {"main.tex": paper("A"), "b.tex": paper("B"), "00README.json": readme}

    assert find_main(files) == "b.tex"


def test_without_a_manifest_the_likeliest_document_wins() -> None:
    whole = paper("A longer body than the others.")
    commented = b"% \\documentclass{article}\n\\begin{document}\\end{document}"

    assert find_main({"x.tex": whole, "ms.tex": paper("A"), "macros.tex": b""}) == "ms.tex"
    assert find_main({"x.tex": whole, "y.tex": paper("A")}) == "x.tex"
    assert find_main({"old/main.tex": whole, "y.tex": paper("A")}) == "y.tex"
    with pytest.raises(LatexError, match="no file in the source"):
        find_main({"main.tex": commented})


@pytest.mark.parametrize(
    ("name", "folder", "expected"),
    [
        ("a/b.tex", "", "a/b.tex"),
        ("./b", "a", "a/b"),
        ("../b", "a", "b"),
        ("../b", "", None),
        ("/b", "", None),
        ("a/../../b", "", None),
    ],
)
def test_clean_path(name: str, folder: str, expected: str | None) -> None:
    assert clean_path(name, folder) == expected


def test_old_sources_are_latin_1() -> None:
    assert decode("Erdős".encode()) == "Erdős"
    assert decode("Pólya\r\n".encode("latin-1")) == "Pólya\n"
