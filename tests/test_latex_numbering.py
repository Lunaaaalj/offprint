"""LaTeX's counters, replayed."""

import pytest

from offprint.adapters.latex.classes import document_class, layout_commands
from offprint.adapters.latex.numbering import Counters, letter, roman


def counters(preamble: str) -> Counters:
    found = Counters(document_class(preamble))
    found.configure(preamble)
    return found


def test_theorems_share_a_counter_and_restart_with_the_section() -> None:
    count = counters(
        r"\documentclass{amsart}\newtheorem{thm}{Theorem}[section]\newtheorem{lem}[thm]{Lemma}"
        r"\newtheorem*{claim}{Claim}"
    )
    count.step("section")

    assert count.step(count.theorems["thm"].counter) == "1.1"
    assert count.step(count.theorems["lem"].counter) == "1.2"
    count.step("section")
    assert count.step(count.theorems["lem"].counter) == "2.1"
    assert count.theorems["claim"].counter is None


def test_an_aliased_counter_is_the_other_one() -> None:
    # arXiv 2610.17303 shares its counters through aliascnt, so that \autoref can tell them apart.
    count = counters(
        r"\newtheorem{theorem}{Theorem}[section]\newaliascnt{lemma}{theorem}"
        r"\newtheorem{lemma}[lemma]{Lemma}"
    )
    count.step("section")
    count.step("theorem")

    assert count.step(count.theorems["lemma"].counter) == "1.2"


def test_equations_within_sections_and_the_appendix() -> None:
    count = counters(r"\numberwithin{equation}{section}")
    count.step("section")
    assert count.step("equation") == "1.1"

    count.configure(r"\appendix")

    assert count.step("section") == "A"
    assert count.step("equation") == "A.1"
    assert count.in_appendix


def test_a_supplement_starts_again_with_its_own_prefix() -> None:
    # arXiv 2611.06376 numbers its appendix S1, S2, ...
    count = counters("")
    count.step("equation")
    count.configure(r"\renewcommand{\theequation}{S\arabic{equation}}\setcounter{equation}{0}")

    assert count.step("equation") == "S1"


def test_renewcommand_needs_no_braces_around_the_name() -> None:
    count = counters(r"\renewcommand\thefigure{\Alph{figure}}")

    assert count.step("figure") == "A"


@pytest.mark.parametrize(
    ("name", "expected"),
    [("article", "1.1"), ("IEEEtran", "I-A"), ("revtex4-2", "I.A"), ("unheard-of", "1.1")],
)
def test_the_class_says_how_sections_are_numbered(name: str, expected: str) -> None:
    count = counters(rf"\documentclass[10pt]{{{name}}}")
    count.step("section")

    assert count.step("subsection") == expected


def test_books_number_by_chapter() -> None:
    count = counters(r"\documentclass{book}")
    count.step("chapter")
    count.step("section")

    assert count.number("section") == "1.1"
    assert count.step("equation") == "1.1"


def test_a_style_says_if_a_theorem_is_in_italics() -> None:
    count = counters(
        r"\newtheorem{a}{A}\theoremstyle{definition}\newtheorem{b}{B}"
        r"\theoremstyle{plain}\newtheorem{c}{C}"
    )

    assert [count.theorems[name].italic for name in "abc"] == [True, False, True]


def test_letters_and_roman_numerals() -> None:
    assert [letter(n) for n in (0, 1, 26)] == ["", "a", "z"]
    assert [roman(n) for n in (1, 4, 9, 14, 40)] == ["i", "iv", "ix", "xiv", "xl"]


def test_layout_commands_hold_no_backslashes() -> None:
    assert "maketitle" in layout_commands()
    assert all(name.isalpha() for name in layout_commands())
