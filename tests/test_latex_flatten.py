"""One text from many files, with comments out."""

import sys

import pytest
from latex_support import paper

from offprint.adapters.latex.errors import LatexError
from offprint.adapters.latex.flatten import flatten, local_styles, strip_comments


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("a% note\n  b", "ab", id="a comment eats its line end and the indent"),
        pytest.param("a\n% note\nb", "a\nb", id="a line of its own"),
        pytest.param("a % note\n\nb", "a \n\nb", id="a blank line still ends the paragraph"),
        pytest.param(r"50\% of", r"50\% of", id="an escaped percent"),
        pytest.param("a\\\\% note\nb", "a\\\\b", id="after a line break"),
        pytest.param(r"\url{a%20b}", r"\url{a%20b}", id="in a URL"),
        pytest.param(r"\verb|%| x", r"\verb|%| x", id="in verb"),
        pytest.param(
            "\\begin{verbatim}\n% kept\n\\end{verbatim}",
            "\\begin{verbatim}\n% kept\n\\end{verbatim}",
            id="in a listing",
        ),
        pytest.param(r"a\begin{comment}b\end{comment}c", "ac", id="the comment environment"),
    ],
)
def test_strip_comments(source: str, expected: str) -> None:
    assert strip_comments(source) == expected


def test_included_files_come_in_where_they_are_asked_for() -> None:
    files = {
        "main.tex": paper(r"A \input{sections/one} \include{two}", preamble=r"\input macros "),
        "macros.tex": b"\\def\\x{1}",
        "sections/one.tex": b"ONE \\input{sections/deep}",
        "sections/deep.tex": b"DEEP",
        "two.tex": b"TWO",
    }

    flat = flatten(files, "main.tex")

    assert " ".join(flat.body.split()) == "A ONE DEEP TWO"
    assert r"\def\x{1}" in flat.preamble
    assert flat.files == (
        "main.tex", "macros.tex", "sections/one.tex", "sections/deep.tex", "two.tex",
    )  # fmt: skip
    assert flat.missing == ()


def test_a_subfile_brings_only_its_body() -> None:
    files = {"main.tex": paper(r"\subfile{part}"), "part.tex": paper("PART")}

    assert flatten(files, "main.tex").body.strip() == "PART"


def test_import_paths_are_relative_to_its_folder() -> None:
    files = {
        "main.tex": paper(r"\import{sub/}{one}"),
        "sub/one.tex": rb"ONE \input{two}",
        "sub/two.tex": b"TWO",
    }

    assert " ".join(flatten(files, "main.tex").body.split()) == "ONE TWO"


def test_a_missing_file_is_listed_only_if_the_body_wants_it() -> None:
    files = {"main.tex": paper(r"\input{gone}", preamble=r"\input{glyphtounicode}")}

    assert flatten(files, "main.tex").missing == ("gone",)


def test_a_file_that_includes_itself_stops() -> None:
    files = {"main.tex": paper(r"\input{loop}"), "loop.tex": rb"x\input{loop}"}

    assert flatten(files, "main.tex").missing == ("loop",)


def test_text_after_the_document_is_dropped() -> None:
    files = {"main.tex": paper("Kept.") + b"junk"}

    assert "junk" not in flatten(files, "main.tex").body


def test_a_file_included_twice_is_read_twice_but_not_without_end(monkeypatch) -> None:
    twice = {"main.tex": paper(r"\input{a} \input{a}"), "a.tex": b"A"}
    assert flatten(twice, "main.tex").body.split() == ["A", "A"]

    bomb = {"main.tex": paper(r"\input{a0}"), "a3.tex": b"x" * 100}
    bomb |= {f"a{n}.tex": rf"\input{{a{n + 1}}}".encode() * 10 for n in range(3)}
    monkeypatch.setattr(sys.modules["offprint.adapters.latex.flatten"], "MAX_TEXT", 10_000)
    with pytest.raises(LatexError, match="expands to more than"):
        flatten(bomb, "main.tex")


def test_a_switch_from_one_file_decides_a_branch_in_another() -> None:
    files = {
        "main.tex": paper(r"\iflong Long.\else Short.\fi", preamble=r"\input{settings}"),
        "settings.tex": rb"\newif\iflong \longtrue",
    }

    assert flatten(files, "main.tex").body.strip() == "Long."


def test_a_main_file_with_no_document_is_an_error() -> None:
    with pytest.raises(LatexError, match="no .*begin"):
        flatten({"main.tex": b"nothing"}, "main.tex")


def test_the_papers_own_styles_are_found_through_each_other() -> None:
    files = {"a.sty": rb"\RequirePackage{b} A", "b.sty": b"B % note\n", "c.sty": b"C"}

    assert local_styles(files, r"\usepackage[x]{amsmath,a}").split() == [
        r"\RequirePackage{b}", "A", "B",
    ]  # fmt: skip
