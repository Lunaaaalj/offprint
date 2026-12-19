"""Pandoc's inline nodes to IR runs.

A paragraph can hold a displayed formula, even inside emphasis, and the IR can't. So `Inliner`
returns pieces: runs, with the displays between them, which the block mapper gives their own blocks.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from offprint.adapters.latex.displays import clean
from offprint.adapters.latex.normalize import MARK
from offprint.adapters.latex.pandoc import Node
from offprint.adapters.latex.plain import compose, plain_tex
from offprint.adapters.latex.references import (
    REFERENCE_COMMANDS,
    Citations,
    cite_command,
    reference_note,
)
from offprint.adapters.latex.tex import read_group, read_option
from offprint.ir import Bold, Cite, Italic, Link, MathInline, Run, Runs, Sub, Sup, Text

_COMMAND = re.compile(r"\\([A-Za-z@]+)\*?")
_WRAPPERS = {
    "Emph": Italic,
    "Underline": Italic,
    "Strong": Bold,
    "Superscript": Sup,
    "Subscript": Sub,
}
_QUOTES = {
    "DoubleQuote": ("\N{LEFT DOUBLE QUOTATION MARK}", "\N{RIGHT DOUBLE QUOTATION MARK}"),
    "SingleQuote": ("\N{LEFT SINGLE QUOTATION MARK}", "\N{RIGHT SINGLE QUOTATION MARK}"),
}
_HREF = re.compile(r"(?:https?|ftp|mailto):", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DisplayMath:
    latex: str


@dataclass(frozen=True, slots=True)
class InlineImage:
    """An image in running text, or in a figure's content."""

    target: str
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Fragment:
    """LaTeX with no mapping, which needs drawing."""

    latex: str


type Piece = Run | DisplayMath | InlineImage | Fragment


def command_name(raw: str) -> str | None:
    """The command a piece of raw LaTeX starts with, without its backslash."""
    found = _COMMAND.match(raw.strip())
    return found.group(1) if found else None


def arguments(raw: str) -> list[str]:
    """The braced arguments after a raw command, skipping its options."""
    found = _COMMAND.match(raw.strip())
    if found is None:
        return []
    text = raw.strip()
    at = found.end()
    groups: list[str] = []
    while True:
        _, at = read_option(text, at)
        group = read_group(text, at)
        if group is None:
            return groups
        groups.append(group[0])
        at = group[1]


def mark_note(raw: str) -> str | None:
    """What a normalisation step noted here, if this is one of its marks."""
    if command_name(raw) != MARK:
        return None
    found = arguments(raw)
    return found[0] if found else None


@dataclass
class Inliner:
    """Maps inline nodes. Everything that needs the rest of the paper goes through a callback."""

    on_raw: Callable[[str], Sequence[Piece]]
    """Says what raw LaTeX becomes. Labels, marks and counters are handled there too."""
    on_note: Callable[[list[Node]], Run]
    citations: Citations | None = None
    cited: dict[str, None] = field(default_factory=dict)
    entries: dict[str, str] = field(default_factory=dict)
    """The text of each reference, by key, when citeproc wrote them."""

    def pieces(self, nodes: Iterable[Node]) -> list[Piece]:
        found: list[Piece] = []
        for node in nodes:
            found.extend(self._piece(node))
        return found

    def runs(self, nodes: Iterable[Node]) -> Runs:
        """For places that hold no display, such as a heading: one there becomes inline."""
        runs: list[Run] = []
        for piece in self.pieces(nodes):
            if isinstance(piece, DisplayMath):
                runs.append(_inline_math(piece.latex))
            elif isinstance(piece, InlineImage | Fragment):
                runs.append(Text("[image]"))
            else:
                runs.append(piece)
        return tuple(runs)

    def _piece(self, node: Node) -> Sequence[Piece]:
        kind, content = node["t"], node.get("c")
        if kind == "Str":
            return (Text(compose(content)),)
        if kind in ("Space", "SoftBreak", "LineBreak"):
            return (Text(" "),)
        if kind in _WRAPPERS:
            return _wrap(_WRAPPERS[kind], self.pieces(content))
        match kind:
            case "SmallCaps" | "Strikeout":
                return self.pieces(content)
            case "Span":
                return self.pieces(content[1])
            case "Quoted":
                left, right = _QUOTES[content[0]["t"]]
                return (Text(left), *self.pieces(content[1]), Text(right))
            case "Code":
                return (Text(content[1]),)
            case "Math":
                display = content[0]["t"] == "DisplayMath"
                return (DisplayMath(content[1]) if display else _inline_math(content[1]),)
            case "RawInline":
                return self.on_raw(content[1]) if content[0] in ("latex", "tex") else ()
            case "Note":
                return (self.on_note(content),)
            case "Link":
                return self._link(content)
            case "Image":
                return (InlineImage(content[2][0], tuple(map(tuple, content[0][2]))),)
            case "Cite":
                return self._cite(*content)
        return ()

    def _link(self, content: list) -> Sequence[Piece]:
        href = content[2][0]
        inner = self.pieces(content[1])
        if not _HREF.match(href):
            return inner
        return _wrap(lambda runs: Link(href, runs), inner)

    def _formatted(self, keys: list[str], runs: Runs) -> Runs:
        """A citation that citeproc has written."""
        if all(isinstance(run, Text) for run in runs):
            split = _split_citation("".join(run.text for run in runs), keys, self.entries)
            if split is not None:
                return split
        return (Cite(keys[0], runs),)

    def _cite(self, citations: list[Node], content: list[Node]) -> Sequence[Piece]:
        keys = [citation["citationId"] for citation in citations]
        self.cited.update(dict.fromkeys(keys or [""]))
        if not keys:
            return (Text("[?]"),)  # `\\cite{}`, reported with the citations that lead nowhere.
        if self.citations is None:
            return self._formatted(keys, self.runs(content))
        raw = next((node["c"][1] for node in content if node["t"] == "RawInline"), r"\cite")
        before = self.runs(citations[0]["citationPrefix"])
        after = self.runs(citations[-1]["citationSuffix"])
        printed = self.citations.cite(cite_command(raw), keys, before, after)
        return printed if printed is not None else (Cite(keys[0], (Text("[?]"),)),)


def _split_citation(text: str, keys: Sequence[str], entries: Mapping[str, str]) -> Runs | None:
    """Give each work in `(Smith 2020; Jones 2021)` its own link.

    Only if each part starts with a word of its own entry. The style may reorder or merge works,
    and a link to the wrong one is worse than a link to the first.
    """
    inner = text.removeprefix("(").removesuffix(")")
    parts = inner.split("; ")
    if len(keys) < 2 or len(parts) != len(keys):
        return None
    for key, part in zip(keys, parts, strict=True):
        if part.split(" ")[0].strip(",") not in entries.get(key, ""):
            return None
    runs: list[Run] = []
    for index, (key, part) in enumerate(zip(keys, parts, strict=True)):
        runs += [*((Text("; "),) if index else ()), Cite(key, (Text(part),))]
    left, right = text[: text.index(inner)], text[text.index(inner) + len(inner) :]
    return tuple(run for run in (Text(left), *runs, Text(right)) if run != Text(""))


def _inline_math(latex: str) -> Run:
    text = clean(latex)
    if not re.sub(r"\\(?:q?quad|[,;:!> ])|[~{}\s]", "", text):
        return Text(" ")  # `$\\quad$` is only a space.
    return MathInline(text, text)


def _wrap(wrapper: Callable[[Runs], Run], pieces: Sequence[Piece]) -> list[Piece]:
    """Style the runs, and close and reopen the style around anything that isn't one."""
    wrapped: list[Piece] = []
    pending: list[Run] = []

    def flush() -> None:
        if pending:
            wrapped.append(wrapper(tuple(pending)))
            pending.clear()

    for piece in pieces:
        if isinstance(piece, DisplayMath | InlineImage | Fragment):
            flush()
            wrapped.append(piece)
        else:
            pending.append(piece)
    flush()
    return wrapped


def raw_reference(raw: str) -> Text | None:
    """The note a cross-reference leaves, if this is one."""
    name = command_name(raw)
    if name not in REFERENCE_COMMANDS:
        return None
    labels = arguments(raw)
    return reference_note(name, labels[0]) if labels else None


def raw_text(raw: str) -> str:
    """The words in a command nobody knows: its arguments, read as plain text."""
    return plain_tex(" ".join(arguments(raw)))


def trailing(raw: str) -> str:
    """What's left of a raw command after its name, options and braced arguments."""
    text = raw.strip()
    found = _COMMAND.match(text)
    at = found.end() if found else 0
    while True:
        _, after = read_option(text, at)
        group = read_group(text, after)
        if group is None:
            return text[after:]
        at = group[1]
