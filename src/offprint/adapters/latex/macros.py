"""The macros a source defines, read without running TeX. Pure."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from offprint.adapters.latex.tex import read_group, read_option

_DEFINITION = re.compile(
    r"\\(?:(?P<new>(?:re)?newcommand|providecommand|DeclareRobustCommand)\*?"
    r"|(?P<operator>DeclareMathOperator)\*?"
    r"|(?P<tex>[gex]?def))(?![A-Za-z])"
)
_NAME = re.compile(r"\s*(?:\{\s*(\\[A-Za-z@]+|\\.)\s*\}|(\\[A-Za-z@]+|\\[^A-Za-z@]))")
_PARAMETERS = re.compile(r"(?:#\d)*(?=\{)")


@dataclass(frozen=True, slots=True)
class Macro:
    name: str
    """With its backslash."""
    parameters: int
    default: str | None
    body: str
    source: str
    operator: bool = False


def read_macros(text: str) -> Iterator[Macro]:
    """The macros a text defines, in order. Ones with delimited parameters are left out."""
    at = 0
    while (found := _DEFINITION.search(text, at)) is not None:
        at = found.end()
        name = _NAME.match(text, at)
        if name is None:
            continue
        count, default, end = 0, None, name.end()
        if found.group("new"):
            number, end = read_option(text, end)
            count = int(number) if number and number.strip().isdecimal() else 0
            default, end = read_option(text, end)
        elif found.group("tex"):
            parameters = _PARAMETERS.match(text, end)
            if parameters is None:
                continue
            count, end = len(parameters.group()) // 2, parameters.end()
        body = read_group(text, end)
        if body is None:
            continue
        at = body[1]
        yield Macro(
            name=name.group(1) or name.group(2),
            parameters=count,
            default=default,
            body=body[0],
            source=text[found.start() : at],
            operator=found.group("operator") is not None,
        )
