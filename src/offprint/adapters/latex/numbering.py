"""LaTeX's counters: what number each section, theorem, equation and float prints.

Pandoc keeps no numbers, so this replays what LaTeX does. The rules come from the document class
(`classes.yaml`) and from the paper's own commands, read by `configure`.
"""

import re
from dataclasses import dataclass, field

from offprint.adapters.latex.classes import DocumentClass
from offprint.adapters.latex.tex import find_commands, read_group, read_option

_THE = re.compile(r"\\the([A-Za-z]+)|\\(arabic|alph|Alph|roman|Roman|fnsymbol)\s*\{\s*(\w+)\s*\}")
_THEOREM = re.compile(r"\\(?:newtheorem(\*?)\s*|theoremstyle\s*\{(\w+)\})")
_STYLING = re.compile(r"\\[A-Za-z]+\*?|[{}~]")
_ROMAN = (
    (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
    (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
)  # fmt: skip


_MAX_ROMAN = 4999


def roman(value: int) -> str:
    if value > _MAX_ROMAN:
        return str(value)
    text = ""
    for size, letters in _ROMAN:
        while value >= size:
            text += letters
            value -= size
    return text


def letter(value: int) -> str:
    """1 is `a`. 0 prints nothing, as in LaTeX, which stops at 26, and so do papers."""
    if value == 0:
        return ""
    return chr(ord("a") + value - 1) if 1 <= value <= 26 else str(value)


def format_counter(style: str, value: int) -> str:
    """What `\\roman` and the others print."""
    match style:
        case "alph":
            return letter(value)
        case "Alph":
            return letter(value).upper()
        case "roman":
            return roman(value)
        case "Roman":
            return roman(value).upper()
    return str(value)


@dataclass(frozen=True, slots=True)
class Theorem:
    title: str
    counter: str | None
    """`None` if it prints no number."""
    italic: bool = True
    """Whether its style sets the text in italics, as `\\theoremstyle{plain}` does."""


@dataclass
class Repeats:
    """Tells apart floats that print the same number, which the IR doesn't allow.

    An appendix can start again at 1 without saying so in its numbers.
    """

    seen: dict[tuple[str, str], int] = field(default_factory=dict)

    def name(self, kind: str, number: str) -> str:
        """The number, or `1 [2]` for the second one that prints `1`."""
        count = self.seen[kind, number] = self.seen.get((kind, number), 0) + 1
        return number if count == 1 else f"{number} [{count}]"


@dataclass
class Counters:
    rules: DocumentClass
    values: dict[str, int] = field(default_factory=dict)
    formats: dict[str, str] = field(default_factory=dict)
    within: dict[str, str] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    """Counters that are another one under a second name, from `\\newaliascnt`."""
    theorems: dict[str, Theorem] = field(default_factory=dict)
    in_appendix: bool = False

    def __post_init__(self) -> None:
        self.formats = {**self.rules.counters, **self.formats}
        self.within = {**self.rules.within, **self.within}

    def step(self, name: str) -> str:
        """Count one more, restart what counts within it, and return the number it prints."""
        self.values[name] = self.values.get(name, 0) + 1
        self._restart(name)
        return self.number(name)

    def _restart(self, parent: str, above: frozenset[str] = frozenset()) -> None:
        above |= {parent}
        for child, outer in self.within.items():
            # A counter within itself, or two within each other, would never end.
            if outer == parent and child not in above:
                self.values[child] = 0
                self._restart(child, above)

    def number(self, name: str) -> str:
        return self._print(self.formats.get(name, rf"\arabic{{{name}}}"), depth=0)

    def _print(self, text: str, depth: int) -> str:
        def replace(found: re.Match[str]) -> str:
            if found.group(1):
                inner = self.formats.get(found.group(1), rf"\arabic{{{found.group(1)}}}")
                return self._print(inner, depth + 1) if depth < 10 else ""
            return format_counter(found.group(2), self.values.get(found.group(3), 0))

        return _STYLING.sub("", _THE.sub(replace, text)).strip()

    def appendix(self) -> None:
        """`\\appendix`: the headings start again, with letters."""
        self.in_appendix = True
        self.values[self.rules.appendix] = 0
        self._restart(self.rules.appendix)
        self.formats[self.rules.appendix] = rf"\Alph{{{self.rules.appendix}}}"
        if self.rules.appendix == "section":
            # IEEE's `II-A` and revtex's `II.A` keep their own joiner.
            self.formats.setdefault("subsection", r"\thesection.\arabic{subsection}")

    def configure(self, text: str) -> None:
        """Follow the numbering commands in `text`, from the preamble or the body."""
        commands = [
            *find_commands(text, "numberwithin|counterwithin|counterwithout", 2),
            *find_commands(text, "setcounter|addtocounter", 2),
            *find_commands(text, "renewcommand", 2),
            *find_commands(text, "appendix|appendices", 0),
        ]
        for command in sorted(commands, key=lambda found: found.start):
            match command.name:
                case "numberwithin" | "counterwithin":
                    child, parent = (argument.strip() for argument in command.arguments)
                    self.within[child] = parent
                    if not command.starred:
                        self.formats[child] = rf"\the{parent}.\arabic{{{child}}}"
                case "counterwithout":
                    child = command.arguments[0].strip()
                    self.within.pop(child, None)
                    self.formats[child] = rf"\arabic{{{child}}}"
                case "setcounter" | "addtocounter":
                    self._set(*command.arguments, add=command.name == "addtocounter")
                case "renewcommand":
                    name = command.arguments[0].strip()
                    if name.startswith(r"\the") and len(name) > 4:
                        self.formats[name[4:]] = command.arguments[1]
                case _:
                    self.appendix()
        for alias in find_commands(text, "newaliascnt", 2):
            name, original = (argument.strip() for argument in alias.arguments)
            self.aliases[name] = self.aliases.get(original, original)
        self._read_renewed(text)
        self._read_theorems(text)

    def _read_renewed(self, text: str) -> None:
        """`\\renewcommand\\theequation{...}` needs no braces around its name."""
        for found in re.finditer(r"\\renewcommand\*?\s*\\the([A-Za-z]+)\s*(?=\{)", text):
            if (group := read_group(text, found.end())) is not None:
                self.formats[found.group(1)] = group[0]

    def _set(self, name: str, value: str, *, add: bool) -> None:
        name = name.strip()
        found = re.fullmatch(r"\s*(-?\d+)\s*", value)
        if found:
            number = int(found.group(1))
        elif (other := re.fullmatch(r"\s*\\value\s*\{\s*(\w+)\s*\}\s*", value)) is not None:
            number = self.values.get(other.group(1), 0)
        else:
            return
        self.values[name] = self.values.get(name, 0) + number if add else number

    def _read_theorems(self, text: str) -> None:
        italic = True
        for found in _THEOREM.finditer(text):
            if found.group(2):
                italic = found.group(2) not in ("definition", "remark")
                continue
            name = read_group(text, found.end())
            if name is None:
                continue
            shared, at = read_option(text, name[1])
            title = read_group(text, at)
            if title is None:
                continue
            parent, _ = read_option(text, title[1])
            key = name[0].strip()
            if found.group(1):
                self.theorems[key] = Theorem(title[0], None, italic)
                continue
            counter = key
            if shared is not None:
                sibling = self.theorems.get(shared.strip())
                counter = (sibling.counter if sibling else None) or shared.strip()
                counter = self.aliases.get(counter, counter)
            elif parent is not None:
                self.within[key] = parent.strip()
                self.formats[key] = rf"\the{parent.strip()}.\arabic{{{key}}}"
            self.theorems[key] = Theorem(title[0], counter, italic)
