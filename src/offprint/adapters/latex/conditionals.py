"""TeX's own conditions: keep the branch that `\\iffalse` or a `\\newif` switch chooses. Pure.

Only conditions whose value is known from the source are decided. The rest, such as `\\ifx`, stay
as they are for pandoc.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from offprint.adapters.latex.macros import Macro, read_macros

_TOKEN = re.compile(
    r"\\\\"
    r"|\\let\s*\\if(?P<let>[A-Za-z@]+)\s*=?\s*\\if(?P<to>true|false)(?![A-Za-z@])"
    r"|\\newif\s*\\if(?P<new>[A-Za-z@]+)"
    r"|\\if(?P<test>[A-Za-z@]*)"
    r"|\\(?P<word>else|fi)(?![A-Za-z@])"
    r"|\\(?P<name>[A-Za-z@]+?)(?P<value>true|false)(?![A-Za-z@])"
)
# Commands that start like a condition and have no `\fi`: `\iff` is a symbol, and packages have
# tests that take their branches as arguments.
_NOT_CONDITIONS = re.compile(
    r"f|thenelse|bool|toggle|blank|notblank|undef|csdef|csundef|strequal|strempty|empty"
    r"|def(?:empty|void|macro|string|strequal|counter)|num(?:comp|equal|greater|less|odd)"
    r"|boolexpr|NoValueTF|ValueTF|BooleanTF"
)


@dataclass
class _Condition:
    value: bool | None
    """`None` if it can't be decided here."""
    in_else: bool = False

    @property
    def shown(self) -> bool:
        return self.value is None or self.value != self.in_else


def resolve_conditionals(text: str, state: dict[str, bool | None] | None = None) -> str:
    """Drop the branches TeX wouldn't read. `state` holds the switches so far, and is updated.

    A switch whose value depends on something unknown is `None`, and its branches all stay. If a
    decided condition never ends, nothing is dropped. Losing text is worse than keeping it.
    """
    state = {} if state is None else state
    definitions = [(at, at + len(macro.source), macro) for at, macro in _located_macros(text)]
    unsure = {name for name, value in state.items() if value is None}
    unsure |= _set_by_calls(text, definitions)
    while True:
        # Finding one more switch that can't be decided changes what came before it.
        resolved, changed = _resolve(text, state, unsure, definitions)
        found = {name for name, value in changed.items() if value is None} - unsure
        if not found:
            state.update(changed)
            return resolved
        unsure |= found


def _located_macros(text: str) -> Iterator[tuple[int, Macro]]:
    at = 0
    for macro in read_macros(text):
        at = text.index(macro.source, at)
        yield at, macro
        at += len(macro.source)


def _set_by_calls(text: str, definitions: Sequence[tuple[int, int, Macro]]) -> set[str]:
    """Switches set by a macro that the text calls, such as `\\newcommand{\\conf}{\\longfalse}`."""
    found: set[str] = set()
    for start, end, macro in definitions:
        names = {name for name, _ in _SETTING.findall(macro.body)}
        call = re.compile(re.escape(macro.name) + r"(?![A-Za-z@])")
        if names and any(not start <= use.start() < end for use in call.finditer(text)):
            found |= names
    return found


_SETTING = re.compile(r"\\([A-Za-z@]+?)(true|false)(?![A-Za-z@])")


def _resolve(
    text: str,
    state: dict[str, bool | None],
    unsure: set[str],
    definitions: Sequence[tuple[int, int, Macro]],
) -> tuple[str, dict[str, bool | None]]:
    changed: dict[str, bool | None] = {**state, **dict.fromkeys(unsure)}
    stack: list[_Condition] = []
    pieces: list[str] = []
    at = 0
    for found in _TOKEN.finditer(text):
        shown = all(condition.shown for condition in stack)
        if shown:
            pieces.append(text[at : found.start()])
        at = found.end()
        keep = shown
        if found.group("let"):
            if shown:
                _set(changed, found.group("let"), found.group("to") == "true", stack, unsure)
            keep = False
        elif found.group("new"):
            name = found.group("new")
            if shown and name not in unsure:
                changed[name] = False
            # Pandoc needs the declaration of a switch that's left to it.
            keep = shown and name in unsure
        elif found.group("test") is not None:
            name = found.group("test")
            if not _NOT_CONDITIONS.fullmatch(name):
                value = {"true": True, "false": False}.get(name, changed.get(name))
                stack.append(_Condition(value))
                keep = shown and value is None
        elif found.group("word") and stack:
            keep = shown and stack[-1].value is None
            if found.group("word") == "else":
                stack[-1].in_else = True
            else:
                # An undecided condition inside a shown branch keeps its `\fi`.
                stack.pop()
        elif found.group("name") and found.group("name") in changed:
            name = found.group("name")
            # In a definition it does nothing until someone calls it, which `unsure` covers.
            defining = any(start <= found.start() < end for start, end, _ in definitions)
            if shown and not defining:
                _set(changed, name, found.group("value") == "true", stack, unsure)
            keep = shown and (defining or name in unsure)
        if keep:
            pieces.append(found.group())
    if any(condition.value is not None for condition in stack):
        return text, changed
    if all(condition.shown for condition in stack):
        pieces.append(text[at:])
    return "".join(pieces), changed


def _set(
    changed: dict[str, bool | None],
    name: str,
    value: bool,
    stack: Sequence[_Condition],
    unsure: set[str],
) -> None:
    """Set a switch, or give up on it if a condition nobody can decide is around."""
    undecided = any(condition.value is None for condition in stack)
    changed[name] = None if undecided or name in unsure else value
