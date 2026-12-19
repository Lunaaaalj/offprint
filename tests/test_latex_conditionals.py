"""TeX's own conditions, where a wrong guess silently drops text."""

import pytest

from offprint.adapters.latex.conditionals import resolve_conditionals


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(r"a\iffalse b\fi c", "a c", id="hidden"),
        pytest.param(r"\iffalse Old\else New\fi.", " New.", id="the else of a hidden branch"),
        pytest.param(r"\iftrue A\else B\fi", " A", id="shown"),
        pytest.param(r"\iffalse a\ifx b\fi c\fi d", " d", id="a nested condition ends first"),
        pytest.param(r"\newif\ifx@y\x@ytrue\ifx@y A\fi", " A", id="a switch"),
        pytest.param(r"\newif\ifdraft\ifdraft A\else B\fi", " B", id="a switch starts off"),
        pytest.param(r"\let\iflong\iffalse Two.\iflong long\fi Three.", " Two. Three.", id="let"),
        pytest.param(r"\ifx\a\b A\else B\fi", r"\ifx\a\b A\else B\fi", id="undecided"),
        pytest.param(
            r"\ifx\a\b A\iffalse x\fi B\else C\fi", r"\ifx\a\b A B\else C\fi", id="decided inside"
        ),
        pytest.param(r"$a \iff b$ \iffalse x\fi c", r"$a \iff b$  c", id="iff is a symbol"),
        pytest.param(
            r"\ifthenelse{a}{b}{c}\iffalse x\fi d", r"\ifthenelse{a}{b}{c} d", id="ifthenelse"
        ),
        pytest.param(r"a\\iffalse b", r"a\\iffalse b", id="a line break, then a word"),
    ],
)
def test_the_branch_tex_reads_is_kept(source: str, expected: str) -> None:
    assert resolve_conditionals(source) == expected


def test_a_condition_that_never_ends_hides_nothing() -> None:
    assert resolve_conditionals(r"a \iffalse b c") == r"a \iffalse b c"


def test_switches_last_from_one_text_to_the_next() -> None:
    state: dict[str, bool] = {}
    resolve_conditionals(r"\newif\iflong\longtrue", state)

    assert state == {"long": True}
    assert resolve_conditionals(r"\iflong A\else B\fi", state) == " A"


def test_a_switch_set_in_a_macro_nobody_calls_stays_as_it_was() -> None:
    source = r"\newif\iflong\longtrue\newcommand{\conf}{\longfalse}\iflong A\else B\fi"

    assert resolve_conditionals(source) == r"\newcommand{\conf}{\longfalse} A"


@pytest.mark.parametrize(
    "setting",
    [
        pytest.param(r"\newcommand{\conf}{\longfalse}\conf ", id="a macro that is called"),
        pytest.param(r"\ifx\a\b\longfalse\fi", id="an undecided branch"),
    ],
)
def test_a_switch_that_may_have_changed_is_left_to_pandoc(setting: str) -> None:
    source = rf"\newif\iflong\longtrue{setting}\iflong A\else B\fi"

    assert resolve_conditionals(source) == source
