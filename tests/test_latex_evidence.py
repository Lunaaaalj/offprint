"""What the source says it holds, read without pandoc, so that it can contradict the mapper."""

from latex_support import PNG, paper

from offprint.adapters.latex import prepare
from offprint.adapters.latex.evidence import collect_evidence
from offprint.extraction import SourceEvidence


def evidence(body: str, preamble: str = "", **files: bytes) -> SourceEvidence:
    return collect_evidence(prepare({"main.tex": paper(body, preamble), **files}))


def words(body: str, preamble: str = "") -> list[str]:
    return [text.text for text in evidence(body, preamble).texts]


def test_text_is_placed_by_section_without_markup_or_maths() -> None:
    found = evidence(
        r"Before $x$ it. \section{One \emph{title}}\label{s} See \ref{s} and \cite[p.~3]{key}: "
        r"\textbf{bold}\footnote{A note.} \[ y \] \begin{align}a\\ \intertext{meanwhile} b"
        r"\end{align} \vspace{3mm} \href{http://x.y}{linked} 50\%."
    )

    assert [(text.section, text.text) for text in found.texts] == [
        ("Front matter", "Before it."),
        ("One title", "One title"),
        ("One title", "See and: bold A note. meanwhile linked 50%."),
    ]


def test_what_nobody_knows_counts_as_text() -> None:
    assert words(r"\mystery{inside} \begin{mybox}[red]Boxed\end{mybox}") == ["inside red Boxed"]


def test_tables_give_their_cells_and_not_their_columns() -> None:
    assert words(r"\begin{tabular}{p{3cm}c}Method & \textbf{Score}\\\end{tabular}") == [
        r"Method & Score"
    ]


def test_drawings_are_images_not_words() -> None:
    assert words(r"A \begin{tikzpicture}\node {Label};\end{tikzpicture} b") == ["A b"]


def test_numbers_are_counted_from_the_source() -> None:
    found = evidence(
        r"\section{S}\begin{equation}a\end{equation}\begin{align*}b\end{align*}"
        r"\begin{figure}\includegraphics{a}\includegraphics{b}\caption{C}\end{figure}"
        r"\includegraphics{c}"
        r"\begin{table}\begin{tabular}{l}a\\\end{tabular}\caption{T}\end{table}"
        r"\begin{tabular}{l}a\\\end{tabular}"
        r"\appendix\section{A}\begin{equation}c\end{equation}",
        r"\numberwithin{equation}{section}",
        **{"a.png": PNG},
    )

    assert [item.number for item in found.equations] == ["1.1", "A.1"]
    assert [(item.kind, item.number) for item in found.captions] == [
        ("figure", "1"),
        ("figure", "1.2"),
        ("figure", "U1"),
        ("table", "1"),
        ("table", "U1"),
    ]
    assert found.pages is None


def test_an_algorithm_is_counted_as_its_own_float() -> None:
    found = evidence(
        r"\begin{algorithm}\caption{C}\begin{algorithmic}\State x\end{algorithmic}\end{algorithm}"
        r"\begin{figure}\includegraphics{a}\caption{F}\end{figure}"
    )

    assert [item.number for item in found.captions] == ["Algorithm 1", "1"]


def test_a_figure_with_nothing_in_it_is_still_promised() -> None:
    assert [c.number for c in evidence(r"\begin{figure}\caption{C}\end{figure}").captions] == ["1"]


def test_a_dollar_after_a_line_break_or_in_code_doesnt_swap_text_and_maths() -> None:
    assert words(r"Alpha first\\$a$ middle here $b$ final $c$ end. \verb|$x| After $d$ this.") == [
        "Alpha first middle here final end. |$x| After this."
    ]


def test_what_a_macro_hides_isnt_expected_in_the_book() -> None:
    assert words(r"Text \todo{fix this later}.", r"\newcommand{\todo}[1]{}") == ["Text."]


def test_a_tag_on_an_unnumbered_display_is_a_number() -> None:
    assert [e.number for e in evidence(r"a\\[2pt] \[x\tag{$*$}\] \[y\]").equations] == ["*"]


def test_repeated_numbers_are_told_apart_as_in_the_document() -> None:
    figure = r"\begin{figure}\includegraphics{a}\caption{C}\end{figure}"
    found = evidence(rf"{figure}\setcounter{{figure}}{{0}}{figure}")

    assert [caption.number for caption in found.captions] == ["1", "1 [2]"]


def test_a_heading_named_in_a_command_isnt_one() -> None:
    # titlesec's `\\titleformat{\\section}` once numbered a whole appendix B.
    found = evidence(
        r"\titleformat{\section}{\bfseries}{\thesection.}{1em}{}\section{S}\begin{equation}a"
        r"\end{equation}",
        r"\numberwithin{equation}{section}",
    )

    assert [equation.number for equation in found.equations] == ["1.1"]


def test_a_dollar_in_inline_code_is_code() -> None:
    assert words(r"Use \lstinline|df$col| then $a$ stop.") == ["Use |df$col| then stop."]
