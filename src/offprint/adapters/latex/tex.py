"""Small readers of TeX syntax: groups, options, commands and environments. Pure.

They know braces, escapes and environment nesting, and nothing about what a command means.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

_SPACE = re.compile(r"[ \t]*\n?[ \t]*")
_ENVIRONMENT = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")


def skip_space(text: str, at: int) -> int:
    """Skip blanks and at most one line end: a blank line ends a paragraph, not an argument."""
    found = _SPACE.match(text, at)
    return found.end() if found else at


def read_group(
    text: str, at: int, opening: str = "{", closing: str = "}"
) -> tuple[str, int] | None:
    """Read a balanced group, after any space. Returns what's inside and where it ends.

    Square brackets only count outside braces, as in TeX: `[a {]} b]` is one option.
    """
    at = skip_space(text, at)
    if not text.startswith(opening, at):
        return None
    depth = 0
    braces = 0
    index = at
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 2
            continue
        if opening != "{" and character in "{}":
            braces += 1 if character == "{" else -1
        elif character == opening and braces == 0:
            depth += 1
        elif character == closing and braces == 0:
            depth -= 1
            if depth == 0:
                return text[at + 1 : index], index + 1
        index += 1
    return None


def read_option(text: str, at: int) -> tuple[str | None, int]:
    """Read an optional `[...]`. Returns `None` and the same place if there isn't one."""
    found = read_group(text, at, "[", "]")
    return found if found is not None else (None, at)


@dataclass(frozen=True, slots=True)
class Command:
    """A command with its arguments, as they are in the text."""

    name: str
    option: str | None
    arguments: tuple[str, ...]
    start: int
    end: int
    starred: bool = False


def find_commands(text: str, name: str, arguments: int) -> Iterator[Command]:
    """Every complete use of `\\name`. `name` is a regular expression."""
    pattern = re.compile(rf"\\({name})(?![A-Za-z@])(\*)?")
    at = 0
    while (found := pattern.search(text, at)) is not None:
        at = found.end()
        if _is_escaped(text, found.start()):
            continue
        option, end = read_option(text, at) if arguments else (None, at)
        groups: list[str] = []
        for _ in range(arguments):
            group = read_group(text, end)
            if group is None:
                break
            groups.append(group[0])
            end = group[1]
        if len(groups) == arguments:
            starred = found.group(2) is not None
            yield Command(found.group(1), option, tuple(groups), found.start(), end, starred)
            at = end


def _is_escaped(text: str, at: int) -> bool:
    """Whether the backslash at `at` is the second half of `\\\\`."""
    before = at
    while before > 0 and text[before - 1] == "\\":
        before -= 1
    return (at - before) % 2 == 1


def replace_commands(
    text: str, name: str, arguments: int, replace: Callable[[Command], str]
) -> str:
    """Replace every `\\name` with its arguments, innermost last: the result isn't searched."""
    pieces: list[str] = []
    at = 0
    for command in find_commands(text, name, arguments):
        pieces += [text[at : command.start], replace(command)]
        at = command.end
    return "".join((*pieces, text[at:]))


@dataclass(frozen=True, slots=True)
class Environment:
    """An environment. `body` is what's between `\\begin{name}` and `\\end{name}`."""

    name: str
    body: str
    start: int
    end: int


def find_environments(text: str, name: str) -> Iterator[Environment]:
    """Every outermost environment whose name matches the regular expression `name`."""
    wanted = re.compile(name)
    at = 0
    while (found := _ENVIRONMENT.search(text, at)) is not None:
        at = found.end()
        if found.group(1) != "begin" or not wanted.fullmatch(found.group(2)):
            continue
        if _is_escaped(text, found.start()):
            continue
        closing = _matching_end(text, found.group(2), found.end())
        if closing is not None:
            yield Environment(
                found.group(2), text[found.end() : closing[0]], found.start(), closing[1]
            )
            at = closing[1]


def _matching_end(text: str, name: str, at: int) -> tuple[int, int] | None:
    depth = 1
    for found in _ENVIRONMENT.finditer(text, at):
        if found.group(2) == name:
            depth += 1 if found.group(1) == "begin" else -1
            if depth == 0:
                return found.start(), found.end()
    return None


def replace_environments(text: str, name: str, replace: Callable[[Environment], str]) -> str:
    """Replace every outermost environment matching `name`."""
    pieces: list[str] = []
    at = 0
    for environment in find_environments(text, name):
        pieces += [text[at : environment.start], replace(environment)]
        at = environment.end
    return "".join((*pieces, text[at:]))


def split_top_level(text: str, separator: str) -> list[str]:
    """Split at `separator`, a regular expression, outside braces and inner environments."""
    pattern = re.compile(rf"(?P<separator>{separator})|\\(?:begin|end)\s*\{{[^{{}}]*\}}|\\.|[{{}}]")
    parts: list[str] = []
    depth = 0
    start = 0
    for found in pattern.finditer(text):
        token = found.group()
        if found.group("separator") is not None:
            if depth == 0:
                parts.append(text[start : found.start()])
                start = found.end()
        elif token == "{" or token.startswith("\\begin"):
            depth += 1
        elif token == "}" or token.startswith("\\end"):
            depth -= 1
    parts.append(text[start:])
    return parts


_MATH_ENVIRONMENTS = (
    r"(?:equation|align|flalign|alignat|xalignat|gather|eqnarray|multline|displaymath|math"
    r"|dmath)\*?"
)


def maths_pattern(environments: str = "") -> re.Pattern[str]:
    """Find maths, and `environments`, as the group `maths`. Pure.

    What could hide a `$` matches first, outside the group: an escape, such as the `\\\\` in
    `\\\\$x$`, and code.
    """
    names = "|".join(filter(None, (_MATH_ENVIRONMENTS, environments)))
    return re.compile(
        rf"""
          \\begin\{{(?P<code>verbatim\*?|Verbatim|lstlisting|minted|alltt)\}}.*?\\end\{{(?P=code)\}}
        | \\verb\*?(?P<bar>[^\sA-Za-z*]).*?(?P=bar)
        | \\(?:lstinline|mintinline\{{[^{{}}]*\}})(?:\[[^\]]*\])?
            (?P<line>[^\sA-Za-z*\[{{]).*?(?P=line)
        | (?P<maths>
              \\begin\{{(?P<name>{names})\}}.*?\\end\{{(?P=name)\}}
            | \\\[.*?\\\]
            | \\\(.*?\\\)
            | \$\$.*?(?<!\\)\$\$
            | \$(?:\\.|[^$\\])*\$
          )
        | \\[^A-Za-z]
        """,
        re.VERBOSE | re.DOTALL,
    )


def replace_maths(text: str, replace: Callable[[str], str], environments: str = "") -> str:
    """Replace every formula, and every one of `environments`."""

    def swap(found: re.Match[str]) -> str:
        maths = found.group("maths")
        return found.group() if maths is None else replace(maths)

    return maths_pattern(environments).sub(swap, text)
