"""What a LaTeX source says it holds, read apart from pandoc, for the QA gate.

The mapper walks pandoc's tree. If this did too, it would miss what pandoc drops, and
`coverage.words` could never fail. So this scans the source text, and what it doesn't recognise
counts as text. The two do share LaTeX's counting rules (`numbering`): a number both get wrong the
same way isn't caught here, only by the fixtures, whose numbers were checked against their PDFs.

A source has no pages, so `SourceEvidence.pages` is `None` and text is placed by section.
"""

import re
from collections.abc import Iterator, Sequence
from pathlib import Path

from offprint.adapters.latex import PreparedSource, prepare
from offprint.adapters.latex.archive import read_archive
from offprint.adapters.latex.classes import document_class, layout_commands
from offprint.adapters.latex.displays import Formula, read_display
from offprint.adapters.latex.normalize import (
    ALGORITHM,
    APPENDIX,
    COUNTER,
    DRAWING,
    MARK,
    SUBEQUATIONS,
    SUBEQUATIONS_END,
    TABLE,
    UNNUMBERED,
    Macro,
    plain_tag,
    read_macros,
)
from offprint.adapters.latex.numbering import Counters, Repeats, letter
from offprint.adapters.latex.plain import plain_tex
from offprint.adapters.latex.references import REFERENCE_COMMANDS
from offprint.adapters.latex.tex import (
    find_commands,
    find_environments,
    read_group,
    read_option,
    replace_commands,
    replace_environments,
    replace_maths,
)
from offprint.extraction import SourceCaption, SourceEquation, SourceEvidence, SourceText

_HEADINGS = ("chapter", "section", "subsection", "subsubsection")
_EQUATIONS = r"(?:equation|align|flalign|alignat|xalignat|gather|eqnarray|multline)\*?"
_MATH = rf"{_EQUATIONS}|displaymath|math|dmath\*?|(?:aligned|array|gathered|split|cases)\*?"
_DRAWINGS = (
    rf"{DRAWING}|tikzpicture|pspicture|picture|forest|circuitikz|tikzcd|axis|prooftree|overpic"
)
_TABLES = "tabular|longtable"
_IMAGES = re.compile(rf"\\includegraphics(?![A-Za-z])|\\begin\{{(?:{_DRAWINGS})\}}")
_TOKEN = re.compile(
    r"\\\\|\\\[(?P<display>.*?)\\\]|"
    rf"\\(?P<mark>{MARK})\{{(?P<note>[^{{}}]*)\}}"
    rf"|\\(?P<heading>{'|'.join(_HEADINGS)})(?P<star>\*?)(?=\s*[\[{{])"
    rf"|\\begin\{{(?P<env>{_EQUATIONS}|figure|{_TABLES}|{_DRAWINGS})\}}"
    r"|\\(?P<image>includegraphics)(?![A-Za-z])",
    re.DOTALL,
)
# Commands whose arguments aren't words of the paper, and how many each takes.
_SILENT = {
    1: "label|includegraphics|bibliography|bibliographystyle|addbibresource|input|include|nocite"
    r"|vspace|hspace|vskip|hskip|color|pagestyle|thispagestyle|url|path|usepackage|cline|cmidrule"
    rf"|captionsetup|hypersetup|newcounter|setcitestyle|graphicspath|{MARK}"
    rf"|[A-Za-z]*cite[A-Za-z]*|{'|'.join(sorted(REFERENCE_COMMANDS))}",
    2: "setlength|addtolength|setcounter|addtocounter|fontsize|definecolor",
}


def read_evidence(path: Path) -> SourceEvidence:
    """Read what the QA gate compares the book with. It takes no part in the conversion."""
    return collect_evidence(prepare(read_archive(path)))


def collect_evidence(source: PreparedSource) -> SourceEvidence:
    """Read what a prepared source holds. Pure."""
    body = source.body.text
    scan = _Scan(source)
    scan.run(body)
    return SourceEvidence(
        pages=None,
        texts=tuple(_texts(body, [*read_macros(source.preamble), *read_macros(body)])),
        captions=tuple(scan.captions),
        equations=tuple(scan.equations),
    )


class _Scan:
    """Walks the source once, counting what prints a number."""

    def __init__(self, source: PreparedSource) -> None:
        self.counters = Counters(document_class(source.flat.preamble))
        self.counters.configure(source.preamble)
        self.commands = source.body.counters
        self.captions: list[SourceCaption] = []
        self.equations: list[SourceEquation] = []
        self.repeats = Repeats()
        self._unnumbered = {"figure": 0, "table": 0}
        self._subequation: tuple[str, int] | None = None

    def run(self, text: str) -> None:
        at = 0
        while (found := _TOKEN.search(text, at)) is not None:
            at = found.end()
            if found.group("display") is not None:
                self._equations(found.group("display"))
            elif found.group("mark"):
                self._mark(found.group("note"))
            elif found.group("heading"):
                if not found.group("star"):
                    self.counters.step(found.group("heading"))
            elif found.group("image"):
                self._images(1, None)
            elif found.group("env"):
                name = found.group("env")
                environment = next(find_environments(text[found.start() :], re.escape(name)), None)
                if environment is not None:
                    self._environment(name, environment.body)
                    at = found.start() + environment.end

    def _mark(self, note: str) -> None:
        if note.startswith(COUNTER):
            self.counters.configure(self.commands[int(note.removeprefix(COUNTER))])
        elif note == APPENDIX:
            self.counters.appendix()
        elif note == SUBEQUATIONS:
            self._subequation = (self.counters.step("equation"), 0)
        elif note == SUBEQUATIONS_END:
            self._subequation = None

    def _environment(self, name: str, body: str) -> None:
        if re.fullmatch(_EQUATIONS, name):
            self._equations(rf"\begin{{{name}}}{body}\end{{{name}}}")
        elif name == "figure":
            self._figure(body)
        elif re.fullmatch(_TABLES, name):
            caption = _main_caption(body) if name == "longtable" else None
            self._tables(1, caption)
        else:
            self._images(1, None)

    def _equations(self, display: str) -> None:
        for part in read_display(display):
            if not isinstance(part, Formula) or not part.numbered:
                continue
            if part.tag is not None:
                number = plain_tag(part.tag)
            elif self._subequation is not None:
                parent, count = self._subequation
                self._subequation = (parent, count + 1)
                number = f"{parent}{letter(count + 1)}"
            else:
                number = self.counters.step("equation")
            if part.latex:
                self.equations.append(SourceEquation(number=number))

    def _figure(self, body: str) -> None:
        caption = _main_caption(body)
        if rf"\{MARK}{{{TABLE}}}" in body:
            self._table(body)
            return
        algorithm = rf"\{MARK}{{{ALGORITHM}}}" in body
        number = None
        if _prints_number(caption):
            number = self.counters.step("algorithm" if algorithm else "figure")
        shown = f"Algorithm {number}" if algorithm and number else number
        tables = sum(1 for _ in find_environments(body, _TABLES))
        images = len(_IMAGES.findall(replace_environments(body, _TABLES, lambda _: "")))
        if images or not tables:
            # A figure with nothing in it is still one the source promises.
            self._images(max(images, 1), shown)
        self._tables(tables, None)
        self._nested(body)

    def _table(self, body: str) -> None:
        caption = _main_caption(body)
        tables = sum(1 for _ in find_environments(body, _TABLES))
        images = len(_IMAGES.findall(body)) if not tables else 0
        if images:
            number = self.counters.step("table") if _prints_number(caption) else None
            self._images(images, f"Table {number}" if number else None)
        else:
            self._tables(max(tables, 1), caption)
        self._nested(body)

    def _nested(self, body: str) -> None:
        for environment in find_environments(body, _EQUATIONS):
            self._environment(environment.name, environment.body)

    def _images(self, count: int, number: str | None) -> None:
        for index in range(1, count + 1):
            base = number
            if base is None:
                self._unnumbered["figure"] += 1
                base = f"U{self._unnumbered['figure']}"
            shown = base if index == 1 or number is None else f"{base}.{index}"
            self.captions.append(
                SourceCaption(kind="figure", number=self.repeats.name("figure", shown))
            )

    def _tables(self, count: int, caption: str | None) -> None:
        """Number the tables of one float as the IR does: `1`, `1.2`."""
        shown = self.counters.step("table") if count and _prints_number(caption) else None
        for index in range(1, count + 1):
            if shown is not None:
                number = self.repeats.name("table", shown if index == 1 else f"{shown}.{index}")
            else:
                self._unnumbered["table"] += 1
                number = f"U{self._unnumbered['table']}"
            self.captions.append(SourceCaption(kind="table", number=number))


def _main_caption(body: str) -> str | None:
    """The caption of a float, not of a part of it."""
    own = replace_environments(body, "subfigure|subtable", lambda _: "")
    return next((command.arguments[0] for command in find_commands(own, "caption", 1)), None)


def _prints_number(caption: str | None) -> bool:
    return bool(caption and caption.strip()) and UNNUMBERED not in caption


# Text


def _texts(body: str, macros: Sequence[Macro] = ()) -> Iterator[SourceText]:
    """The words of each section, without maths, drawings or the names of things."""
    text = replace_environments(body, _DRAWINGS, lambda _: " ")
    text = replace_environments(text, _MATH, _intertext)
    text = replace_maths(text, lambda _: " ")
    for macro in read_macros(text):
        text = text.replace(macro.source, " ")
    for macro in macros:
        # `\\newcommand{\\todo}[1]{}` hides what it's given.
        if macro.parameters and "#" not in macro.body and macro.name[-1].isalpha():
            text = replace_commands(text, macro.name[1:], macro.parameters, lambda _: " ")
    text = replace_commands(text, "multicolumn", 3, lambda cell: f" {cell.arguments[2]} ")
    for arguments, names in _SILENT.items():
        text = replace_commands(text, names, arguments, lambda _: " ")
    text = replace_commands(text, "href", 2, lambda command: command.arguments[1])
    text = _drop_tags(text)
    section = "Front matter"
    at = 0
    for command in find_commands(text, "|".join(_HEADINGS), 1):
        yield from _piece(text[at : command.start], section)
        section = plain_tex(command.arguments[0]) or section
        yield from _piece(command.arguments[0], section)
        at = command.end
    yield from _piece(text[at:], section)


def _intertext(environment) -> str:
    """Maths isn't compared word by word, but a sentence between two rows is text."""
    found = find_commands(environment.body, "intertext|shortintertext", 1)
    pieces = (replace_maths(command.arguments[0], lambda _: " ") for command in found)
    return " ".join((" ", *pieces, " "))


def _drop_tags(text: str) -> str:
    """Drop `\\begin` and `\\end` with what they take, and the options of any command."""
    pieces: list[str] = []
    at = 0
    for found in re.finditer(r"\\(begin|end)\s*\{([^{}]*)\}|\\([A-Za-z]+)\*?(?=\s*[\[{])", text):
        if found.start() < at or found.group(3) in _HEADINGS:
            continue
        pieces.append(text[at : found.start()])
        at = found.end()
        if found.group(1) == "end":
            pieces.append(" ")
            continue
        option, after = read_option(text, at)
        name = found.group(2) or found.group(3)
        if found.group(1) and re.fullmatch(_TABLES, name):
            group = read_group(text, after)
            after = group[1] if group else after
            option = None
        elif found.group(3) and name in layout_commands():
            group = read_group(text, after)
            after = group[1] if group else after
            option = None
        # A theorem's or an item's option is text: its name, or its label.
        keep = option is not None and (found.group(1) is not None or name == "item")
        pieces.append(f" {option} " if keep and "=" not in option else " ")
        at = after
    return "".join((*pieces, text[at:]))


def _piece(text: str, section: str) -> Iterator[SourceText]:
    for paragraph in re.split(r"\n\s*\n", text):
        if words := plain_tex(paragraph):
            yield SourceText(text=words, section=section)
