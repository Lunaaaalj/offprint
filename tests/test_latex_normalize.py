"""Each step that rewrites what pandoc misreads, from the paper that showed it was needed."""

import pytest

from offprint.adapters.latex.normalize import (
    drop_alignment,
    expand_delimiters,
    expand_own_environments,
    expand_structure_macros,
    mark_bibitems,
    mark_counters,
    mark_header_rows,
    plain_acknowledgments,
    plain_algorithms,
    plain_captions,
    plain_environments,
    plain_operators,
    plain_restatable,
    plain_subfigures,
    plain_theorems,
    read_macros,
    resolve_switches,
    style_definitions,
    unwrap_boxes,
)


def test_macros_that_open_environments_are_expanded() -> None:
    definitions = r"\def\be{\begin{equation}}\newcommand{\ee}{\end{equation}}\newcommand{\R}{R}"

    text = expand_structure_macros(r"\be \R \ee", read_macros(definitions))

    assert text == r"\begin{equation}\R \end{equation}"


def test_a_macro_around_a_whole_equation_takes_its_argument() -> None:
    [macro] = read_macros(r"\newcommand{\eq}[2][x]{\begin{equation}\label{#1}#2\end{equation}}")

    expanded = expand_structure_macros(r"\eq[one]{a} \eq{b}", [macro])

    assert expanded == (
        r"\begin{equation}\label{one}a\end{equation} \begin{equation}\label{x}b\end{equation}"
    )


def test_a_shorthand_environment_becomes_what_it_stands_for() -> None:
    definitions = r"\newenvironment{eq}{\begin{equation}}{\end{equation}}"

    assert expand_own_environments(r"\begin{eq}a\end{eq}", definitions) == (
        r"\begin{equation}a\end{equation}"
    )


def test_a_paired_delimiter_is_spelled_out() -> None:
    # arXiv 2611.07303 has 60 formulas with \abs, which neither pandoc nor MathJax knows.
    definitions = r"\DeclarePairedDelimiter{\abs}{\lvert}{\rvert}"

    def expand(text: str) -> str:
        return " ".join(expand_delimiters(text, definitions).split())

    assert expand(r"\abs{hA}") == r"\lvert hA\rvert"
    assert expand(r"\abs*{x}") == r"\left\lvert x\right\rvert"
    assert expand(r"\abs[\big]{x}") == r"\big\lvert x\big\rvert"
    assert (
        "".join(expand_delimiters(r"\abs{x}", r"\DeclarePairedDelimiter\abs{|}{|}").split())
        == "|x|"
    )
    whole = r"\DeclarePairedDelimiter\abs{|}{|} $\abs{x}$"
    assert "".join(expand_delimiters(whole, whole).split()) == "$|x|$"
    assert expand(r"\abs C") == r"\lvert C\rvert"
    assert expand(r"\abs{\abs{x}}") == r"\lvert \lvert x\rvert \rvert"
    # The space keeps \rvert apart from a letter that follows.
    assert expand(r"\abs{x}q") == r"\lvert x\rvert q"


def test_a_low_level_operator_gets_its_usual_name() -> None:
    assert plain_operators(r"\qopname\relax m{lim}") == r"\operatorname*{lim}"


def test_a_switch_keeps_one_branch() -> None:
    # arXiv 2611.06722 is a short paper and a technical report in one source.
    text = r"\newbool{full}\booltrue{full}\ifbool{full}{A\ifbool{other}{B}{C}}{D}"

    assert resolve_switches(text) == "AC"
    assert resolve_switches(r"\setbool{x}{true}\notbool{x}{A}{B}") == "B"


def test_switches_set_in_the_preamble_last() -> None:
    switches: dict[str, bool] = {}
    resolve_switches(r"\newtoggle{long}\toggletrue{long}", switches)

    assert resolve_switches(r"\iftoggle{long}{A}{B}", switches) == "A"


def test_a_style_file_gives_only_its_new_commands() -> None:
    # neurips_2026.sty has \providecommand{\section}{}, which cost a paper all its headings.
    style = (
        r"\newcommand{\mine}{x}\providecommand{\section}{}\renewcommand{\title}{y}"
        "\n\\newcommand{\\inner}{\\@title}\n\\newtheorem{thm}{Theorem}"
    )

    assert style_definitions(style).split("\n") == [
        r"\newcommand{\mine}{x}",
        r"\newtheorem{thm}{Theorem}",
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            r"\declaretheorem[name=Theorem, numberwithin=section]{thm}",
            r"\newtheorem{thm}{Theorem}[section]",
        ),
        (r"\declaretheorem[sibling=thm]{lemma}", r"\newtheorem{lemma}[thm]{Lemma}"),
        (r"\declaretheorem{fact}[numbered=no]", r"\newtheorem*{fact}{Fact}"),
        (r"\spnewtheorem{cl}{Claim}{\bfseries}{\itshape}", r"\newtheorem{cl}{Claim}"),
    ],
)
def test_theorems_are_declared_one_way(source: str, expected: str) -> None:
    assert plain_theorems(source) == expected


def test_a_title_that_is_a_macro_is_spelled_out() -> None:
    source = r"\newtheorem{lem}{\protect\lemmaname}\providecommand{\lemmaname}{Lemma}"

    assert plain_theorems(source).startswith(r"\newtheorem{lem}{Lemma}")


def test_a_restatable_theorem_is_set_once() -> None:
    source = r"\begin{restatable}[Main]{theorem}{main}A.\end{restatable} Later: \main*"

    assert plain_restatable(source) == (
        r"\begin{theorem}[Main]\offprintmark{restatable:main}A.\end{theorem}"
        r" Later: \offprintmark{restated:main}"
    )


def test_switches_before_content_dont_swallow_it() -> None:
    # Pandoc reads \centering{image} and \arraybackslash 500 as one command each.
    assert drop_alignment(r"\centering{\includegraphics{a}}") == r"{\includegraphics{a}}"
    assert drop_alignment(r"\raggedleft\arraybackslash 500") == "500"


def test_boxes_are_opened() -> None:
    assert unwrap_boxes(r"\resizebox{\textwidth}{!}{\scalebox{0.9}{T}}") == "T"
    assert unwrap_boxes(r"$x \mbox{ if } y$") == r"$x \mbox{ if } y$"


def test_floats_get_their_plain_names() -> None:
    assert plain_environments(r"\begin{wrapfigure}[3]{r}{3cm}A\end{wrapfigure}") == (
        r"\begin{figure}A\end{figure}"
    )
    assert plain_environments(r"\begin{table*}[t]A\end{table*}") == r"\begin{table}[t]A\end{table}"
    assert plain_environments(r"\begin{center}A\end{center}").strip() == "A"


def test_subfigure_commands_become_environments() -> None:
    expected = r"\begin{subfigure}{\linewidth}I\caption{C}\end{subfigure}"

    assert plain_subfigures(r"\subfloat[C]{I}") == expected
    assert plain_subfigures(r"\subcaptionbox{C}{I}") == expected


def test_captions_lose_their_short_title_and_mark_a_missing_number() -> None:
    assert plain_captions(r"\caption[Short]{Long}") == r"\caption{Long}"
    assert plain_captions(r"\caption*{Long}") == r"\caption{\offprintmark{unnumbered}Long}"


def test_an_algorithm_is_a_figure_with_a_drawing() -> None:
    source = (
        r"\begin{algorithm}[t]\caption{C}\label{a}\begin{algorithmic}S\end{algorithmic}"
        r"\end{algorithm}"
    )

    assert plain_algorithms(source) == (
        r"\begin{figure}\offprintmark{algorithm}\caption{C}\label{a}"
        r"\begin{offprintdrawing}\label{a}\begin{algorithmic}S\end{algorithmic}"
        r"\end{offprintdrawing}\end{figure}"
    )


TWO_LEVELS = r"""\begin{tabular}{lcc}
\toprule
& \multicolumn{2}{c}{Map} \\
\cmidrule(lr){2-3}
Method & Large & Small \\
\midrule
PPO & 1 & 2 \\
\end{tabular}"""


def test_every_row_above_the_first_rule_is_marked_as_a_header() -> None:
    marked = mark_header_rows(TWO_LEVELS)

    assert marked.count(r"\offprintmark{header-row}") == 2
    assert r"\cmidrule" not in marked
    assert marked.index("Method") < marked.index(r"\midrule") < marked.index("PPO")


def test_rules_between_groups_of_rows_dont_make_a_header() -> None:
    groups = r"\begin{tabular}{l}\hline a\\ b\\ \hline c\\ \hline\end{tabular}"

    assert mark_header_rows(groups) == groups


def test_numbering_commands_are_marked_in_order() -> None:
    # Pandoc acts on some of these in silence, which numbered a supplement 1, 2 and not S1, S2.
    source = r"A\setcounter{figure}{0}\renewcommand{\thefigure}{S\arabic{figure}}\appendix B"

    text, commands = mark_counters(source)

    assert text == r"A\offprintmark{counter:0}\offprintmark{counter:1}\offprintmark{counter:2} B"
    assert commands == (
        r"\setcounter{figure}{0}",
        r"\renewcommand{\thefigure}{S\arabic{figure}}",
        r"\appendix",
    )


def test_acknowledgments_get_their_heading() -> None:
    assert plain_acknowledgments(r"\begin{ack}Thanks.\end{ack}") == (
        r"\section*{Acknowledgments}Thanks."
    )


def test_bibliography_entries_are_marked_paragraphs() -> None:
    source = (
        "\\begin{thebibliography}{9}\n\\bibitem{a} A.\n\\newblock B.\n\n"
        "\\bibitem[Foo(2020)]{b} C.\n\\end{thebibliography}"
    )

    text, items = mark_bibitems(source)

    assert [line for line in text.split("\n") if line] == [
        r"\offprintmark{references}",
        r"\offprintmark{bibitem:0} A. B.",
        r"\offprintmark{bibitem:1} C.",
        r"\offprintmark{references-end}",
    ]
    assert [(item.key, item.label) for item in items] == [("a", None), ("b", "Foo(2020)")]
