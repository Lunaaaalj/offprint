"""Take a display apart: which rows print a number, and the LaTeX of each. Pure.

The IR gives an `Equation` one number, so an `align` with three numbered rows becomes three
equations. Rows without a number stay with the next one that has it, aligned as in the paper.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from offprint.adapters.latex.tex import (
    find_commands,
    read_group,
    replace_commands,
    split_top_level,
)

# How each environment's rows are set once they're on their own, for MathJax.
_ROWS = {
    "align": "aligned",
    "flalign": "aligned",
    "alignat": "aligned",
    "xalignat": "aligned",
    "gather": "gathered",
    "eqnarray": "eqnarray",
}
_OUTER = re.compile(r"\\begin\{([A-Za-z]+)(\*?)\}")
_SILENT = re.compile(r"\\(?:nonumber|notag)(?![A-Za-z])")
_ROW_END = r"\\\\(?:\*)?(?:[ \t]*\[[^\]\n]*\])?"
# Layout that means nothing in an image of one formula.
_LAYOUT = re.compile(
    r"\\(?:displaybreak(?:\[\d\])?|allowdisplaybreaks(?:\[\d\])?|allowbreak|break|noindent"
    r"|phantomsection|centering|hfill|hfil|relax|protect|small|footnotesize|normalsize|qedhere)(?![A-Za-z])"
)
_VSPACE = r"vspace|vskip"
DRAWN = re.compile(r"\\begin\{(?:tikzcd|tikzpicture|CD|diagram|forest)\}|\\xymatrix(?![A-Za-z])")
"""Diagrams, which MathJax can't set."""


@dataclass(frozen=True, slots=True)
class Formula:
    """What one number, or none, stands beside."""

    latex: str
    numbered: bool
    tag: str | None = None
    labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Interlude:
    """Text between two rows, from `\\intertext`."""

    latex: str


def read_display(source: str) -> Iterator[Formula | Interlude]:
    """Split what pandoc returns for a display: `\\[...\\]` as its content, others whole."""
    text = source.strip()
    found = _OUTER.search(text)
    whole = found is not None and _only_labels(text[: found.start()])
    if (
        found is None
        or not whole
        or not text.endswith(rf"\end{{{found.group(1)}{found.group(2)}}}")
    ):
        yield from _single(text, numbered=False)
        return
    name, starred = found.group(1), bool(found.group(2))
    outside = _labels(text[: found.start()])
    body = text[found.end() : -len(rf"\end{{{name}{found.group(2)}}}")]
    if name in _ROWS:
        if name in ("alignat", "xalignat"):
            group = read_group(body, 0)
            body = body[group[1] :] if group else body
        yield from _rows(body, name, starred, outside)
    elif name in ("equation", "displaymath", "math", "dmath"):
        yield from _single(body, numbered=not starred and name != "displaymath", labels=outside)
    elif name == "multline":
        inner = rf"\begin{{multline*}}{body.strip()}\end{{multline*}}"
        yield from _single(inner, numbered=not starred, labels=outside)
    else:
        # `aligned`, `array` and the like print no number of their own.
        yield from _single(text, numbered=False)


def _only_labels(text: str) -> bool:
    return not replace_commands(text, "label", 1, lambda _: "").strip()


def _labels(text: str) -> list[str]:
    return [command.arguments[0].strip() for command in find_commands(text, "label", 1)]


def _single(text: str, *, numbered: bool, labels: list[str] | None = None) -> Iterator[Formula]:
    found = (*(labels or ()), *_labels(text))
    tags = [command.arguments[0].strip() for command in find_commands(text, "tag", 1)]
    silent = _SILENT.search(text) is not None
    latex = clean(text)
    if latex or found:
        tag = ", ".join(tags) or None
        yield Formula(latex, tag is not None or (numbered and not silent), tag, found)


_ACCENTED = re.compile(
    r"\\(widehat|widetilde|overline|underline|hat|bar|tilde|vec|dot|ddot|check|breve)\s*"
    r"(\\(?:operatorname\*?|math(?:bf|rm|cal|bb|sf|frak|it|scr)|boldsymbol|bm)\s*)(?=\{)"
)


def brace_accented(latex: str) -> str:
    """A macro under a hat leaves `\\hat\\operatorname{x}`, and MathJax needs braces there."""
    at = 0
    while (found := _ACCENTED.search(latex, at)) is not None:
        group = read_group(latex, found.end())
        if group is None:
            break
        inner = latex[found.start(2) : group[1]]
        latex = rf"{latex[: found.start(2)]}{{{inner}}}{latex[group[1] :]}"
        at = found.start(2)
    return latex


def clean(latex: str) -> str:
    """Drop labels, tags and layout, which say nothing about how the formula looks.

    Each leaves a space, or `\\quad\\label{x}a` would become the unknown command `\\quada`.
    """
    latex = replace_commands(latex, "label|tag", 1, lambda _: " ")
    latex = brace_accented(replace_commands(latex, "setlength", 2, lambda _: " "))
    latex = replace_commands(latex, _VSPACE, 1, lambda _: " ")
    # What's left of a macro for upright text, used inside `\\text` already.
    latex = re.sub(r"\\text[a-z]*\{\s*\\text[a-z]*\{([^{}]*)\}\s*\}", r"\\text{\1}", latex)
    latex = _LAYOUT.sub(" ", _SILENT.sub(" ", latex))
    # A blank line inside a formula is an error in TeX and in MathJax.
    return re.sub(r"\n\s*\n+", "\n", latex).strip()


def _rows(body: str, name: str, starred: bool, outside: list[str]) -> Iterator[Formula | Interlude]:
    """One formula per number. Rows with none wait for the next row that has one."""
    pending: list[str] = []
    labels = list(outside)
    for part in _interludes(body):
        if isinstance(part, Interlude):
            if pending:
                yield Formula(_join(pending, name), False, None, tuple(labels))
                pending, labels = [], []
            yield part
            continue
        for row in split_top_level(part, _ROW_END):
            own = list(_single(row, numbered=not starred))
            if not own:
                continue
            labels += own[0].labels
            if own[0].latex:
                pending.append(own[0].latex)
            if own[0].numbered and pending:
                yield Formula(_join(pending, name), True, own[0].tag, tuple(labels))
                pending, labels = [], []
    if pending:
        yield Formula(_join(pending, name), False, None, tuple(labels))


def _interludes(body: str) -> Iterator[str | Interlude]:
    at = 0
    for command in find_commands(body, "intertext|shortintertext", 1):
        yield body[at : command.start]
        yield Interlude(command.arguments[0])
        at = command.end
    yield body[at:]


def _join(rows: list[str], name: str) -> str:
    """Set rows as their environment did. One row with nothing to align needs none."""
    inner = _ROWS[name]
    if len(rows) == 1 and "&" not in rows[0]:
        return rows[0]
    content = "\\\\\n".join(rows)
    if inner == "eqnarray":
        return rf"\begin{{array}}{{rcl}}{content}\end{{array}}"
    return rf"\begin{{{inner}}}{content}\end{{{inner}}}"
