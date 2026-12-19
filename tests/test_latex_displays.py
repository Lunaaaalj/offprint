"""Which rows of a display print a number, and the LaTeX each is left with."""

import pytest

from offprint.adapters.latex.displays import Formula, Interlude, clean, read_display


def shapes(source: str) -> list[tuple[str, bool]]:
    return [
        (part.latex, part.numbered) if isinstance(part, Formula) else (part.latex, False)
        for part in read_display(source)
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("a=b", [("a=b", False)]),
        (r"\begin{equation}a\end{equation}", [("a", True)]),
        (r"\begin{equation*}a\end{equation*}", [("a", False)]),
        (r"\begin{equation}a\nonumber\end{equation}", [("a", False)]),
        (
            r"\begin{multline}a\\b\end{multline}",
            [(r"\begin{multline*}a\\b\end{multline*}", True)],
        ),
        (
            r"\begin{equation}\begin{split}a\\b\end{split}\end{equation}",
            [(r"\begin{split}a\\b\end{split}", True)],
        ),
        (r"\begin{gather}a\\b\end{gather}", [("a", True), ("b", True)]),
    ],
)
def test_each_environment_numbers_as_latex_does(source: str, expected: list) -> None:
    assert shapes(source) == expected


def test_rows_without_a_number_stay_with_the_next_that_has_one() -> None:
    source = r"\begin{align}a&=b\notag\\&=c\\d&=e\end{align}"

    assert shapes(source) == [
        ("\\begin{aligned}a&=b\\\\\n&=c\\end{aligned}", True),
        (r"\begin{aligned}d&=e\end{aligned}", True),
    ]


def test_a_row_break_inside_an_environment_doesnt_split_the_row() -> None:
    source = r"\begin{eqnarray}a&=&\begin{cases}1\\2\end{cases}\end{eqnarray}"

    assert shapes(source) == [
        (r"\begin{array}{rcl}a&=&\begin{cases}1\\2\end{cases}\end{array}", True)
    ]


def test_tags_and_labels_come_off_the_formula() -> None:
    [formula] = read_display(r"\begin{equation*}a\tag{$*$}\label{x}\end{equation*}")

    assert formula == Formula("a", True, "$*$", ("x",))


def test_labels_belong_to_their_row() -> None:
    rows = list(read_display(r"\begin{align}a\label{one}\\b\label{two}\end{align}"))

    assert [row.labels for row in rows] == [("one",), ("two",)]


def test_text_between_rows_is_text() -> None:
    parts = list(read_display(r"\begin{align*}a\\ \intertext{and so} b\end{align*}"))

    assert parts == [Formula("a", False), Interlude("and so"), Formula("b", False)]


@pytest.mark.parametrize(
    ("latex", "expected"),
    [
        (r"a\qedhere", "a"),
        (r"\setlength{\arraycolsep}{1pt} a", "a"),
        (r"\phantomsection\label{x}a", "a"),
        (r"a\quad\label{x}b", r"a\quad b"),
        ("a\n\n\nb", "a\nb"),
        (r"\widehat\operatorname{Cov}(c)", r"\widehat{\operatorname{Cov}}(c)"),
        (r"\hat\mathbf{x}+\bar y", r"\hat{\mathbf{x}}+\bar y"),
    ],
)
def test_clean(latex: str, expected: str) -> None:
    assert clean(latex) == expected
