"""Cross-references and citations: what `\\ref`, `\\cref` and `\\cite` print. Pure.

A reference can point forward, so the mapper leaves a note in the text where one goes. Once the
whole paper is numbered, `Resolver` swaps each note for what LaTeX would print.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from offprint.adapters.latex.normalize import BibItem
from offprint.adapters.latex.tex import find_commands
from offprint.ir import Cite, Link, MathInline, Run, Runs, Text

REFERENCE_COMMANDS = frozenset(
    {
        "ref", "eqref", "cref", "Cref", "autoref", "nameref", "pageref", "subref", "vref", "Vref",
        "labelcref", "cpageref", "thref", "Autoref", "fref", "Fref", "sref", "refeq",
    }
)  # fmt: skip
_NAMED = frozenset({"cref", "Cref", "autoref", "Autoref", "vref", "Vref", "thref", "fref", "Fref"})
_NOTE = re.compile("\ue000([A-Za-z]+)\ue001([^\ue002]*)\ue002")
_IN_MATH = re.compile(r"\\(eqref|ref|cref|Cref|autoref)\s*\{([^{}]*)\}")
_NAMES = {
    "section": "Section",
    "appendix": "Appendix",
    "equation": "Equation",
    "figure": "Figure",
    "table": "Table",
    "algorithm": "Algorithm",
    "listing": "Listing",
    "item": "Item",
}
UNRESOLVED = "??"


@dataclass(frozen=True, slots=True)
class Target:
    """What a `\\label` is on. `kind` is one of `_NAMES` or a theorem's title."""

    kind: str
    number: str
    title: Runs = ()


def reference_note(command: str, labels: str) -> Text:
    """Stand in for a reference until every label has its number. Private-use characters."""
    return Text(f"\ue000{command}\ue001{labels}\ue002")


@dataclass(frozen=True, slots=True)
class ReferenceNames:
    """How cleveref names what it points to. By default in lower case, unless it's `\\Cref`."""

    names: Mapping[str, str] = field(default_factory=dict)
    """The paper's own, from `\\crefname`, by kind."""
    capitals: bool = False

    @classmethod
    def from_preamble(cls, preamble: str, titles: Mapping[str, str]) -> "ReferenceNames":
        """`titles` are the theorems' by environment: `\\crefname{thm}{...}` uses the latter."""
        names = {
            titles.get(kind.strip(), kind.strip()): name.strip()
            for kind, name, _ in (c.arguments for c in find_commands(preamble, "crefname", 3))
        }
        options = re.findall(r"\\usepackage\s*\[([^\]]*)\]\s*\{[^{}]*cleveref", preamble)
        return cls(names, any(re.search(r"capitali[sz]e", found) for found in options))

    def name(self, command: str, kind: str) -> str:
        default = _NAMES.get(kind, kind)
        name = self.names.get(kind)
        if command == "autoref":
            return default
        if command[0].isupper():
            return (name or default)[:1].upper() + (name or default)[1:]
        return name or (default if self.capitals else default.lower())


@dataclass
class Resolver:
    targets: Mapping[str, Target]
    names: ReferenceNames = field(default_factory=ReferenceNames)
    unresolved: dict[str, None] = field(default_factory=dict)

    def run(self, run: Run) -> Runs:
        """Swap the notes in one leaf run. For `map_runs`."""
        if isinstance(run, MathInline):
            return (MathInline(self.latex(run.text), self.latex(run.latex or "") or None),)
        if not isinstance(run, Text) or "\ue000" not in run.text:
            return (run,)
        runs: list[Run] = []
        at = 0
        for found in _NOTE.finditer(run.text):
            runs.append(Text(run.text[at : found.start()]))
            runs += self._printed(found.group(1), found.group(2))
            at = found.end()
        runs.append(Text(run.text[at:]))
        return tuple(run for run in runs if run != Text(""))

    def latex(self, latex: str) -> str:
        """Print references inside a formula, where MathJax knows no labels."""

        def replace(found: re.Match[str]) -> str:
            text = "".join(
                run.text if isinstance(run, Text) else "".join(r.text for r in run.runs)
                for run in self._printed(found.group(1), found.group(2))
            )
            return rf"\text{{{text}}}"

        return _IN_MATH.sub(replace, latex)

    def _printed(self, command: str, labels: str) -> list[Run]:
        names = [label.strip() for label in labels.split(",") if label.strip()]
        if command not in _NAMED:
            names = [labels]
        names = [" ".join(name.split()) for name in names]
        runs: list[Run] = []
        previous: str | None = None
        for index, name in enumerate(names):
            if index:
                runs.append(Text(" and " if index == len(names) - 1 else ", "))
            target = self.targets.get(name)
            if target is None or (not target.number and command != "nameref"):
                self.unresolved[name] = None
                runs.append(Text(UNRESOLVED))
                continue
            runs.append(Cite(name, self._text(command, target, repeated=target.kind == previous)))
            previous = target.kind
        return runs

    def _text(self, command: str, target: Target, *, repeated: bool) -> Runs:
        if command == "nameref":
            return target.title or (Text(target.number),)
        number = target.number
        if command in ("eqref", "refeq") or (target.kind == "equation" and command in _NAMED):
            number = f"({number})"
        if command not in _NAMED or repeated:
            return (Text(number),)
        name = self.names.name(command, target.kind)
        return (Text(f"{name}\N{NO-BREAK SPACE}{number}"),)


# Citations

_NATBIB = re.compile(r"^(?P<authors>.*?)\((?P<year>[^()]*)\)(?P<long>.*)$", re.DOTALL)
_CITE = re.compile(r"\\([A-Za-z]+)\*?")
_IN_TEXT = frozenset({"citet", "textcite", "Citet", "citealt", "newcite", "cites"})
_AUTHOR_ONLY = frozenset({"citeauthor", "Citeauthor"})
_YEAR_ONLY = frozenset({"citeyear", "citeyearpar"})


@dataclass(frozen=True, slots=True)
class Citations:
    """How a paper's own reference list is cited: `[3]`, `[ABC20]` or `(Smith, 2020)`."""

    labels: Mapping[str, str]
    author_year: bool

    @classmethod
    def from_items(cls, items: Sequence[BibItem], plain: Callable[[str], str]) -> "Citations":
        """Read the labels of `\\bibitem[label]{key}`. `plain` turns TeX into text."""
        labels: dict[str, str] = {}
        author_year = any(item.label and _NATBIB.match(plain(item.label)) for item in items)
        count = 0
        for item in items:
            if item.label is None:
                count += 1
            labels[item.key] = plain(item.label) if item.label is not None else str(count)
        return cls(labels, author_year)

    def cite(self, command: str, keys: Sequence[str], before: Runs, after: Runs) -> Runs | None:
        """What a citation prints, or `None` if no key is in the list."""
        if not any(key in self.labels for key in keys):
            return None
        runs: list[Run] = []
        in_text = self.author_year and command in _IN_TEXT
        for index, key in enumerate(keys):
            if index:
                runs.append(Text("; " if self.author_year else ", "))
            shown = self._one(command, self.labels.get(key), in_text=in_text)
            runs.append(Cite(key, (Text(shown),)))
        if before:
            runs = [*before, Text(" "), *runs]
        if after:
            runs += [Text(", "), *after]
        if in_text or (self.author_year and command in _AUTHOR_ONLY | {"citealp", "citeyear"}):
            return tuple(runs)
        left, right = ("(", ")") if self.author_year else ("[", "]")
        return (Text(left), *runs, Text(right))

    def _one(self, command: str, label: str | None, *, in_text: bool) -> str:
        if label is None:
            return UNRESOLVED
        found = _NATBIB.match(label) if self.author_year else None
        if found is None:
            return label
        authors, year = found.group("authors").strip(), found.group("year").strip()
        if command in _AUTHOR_ONLY:
            return authors
        if command in _YEAR_ONLY:
            return year
        return f"{authors} ({year})" if in_text else f"{authors}, {year}"

    def marker(self, key: str) -> str | None:
        """The label its own entry starts with. An author-year list prints none."""
        return None if self.author_year else self.labels.get(key)


def cite_command(raw: str) -> str:
    """The name of the command a citation was written with."""
    found = _CITE.match(raw.strip())
    return found.group(1) if found else "cite"


def link_doi(runs: Runs) -> str | None:
    """The DOI an entry links to, if any."""
    for run in runs:
        if isinstance(run, Link) and (found := re.search(r"doi\.org/(10\.\S+)", run.href)):
            return found.group(1).rstrip(".,")
        if not isinstance(run, Text | MathInline) and (inner := link_doi(run.runs)):
            return inner
    return None
