"""Sources that are broken, or meant to break something: an error for the user, never a crash."""

import struct
import zlib

import pytest
from latex_support import convert, paper, texts

from offprint.adapters.latex import LatexError, SnippetRenderer, convert_files
from offprint.adapters.latex.classes import document_class
from offprint.adapters.latex.numbering import Counters, roman


def test_a_macro_with_more_parameters_than_it_declares() -> None:
    body = r"\foo{a}"
    result = convert(body, r"\newcommand{\foo}[1]{\begin{equation}#1#2\end{equation}}")

    assert len(result.document.blocks) == 1


def test_counters_within_each_other_dont_go_on_for_ever() -> None:
    count = Counters(document_class(""))
    count.configure(r"\numberwithin{equation}{equation}\counterwithin{a}{b}\counterwithin{b}{a}")

    assert count.step("equation")
    assert count.step("a")


def test_a_huge_roman_number_stays_short() -> None:
    assert roman(99_999_999_999) == "99999999999"


def test_an_image_far_too_large_is_an_error() -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", 60_000, 60_000, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")

    with pytest.raises(LatexError, match="latex.graphic_unreadable"):
        convert(r"\includegraphics{a}", a__png=png)


def test_files_a_disk_cant_hold_only_cost_the_drawing() -> None:
    files = {"main.tex": paper(r"\begin{tikzpicture}x\end{tikzpicture}"), "a": b"", "a/b.tex": b""}

    def run(document: str, files: object) -> bytes:
        raise NotADirectoryError("a")

    result = convert_files(files, SnippetRenderer(files, "", run=run))
    assert [problem.code for problem in result.problems] == ["latex.fragment_failed"]


def test_our_own_marks_in_a_source_mean_nothing() -> None:
    assert texts(convert(r"A \offprintmark{counter:99} b.").document)[0].startswith("A")


@pytest.mark.parametrize(
    "body",
    [
        r"\begin{equation} a",
        r"\begin{figure}\caption{x",
        r"\begin{tabular}{l} a & b",
        r"\section{",
        r"\begin{align}\end{align}\begin{enumerate}\end{enumerate}",
        "{" * 50,
        r"\begin{thebibliography}{9}\bibitem \end{thebibliography}",
        r"\begin{table}\begin{tabular}\end{tabular}\end{table}",
    ],
)
def test_malformed_latex_never_crashes(body: str) -> None:
    try:
        convert(f"Before.\n\n{body}\n\nAfter.")
    except LatexError:
        pass


def test_an_empty_citation_is_reported() -> None:
    result = convert(r"See \cite{}.\begin{thebibliography}{9}\bibitem{a} A.\end{thebibliography}")

    assert texts(result.document) == ["See [?]."]
    assert [problem.code for problem in result.problems] == ["latex.unresolved_citation"]


def test_a_line_break_before_a_brace_isnt_an_open_brace() -> None:
    # Nine IEEE author blocks that end like this were taken for braces that don't close.
    macros = "".join(rf"\newcommand{{\m{letter}}}{{a\\}}" for letter in "abcdefghijkl")

    assert texts(convert("Fine.", macros).document) == ["Fine."]
