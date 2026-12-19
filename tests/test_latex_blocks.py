"""Small papers through pandoc and the mapper, to the IR."""

import pytest
from latex_support import PNG, codes, convert, items, numbers, of_type, references, texts

from offprint.adapters.latex import LatexError, MissingGraphicsError
from offprint.cleanup import plain_text
from offprint.ir import Cite, Equation, Figure, Heading, Paragraph, Table, validate

THEOREMS = r"""
\newtheorem{theorem}{Theorem}[section]
\newtheorem{lemma}[theorem]{Lemma}
\theoremstyle{remark}
\newtheorem{remark}[theorem]{Remark}
"""


def headings(doc) -> list[tuple[int, str | None, str]]:
    return [(h.level, h.number, plain_text(h.runs)) for h in of_type(doc, Heading)]


def test_headings_have_latexs_numbers() -> None:
    result = convert(
        r"\section{One}\subsection{Deep}\section*{Plain}\section{Two}\appendix\section{More}"
    )

    assert headings(result.document) == [
        (1, "1", "One"), (2, "1.1", "Deep"), (1, None, "Plain"), (1, "2", "Two"), (1, "A", "More"),
    ]  # fmt: skip


def test_a_part_doesnt_push_the_sections_down() -> None:
    doc = convert(r"\part{One}\section{A}\subsection{B}\part{Two}\section{C}").document

    assert headings(doc) == [
        (1, None, "Part I. One"), (1, "1", "A"), (2, "1.1", "B"),
        (1, None, "Part II. Two"), (1, "2", "C"),
    ]  # fmt: skip


def test_a_theorem_without_a_number_prints_none() -> None:
    doc = convert(
        r"\begin{rem}A.\end{rem}\begin{rem}[Note]B.\end{rem}", r"\newtheorem*{rem}{Remark}"
    ).document

    assert texts(doc, "statement") == ["Remark. A.", "Remark (Note). B."]


def test_a_paragraph_title_runs_into_its_text() -> None:
    doc = convert("\\section{S}\\paragraph{Setup.} We start.\n\nThen more.").document

    assert texts(doc) == ["Setup. We start.", "Then more."]


def test_theorems_are_statements_with_their_number_and_no_long_italics() -> None:
    doc = convert(
        r"\section{S}\begin{theorem}[Main]\label{t}Let \emph{x} be. \[a\] Then.\end{theorem}"
        r"\begin{remark}Note.\end{remark}\begin{proof}By \ref{t}.\end{proof}",
        THEOREMS,
    ).document

    assert texts(doc, "statement") == [
        "Theorem 1.1 (Main). Let x be.",
        "Then.",
        "Remark 1.2. Note.",
    ]
    first = of_type(doc, Paragraph)[0]
    assert [type(run).__name__ for run in first.runs] == ["Bold", "Text", "Italic", "Text"]
    assert texts(doc, "body") == ["Proof. By 1.1.\N{NO-BREAK SPACE}\N{WHITE SQUARE}"]


def test_every_numbered_row_is_an_equation_of_its_own() -> None:
    doc = convert(
        r"\begin{equation}a\label{one}\end{equation}\begin{align}b&=c\\d&=e\nonumber\\f&=g"
        r"\label{three}\end{align}\[h\] See \eqref{one} and $x_{\eqref{three}}$."
    ).document

    equations = of_type(doc, Equation)
    assert [equation.number for equation in equations] == ["1", "2", "3", None]
    assert all(equation.latex for equation in equations)
    assert r"x_{\text{(3)}}" in texts(doc)[-1]


def test_subequations_are_lettered() -> None:
    doc = convert(
        r"\begin{equation}a\end{equation}\begin{subequations}\label{both}\begin{align}b\label{i}\\c"
        r"\end{align}\end{subequations}\begin{equation}d\end{equation} \ref{both}, \ref{i}"
    ).document

    assert [equation.number for equation in of_type(doc, Equation)] == ["1", "2a", "2b", "3"]
    assert texts(doc) == ["2, 2a"]


def test_text_between_rows_is_a_paragraph() -> None:
    doc = convert(r"\begin{align*}a\\ \intertext{and so} b\end{align*}").document

    assert [type(block).__name__ for block in doc.blocks] == ["Equation", "Paragraph", "Equation"]


def test_references_read_as_the_paper_prints_them() -> None:
    body = (
        r"\section{S}\label{s}\begin{theorem}\label{t}A.\end{theorem}\begin{lemma}\label{l}B."
        r"\end{lemma}\begin{equation}c\label{e}\end{equation}"
        "\n\n"
        r"\cref{t}, \Cref{l}, \cref{e}, \autoref{s}, \cref{t,l}, \nameref{s}, \ref{gone}."
    )

    result = convert(body, THEOREMS)
    named = convert(body, THEOREMS + r"\crefname{theorem}{Thm.}{Thms.}")

    space = "\N{NO-BREAK SPACE}"
    assert texts(result.document)[-1].replace(space, "~") == (
        "theorem~1.1, Lemma~1.2, equation~(1), Section~1, theorem~1.1 and lemma~1.2, S, ??."
    )
    assert texts(named.document)[-1].startswith(f"Thm.{space}1.1")
    assert codes(result) == ["latex.unresolved_reference"]


def test_a_reference_knows_what_it_points_to() -> None:
    doc = convert(r"\section{S}\label{s} See \ref{s}.").document

    [paragraph] = of_type(doc, Paragraph)
    assert [run.target for run in paragraph.runs if isinstance(run, Cite)] == ["s"]


def test_a_restated_theorem_points_back() -> None:
    doc = convert(
        r"\section{S}\begin{restatable}{theorem}{main}A.\end{restatable}" "\n\n" r"\main*", THEOREMS
    ).document

    assert texts(doc)[-1].replace("\N{NO-BREAK SPACE}", " ") == "(Theorem 1.1, restated.)"


# Floats


def test_figures_are_numbered_by_their_caption() -> None:
    result = convert(
        r"\includegraphics{a}\begin{figure}\centering\includegraphics[width=3cm]{a.png}"
        r"\caption{One.}\label{f}\end{figure} See \ref{f}.",
        a__png=PNG,
    )

    figures = of_type(result.document, Figure)
    assert [(figure.number, plain_text(figure.caption)) for figure in figures] == [
        ("U1", ""),
        ("1", "One."),
    ]
    assert texts(result.document) == ["See 1."]
    assert validate(result.document) == []


def test_a_figure_with_parts_has_one_figure_per_image() -> None:
    doc = convert(
        r"\begin{figure}\subfloat[Left\label{l}]{\includegraphics{a}}"
        r"\subfloat[Right]{\includegraphics{a}}\caption{Both.}\end{figure} See \ref{l}.",
        a__png=PNG,
    ).document

    figures = of_type(doc, Figure)
    assert [(figure.number, plain_text(figure.caption)) for figure in figures] == [
        ("1", "Both. (a) Left"),
        ("1.2", "(b) Right"),
    ]
    assert texts(doc) == ["See 1a."]


def test_a_float_with_two_captions_is_two_floats() -> None:
    # Two of fourteen papers picked at random do this, and LaTeX numbers each caption.
    side = (
        r"\begin{minipage}[b]{0.5\textwidth}\includegraphics{a}\caption{%s}\label{%s}\end{minipage}"
    )
    doc = convert(
        rf"\begin{{figure}}{side % ('One.', 'f1')}\hfill{side % ('Two.', 'f2')}\end{{figure}}"
        r"\begin{table}\caption{Rows.}\label{t1}\begin{tabular}{l}a\\ \hline b\end{tabular}"
        r"\caption{Cols.}\label{t2}\begin{tabular}{l}c\\ \hline d\end{tabular}\end{table}"
        r" See \ref{f1}, \ref{f2}, \ref{t1}, \ref{t2}.",
        a__png=PNG,
    ).document

    captions = [(b.number, plain_text(b.caption)) for b in of_type(doc, Figure)]
    assert captions == [("1", "One."), ("2", "Two.")]
    assert [(b.number, plain_text(b.caption)) for b in of_type(doc, Table)] == [
        ("1", "Rows."),
        ("2", "Cols."),
    ]
    assert texts(doc) == ["See 1, 2, 1, 2."]


def test_a_table_pandoc_cant_read_keeps_its_caption_and_number() -> None:
    result = convert(
        r"\begin{table}\caption{Kept.}\label{t}\begin{tikzpicture}x\end{tikzpicture}\end{table}"
        r" See \ref{t}."
    )

    assert texts(result.document) == ["Kept.", "See 1."]
    assert codes(result) == ["latex.fragment_failed"]


def test_column_types_dont_cost_a_table() -> None:
    doc = convert(
        r"\begin{tabularx}{\textwidth}{@{}>{\raggedright}p{2cm}*{2}{Y}|D{.}{.}{-1}@{}}a&b&c&d\\"
        r"\midrule \multicolumn{4}{@{}l}{\textit{All}}\\ \addlinespace[2pt] 1&2&3&4\end{tabularx}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(cell) for cell in table.header] == ["a", "b", "c", "d"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["All", "", "", ""],
        ["1", "2", "3", "4"],
    ]


def test_the_papers_own_lists_and_listings() -> None:
    doc = convert(
        r"\begin{steps}[nosep]\item One\end{steps}\begin{description}\item Bare\end{description}"
        "\n\\begin{code}[caption=Cap,label=c]\nx = 1 % kept\n\\end{code}\nSee \\ref{c}.",
        r"\newlist{steps}{enumerate}{2}\lstnewenvironment{code}[1][]{}{}",
    ).document

    assert items(doc) == ["One", "Bare"]
    assert texts(doc) == ["Listing 1. Cap", "x = 1 % kept", "See 1."]


def test_images_are_found_on_the_graphics_path() -> None:
    doc = convert(
        r"\includegraphics{a}", r"\graphicspath{{plots/}{figs/}}", **{"figs/a__png": PNG}
    ).document

    assert list(doc.assets) == ["figs/a.png"]


def test_a_missing_image_stops_the_conversion() -> None:
    with pytest.raises(MissingGraphicsError, match=r"latex.graphic_missing: 2 .*: a, b"):
        convert(r"\includegraphics{a}\includegraphics{b}")


def test_a_file_that_isnt_an_image_stops_the_conversion() -> None:
    with pytest.raises(LatexError, match="latex.graphic_unreadable"):
        convert(r"\includegraphics{a}", a__png=b"not a picture")


def test_a_two_level_header_reads_column_by_column() -> None:
    doc = convert(
        r"\begin{table}\caption{T.}\label{t}\resizebox{\textwidth}{!}{\begin{tabular}{lcc}\toprule"
        r"& \multicolumn{2}{c}{Map}\\ \cmidrule(lr){2-3} & Large & Small\\ \midrule "
        r"PPO & 1 & $2$\\ Ours & 3 & 4\\ \bottomrule\end{tabular}}\end{table} See \ref{t}."
    ).document

    [table] = of_type(doc, Table)
    assert (table.number, plain_text(table.caption)) == ("1", "T.")
    assert [plain_text(cell) for cell in table.header] == ["", "Map Large", "Map Small"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["PPO", "1", "2"],
        ["Ours", "3", "4"],
    ]
    assert texts(doc) == ["See 1."]


def test_a_cell_keeps_its_value_after_a_column_switch() -> None:
    doc = convert(
        r"\begin{tabular}{ll}a & b\\ \hline x & \raggedleft\arraybackslash 500\\\end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert table.number == "U1"
    assert [plain_text(cell) for cell in table.rows[0]] == ["x", "500"]


def test_a_drawing_without_tex_is_reported_and_keeps_its_caption() -> None:
    result = convert(
        r"\begin{figure}\begin{tikzpicture}\draw (0,0);\end{tikzpicture}\caption{Cap.}\end{figure}"
    )

    assert numbers(result.document, Figure) == []
    assert texts(result.document) == ["Cap."]
    assert [(p.code, p.message) for p in result.problems] == [
        ("latex.fragment_failed", "can't draw tikzpicture: no TeX in this test")
    ]


def test_partial_rules_in_the_body_arent_text() -> None:
    doc = convert(
        r"\begin{tabular}{lcc}a & b & c\\ \hline x & 1 & 2\\ \cmidrule(lr){1-1}\cmidrule(lr){2-3}"
        r" y & 3 & 4\\ \cline{2-3} z & 5 & 6\end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(row[0]) for row in table.rows] == ["x", "y", "z"]


def test_everything_in_a_cell_stays_in_it() -> None:
    doc = convert(
        r"\begin{tabular}{lcS[table-format=1.2]}Kind & What & {N}\\ \midrule"
        r" A & \begin{itemize}\item first \item second\end{itemize} & 1.25\\"
        r" B & \shortstack{Upper\\Lower} & 2\\ C & \parbox{2cm}{One\\two} & 3\end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(cell) for cell in table.header] == ["Kind", "What", "N"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["A", "first; second", "1.25"],
        ["B", "Upper Lower", "2"],
        ["C", "One two", "3"],
    ]


def test_subtables_keep_their_captions() -> None:
    part = r"\begin{subtable}{.5\linewidth}\caption{%s}\label{%s}\begin{tabular}{l}a\\ \hline b"
    part += r"\end{tabular}\end{subtable}"
    doc = convert(
        rf"\begin{{table}}\caption{{Main.}}\label{{m}}{part % ('Left', 'l')}{part % ('Right', 'r')}"
        r"\end{table} \ref{m}, \ref{l}, \ref{r}"
    ).document

    assert [(table.number, plain_text(table.caption)) for table in of_type(doc, Table)] == [
        ("1", "Main. (a) Left"),
        ("1.2", "(b) Right"),
    ]
    assert texts(doc) == ["1, 1a, 1b"]


def test_a_caption_outside_a_float_still_counts() -> None:
    doc = convert(
        r"\begin{center}\includegraphics{a}\captionof{figure}{First.}\label{f}\end{center}"
        r"\begin{figure}\includegraphics{a}\caption{Second.}\end{figure} \ref{f}",
        a__png=PNG,
    ).document

    assert [(f.number, plain_text(f.caption)) for f in of_type(doc, Figure)] == [
        ("1", "First."),
        ("2", "Second."),
    ]
    assert texts(doc) == ["1"]


def test_floats_that_print_the_same_number_both_stay() -> None:
    figure = r"\begin{figure}\includegraphics{a}\caption{C.}\end{figure}"
    doc = convert(rf"{figure}\appendix\setcounter{{figure}}{{0}}{figure}", a__png=PNG).document

    assert numbers(doc, Figure) == ["1", "1 [2]"]
    assert validate(doc) == []


def test_a_long_table_has_its_head_once() -> None:
    doc = convert(
        r"\begin{longtable}{ll}\caption{L.}\\ \hline A & B\\ \hline\endfirsthead"
        r" \multicolumn{2}{l}{Continued}\\ A & B\\ \hline\endhead \hline More\\ \endfoot"
        r" \endlastfoot"
        r" 1 & 2\\ 3 & 4\end{longtable}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(cell) for cell in table.header] == ["A", "B"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [["1", "2"], ["3", "4"]]


def test_the_last_foot_of_a_long_table_holds_its_notes() -> None:
    doc = convert(
        r"\begin{longtable}{ll}\caption{L.}\label{l}\\ \hline\endfoot \hline A & B\\ \hline\endhead"
        r" \multicolumn{2}{l}{Notes: clustered.}\\ \endlastfoot 1 & 2\\ \end{longtable} \ref{l}"
    ).document

    [table] = of_type(doc, Table)
    assert (table.number, plain_text(table.caption)) == ("1", "L.")
    assert [plain_text(cell) for cell in table.header] == ["A", "B"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["1", "2"],
        ["Notes: clustered.", ""],
    ]
    assert texts(doc) == ["1"]


def test_a_macro_for_a_cell_of_two_lines_doesnt_tear_the_row() -> None:
    # arXiv 2611.09197 sets 36 cells like this, and lost two thirds of each row.
    doc = convert(
        r"\providecommand{\lc}[2]{\shortstack{$#1$\\[1pt] $#2$}}"
        r"\begin{tabular}{lcc}\toprule d & a & b\\ \toprule x & \lc{1}{2} & \lc{3}{4}\\ y & 5 & 6\\"
        r" \bottomrule\end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(cell) for cell in table.header] == ["d", "a", "b"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["x", "1 2", "3 4"],
        ["y", "5", "6"],
    ]


def test_a_long_table_without_a_header_gets_none_from_its_rules() -> None:
    # Quarto writes every table like this.
    doc = convert(
        r"\begin{longtable}[]{@{}ll@{}}\caption{\label{l}C.}\tabularnewline\toprule\noalign{}"
        r"\endhead \bottomrule\noalign{}\endlastfoot x & 1\\ y & 2\\ \end{longtable} \ref{l}"
    ).document

    [table] = of_type(doc, Table)
    assert (table.number, plain_text(table.caption)) == ("1", "C.")
    assert [plain_text(cell) for cell in table.header] == ["x", "1"]
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [["y", "2"]]
    assert texts(doc) == ["1"]


def test_a_header_that_starts_with_a_spanning_cell() -> None:
    doc = convert(
        r"\begin{tabular}{lcc}\toprule \multirow{2}{*}{Method} & \multicolumn{2}{c}{Group}\\"
        r" \cmidrule(lr){2-3} & a & b\\ \midrule x & 1 & 2\\ \bottomrule\end{tabular}"
    )

    [table] = of_type(doc.document, Table)
    assert [plain_text(cell) for cell in table.header] == ["Method", "Group a", "Group b"]
    assert doc.problems == ()


def test_columns_joined_by_their_specification_are_one() -> None:
    doc = convert(
        r"\begin{tabular}{lr@{.}lr@{$\pm$}l}k & \multicolumn{2}{c}{Value} & a & b\\ \hline"
        r" x & 12 & 34 & 5 & 6\\ \end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert [plain_text(cell) for cell in table.header] == ["k", "Value", r"a\pmb"]
    assert [plain_text(cell) for cell in table.rows[0]] == ["x", "12.34", r"5\pm6"]


def test_columns_of_maths_are_maths() -> None:
    doc = convert(
        r"\begin{tabular}{>{$}l<{$}L}x_1 & y\\ \hline \alpha & \frac{1}{2}\\ \end{tabular}",
        r"\newcolumntype{L}{>{$}l<{$}}",
    )

    [table] = of_type(doc.document, Table)
    assert [type(run).__name__ for cell in table.rows[0] for run in cell] == ["MathInline"] * 2
    assert doc.problems == ()


def test_a_line_break_in_braces_doesnt_end_the_row() -> None:
    doc = convert(
        r"\begin{tabular}{ll}a & b\\ \hline {one\\two} & \textbf{c\\d}\\"
        r" \begin{minipage}{2cm}e\\f\end{minipage} & A \& B\\ \end{tabular}"
    ).document

    [table] = of_type(doc, Table)
    assert [[plain_text(cell) for cell in row] for row in table.rows] == [
        ["one two", "c d"],
        ["e f", "A & B"],
    ]


def test_a_starred_caption_beside_a_numbered_one_is_a_note() -> None:
    result = convert(
        r"\begin{figure}\includegraphics{a}\caption{Main.}\label{f}\caption*{Note: source.}"
        r"\end{figure} \ref{f}",
        a__png=PNG,
    )

    [figure] = of_type(result.document, Figure)
    assert (figure.number, plain_text(figure.caption)) == ("1", "Main.")
    assert texts(result.document) == ["Note: source.", "1"]
    assert result.problems == ()


def test_a_table_beside_a_figure_counts_as_a_table() -> None:
    doc = convert(
        r"\begin{figure}\begin{minipage}{5cm}\includegraphics{a}\caption{F.}\label{f}\end{minipage}"
        r"\begin{minipage}{5cm}\captionof{table}{T.}\label{t}\begin{tabular}{l}a\\ \hline b\\"
        r"\end{tabular}\end{minipage}\end{figure} \ref{f}, \ref{t}",
        a__png=PNG,
    ).document

    assert numbers(doc, Figure) == ["1"]
    assert numbers(doc, Table) == ["1"]
    assert texts(doc) == ["1, 1"]


# Lists, notes and code


def test_an_old_style_label_lasts_beside_one_of_its_own() -> None:
    doc = convert(r"\begin{enumerate}[(a)]\item x\item[(b$'$)] y\item z\end{enumerate}").document

    assert [item.split()[0] for item in items(doc)][::2] == ["(a)", "(b)"]


def test_list_settings_apply_to_their_level() -> None:
    doc = convert(
        r"\begin{enumerate}\item A\begin{enumerate}\item B\end{enumerate}\item C\end{enumerate}"
        r"\begin{steps}\item D\begin{itemize}\item E\end{itemize}\end{steps}"
        r"\begin{steps}[resume]\item F\end{steps}",
        r"\setlist[enumerate,1]{label=(\arabic*)}\setlist[enumerate,2]{label=(\alph*)}"
        r"\newlist{steps}{enumerate}{1}\setlist[steps,1]{label=Step \arabic*:}",
    ).document

    assert items(doc) == ["(1) A", "(a) B", "(2) C", "Step 1: D", "E", "Step 2: F"]


def test_a_list_can_start_anywhere() -> None:
    doc = convert(
        r"\begin{enumerate}\setcounter{enumi}{2}\item\label{c} C\end{enumerate} \ref{c}"
    ).document

    assert items(doc) == ["3. C"]
    assert texts(doc) == ["3"]


def test_one_bare_item_doesnt_cost_the_others_their_terms() -> None:
    doc = convert(r"\begin{description}\item[Term] One\item Two\end{description}").document

    assert items(doc) == ["Term One", "Two"]


def test_labels_given_to_items_are_kept() -> None:
    # Maths papers name their hypotheses like this, and refer to them by name.
    doc = convert(
        r"\begin{enumerate}\item[(H1)] One \item[\textbf{Step 2.}]\label{h} Two \item Three"
        r"\end{enumerate}\begin{itemize}\item[$\bullet$] Plain\end{itemize} See \ref{h}."
    ).document

    assert items(doc) == ["(H1) One", "Step 2. Two", "1. Three", "Plain"]
    assert texts(doc) == ["See Step 2."]


def test_enumitem_labels_count() -> None:
    doc = convert(
        r"\begin{enumerate}[label=(\alph*), noitemsep]\item One\item\label{b} Two\end{enumerate}"
        r"\begin{enumerate}[label=(\alph*), resume]\item Three\end{enumerate} See \ref{b}."
    ).document

    assert items(doc) == ["(a) One", "(b) Two", "(c) Three"]
    assert texts(doc) == ["See (b)."]


def test_a_formula_in_an_item_doesnt_start_another() -> None:
    doc = convert(
        r"\begin{enumerate}\item A \item B \[x\] goes on \item\label{c} C\end{enumerate} \ref{c}"
    ).document

    assert items(doc) == ["1. A", "2. B", "3. C"]
    assert texts(doc) == ["goes on", "3"]


def test_list_labels_the_text_refers_to_are_shown() -> None:
    doc = convert(
        r"\begin{enumerate}\item One \begin{itemize}\item Deep\end{itemize}\item Two\end{enumerate}"
        r"\begin{enumerate}[(i)]\item\label{i} Roman\end{enumerate}"
        r"\begin{description}\item[Term] Meaning\end{description} See \ref{i}."
    ).document

    assert items(doc) == ["One", "Deep", "Two", "(i) Roman", "Term Meaning"]
    assert texts(doc) == ["See (i)."]


def test_footnotes_follow_the_paper() -> None:
    doc = convert(r"Text\footnote{First.} and\footnote{Second.} more.", r"\title{T\thanks{Grant.}}")

    assert headings(doc.document) == [(1, None, "Notes")]
    assert texts(doc.document) == ["Text1 and2 more.", "Grant.", "1 First.", "2 Second."]


def test_code_keeps_its_lines() -> None:
    doc = convert("\\begin{verbatim}\nif x:\n    y  # 50%\n\\end{verbatim}").document

    assert texts(doc, "small") == ["if x:", "\N{NO-BREAK SPACE}" * 4 + "y  # 50%"]


# Citations


BBL = r"""\begin{thebibliography}{2}
\bibitem{one} A. Author, \emph{First}, 2020.
\bibitem{two} B. Author. \href{https://doi.org/10.1/x}{Second}.
\end{thebibliography}"""


def test_numbered_references_and_their_citations() -> None:
    result = convert(r"As in \cite[Thm.~2]{two,one}." + BBL)

    assert texts(result.document) == ["As in [2, 1, Thm.\N{NO-BREAK SPACE}2]."]
    assert references(result.document) == ["[1] A. Author, First, 2020.", "[2] B. Author. Second."]
    assert [block.doi for block in result.document.blocks[-2:]] == [None, "10.1/x"]
    assert headings(result.document) == [(1, None, "References")]


def test_author_year_references_print_no_number() -> None:
    bbl = BBL.replace(r"\bibitem{one}", r"\bibitem[Author(2020)]{one}").replace(
        r"\bibitem{two}", r"\bibitem[Author et~al.(2021)Author and Other]{two}"
    )
    result = convert(
        r"\citet{one} and \citep{one,two}. \bibliography{refs}", main__bbl=bbl.encode()
    )

    assert texts(result.document) == ["Author (2020) and (Author, 2020; Author et al., 2021)."]
    assert references(result.document)[0] == "A. Author, First, 2020."


def test_a_bib_file_is_formatted_when_there_is_no_bbl() -> None:
    bib = b"@article{k, author={Smith, Jo}, title={{On Numbers}}, journal={J. Y}, year=2020}"

    result = convert(r"See \cite{k}.\bibliography{refs}\appendix\section{Last}", refs__bib=bib)

    assert texts(result.document) == ["See (Smith 2020)."]
    assert references(result.document)[0].startswith("Smith, Jo. 2020. “On Numbers.” J. Y")
    assert [title for _, _, title in headings(result.document)] == ["References", "Last"]


def test_each_work_in_a_citation_links_to_its_own_entry() -> None:
    bib = (
        b"@book{k, author={Smith, Jo}, title={A}, year=2020}"
        b"@book{j, author={Lema{\\^\\i}tre, Al}, title={B}, year=2019}"
    )

    result = convert(r"See \cite{k,j}.\bibliography{refs}", refs__bib=bib)

    [paragraph] = of_type(result.document, Paragraph)
    cites = [(run.target, plain_text(run.runs)) for run in paragraph.runs if isinstance(run, Cite)]
    assert cites == [("k", "Smith 2020"), ("j", "Lemaître 2019")]
    assert texts(result.document) == ["See (Smith 2020; Lemaître 2019)."]


def test_a_citation_with_no_entry_is_reported() -> None:
    result = convert(r"See \cite{gone}." + BBL)

    assert texts(result.document) == ["See [?]."]
    assert codes(result) == ["latex.unresolved_citation"]


# What nothing maps


def test_unknown_commands_are_listed_once_and_keep_their_text() -> None:
    result = convert(r"A \mystery{kept} b \mystery{too}.")

    assert texts(result.document) == ["A kept b too."]
    [problem] = result.problems
    assert problem.code == "latex.unknown_command"
    assert problem.message == r"\mystery has no mapping (used 2 times), so only its text was kept"


def test_an_unknown_environment_keeps_its_content_and_structure() -> None:
    result = convert(r"\begin{mybox}[red]Text \begin{equation}a\end{equation}\end{mybox}")

    assert [type(block).__name__ for block in result.document.blocks] == ["Paragraph", "Equation"]
    assert codes(result) == ["latex.unknown_environment"]


def test_content_of_an_unknown_command_is_read_as_usual() -> None:
    result = convert(r"\mystery{An \emph{old} $x_{\mystery{y}}$ and \ref{s}}\section{S}\label{s}")

    [paragraph] = of_type(result.document, Paragraph)
    assert plain_text(paragraph.runs) == r"An old x_{\mystery{y}} and 1"
    assert [type(run).__name__ for run in paragraph.runs[:2]] == ["Text", "Italic"]


def test_an_unknown_formula_environment_is_never_read_as_text() -> None:
    result = convert(r"\begin{mini}{x}{\frac{a}{b}}\end{mini}")

    assert texts(result.document) == []
    assert codes(result) == ["latex.unknown_formula", "latex.fragment_failed"]


def test_a_theorem_nothing_declares_is_still_one() -> None:
    # Classes such as svjour3 declare them, and don't always come with the source.
    result = convert(r"\begin{lemma}A.\end{lemma}", document_class="svjour3")

    assert texts(result.document, "statement") == ["Lemma 1. A."]
    assert [p.message for p in result.problems] == [
        "nothing declares the theorem 'lemma', so its number may differ"
    ]


def test_one_bad_construct_costs_only_its_paragraph() -> None:
    # pandoc rejects the whole of arXiv 2611.12174 over one command.
    bad = r"Bad words \begin{proof} never ended."
    result = convert(
        "\\section{One}\nFirst.\n\n" + bad + "\n\n\\section{Two}\n\\begin{equation}a\\end{equation}"
    )

    assert headings(result.document) == [(1, "1", "One"), (1, "2", "Two")]
    assert texts(result.document) == ["First.", "Bad words proof never ended."]
    assert codes(result) == ["latex.unreadable_part"]


def test_a_missing_file_is_reported() -> None:
    assert codes(convert(r"A. \input{gone}")) == ["latex.missing_file"]


# Front matter and provenance


def test_the_front_matter() -> None:
    doc = convert(
        r"\maketitle\begin{abstract}We show $x$. \end{abstract}\keywords{one, two}Body.",
        r"\title{A \emph{Fine} Title\thanks{T.}}\author{Ann Lee\thanks{MIT}\\MIT \and Bob Ray}",
    ).document

    assert doc.meta.title == "A Fine Title"
    assert [(a.name, a.affiliations) for a in doc.meta.authors] == [
        ("Ann Lee", ("MIT",)),
        ("Bob Ray", ()),
    ]
    assert doc.meta.keywords == ("one", "two")
    assert doc.meta.source_tier == "latex"
    assert texts(doc, "abstract") == ["We show x."]


@pytest.mark.parametrize(
    "author",
    [
        r"\author{Ann Lee$^{1}$, Dept. of Maths 2}",
        r"\author{The Group}\author{x@y.z}",
    ],
)
def test_authors_that_dont_read_as_names_are_left_to_the_registry(author: str) -> None:
    assert convert("Body.", author).document.meta.authors == ()


def test_ieee_author_blocks_are_read() -> None:
    preamble = (
        r"\author{\IEEEauthorblockN{Jos\'e Paz}\IEEEauthorblockA{UNAM\\x@y.z}"
        r"\and\IEEEauthorblockN{Bo Li}}"
    )

    authors = convert("Body.", preamble, "IEEEtran").document.meta.authors

    assert [author.name for author in authors] == ["José Paz", "Bo Li"]


def test_provenance_says_the_file_and_line() -> None:
    result = convert("First words of it.\n\n\\input{part}", part__tex=b"\n\nOther words come here.")

    places = [result.document.provenance[block.id].note for block in result.document.blocks]
    assert places == ["main.tex:4", "part.tex:3"]
