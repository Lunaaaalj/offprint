"""LaTeX adapter: an arXiv source to the IR (#11).

archive → one text (`flatten`) → LaTeX that pandoc reads (`normalize`) → pandoc's tree → IR
(`blocks`). Pandoc keeps no numbers, so `numbering` replays LaTeX's counters. docs/latex.md says
why pandoc, and what is and isn't supported. No network here: `resolve` fetched the source.
"""

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from offprint.adapters.latex.archive import Files, decode, find_main, read_archive
from offprint.adapters.latex.blocks import (
    BlockMapper,
    is_reference_list,
    unknown_commands,
    unknown_environments,
    with_end_of_proof,
)
from offprint.adapters.latex.classes import (
    document_class,
    renamed_commands,
    text_commands,
    usual_theorems,
)
from offprint.adapters.latex.errors import LatexError
from offprint.adapters.latex.flatten import FlatSource, flatten, local_styles, strip_comments
from offprint.adapters.latex.front import (
    author_notes,
    node_text,
    read_author_blocks,
    read_authors,
    read_keywords,
    title_parts,
)
from offprint.adapters.latex.graphics import find_graphic, graphics_folders, load_graphic
from offprint.adapters.latex.locate import Locator
from offprint.adapters.latex.normalize import (
    MARK,
    NormalBody,
    expand_delimiters,
    holds_maths,
    normalize_body,
    plain_operators,
    plain_theorems,
    read_macros,
    rename_commands,
    resolve_switches,
    split_authors,
    style_definitions,
    unwrap_commands,
    unwrap_unknown,
)
from offprint.adapters.latex.numbering import Counters
from offprint.adapters.latex.pandoc import TIMEOUT, BibliographyError, Node, read_latex
from offprint.adapters.latex.plain import plain_tex
from offprint.adapters.latex.references import Citations, ReferenceNames, Resolver
from offprint.adapters.latex.snippets import SnippetRenderer, drawing_setup
from offprint.adapters.latex.tex import find_commands, split_top_level
from offprint.cleanup import plain_text, tidy_runs
from offprint.cleanup.text import excerpt
from offprint.ir import (
    Asset,
    Document,
    Equation,
    Meta,
    Paragraph,
    Problem,
    Text,
    map_block_runs,
    map_runs,
)

_MAX_PASSES = 4
# What BibTeX styles expect to exist, or define in ways pandoc can't read.
BIBLIOGRAPHY_MACROS = r"""
\newcommand{\natexlab}[1]{#1}
\newcommand{\doi}[1]{doi: \href{https://doi.org/#1}{#1}}
\newcommand{\urlprefix}{URL }
\newcommand{\bibinfo}[2]{#2}
\newcommand{\bibfield}[2]{#2}
\newcommand{\bibnamefont}[1]{#1}
\newcommand{\bibfnamefont}[1]{#1}
\newcommand{\citenamefont}[1]{#1}
\newcommand{\Eprint}[2]{#2}
\newcommand{\BibitemOpen}{}
\newcommand{\bibitemStop}{}
\newcommand{\BibitemShut}[1]{}
"""
_BIB_COMMANDS = "bibliography|addbibresource"


class MissingGraphicsError(LatexError):
    """The paper uses image files that aren't in its source."""

    def __init__(self, missing: Sequence[str]) -> None:
        super().__init__(
            f"latex.graphic_missing: {len(missing)} graphic(s) aren't in the source: "
            f"{', '.join(missing)}"
        )
        self.missing = tuple(missing)


@dataclass(frozen=True, slots=True)
class LatexResult:
    document: Document
    problems: tuple[Problem, ...]


@dataclass(frozen=True, slots=True)
class PreparedSource:
    """A paper's text, ready for pandoc, and what was read on the way."""

    flat: FlatSource
    preamble: str
    """What pandoc gets: the paper's, and what its own packages define."""
    body: NormalBody
    bibliography: tuple[str, ...]
    """The text of the `.bib` files, if the paper brings no formatted references."""


def prepare(files: Files) -> PreparedSource:
    """Do everything that comes before pandoc. Pure."""
    main = find_main(files)
    flat = flatten(files, main)
    # The marks are ours. One that a source holds already would point at nothing.
    flat = replace(
        flat, preamble=flat.preamble.replace(MARK, "mark"), body=flat.body.replace(MARK, "mark")
    )
    switches: dict[str, bool] = {}
    preamble = resolve_switches(flat.preamble, switches)
    body = rename_commands(resolve_switches(flat.body, switches), renamed_commands())
    flat = replace(flat, preamble=preamble, body=body)
    definitions = (
        *document_class(preamble).theorems,
        style_definitions(local_styles(files, preamble)),
        BIBLIOGRAPHY_MACROS,
    )
    preamble = plain_theorems("\n".join((split_authors(preamble), *definitions)))
    # The body needs the declarations, which expanding the preamble takes out.
    declared = preamble
    preamble = expand_delimiters(plain_operators(preamble), preamble)
    bbl, bibliography = _references(files, main, flat)
    macros = [*read_macros(preamble), *read_macros(flat.body)]
    return PreparedSource(
        flat,
        preamble,
        normalize_body(
            flat.body, macros, bbl, declared, chapters=document_class(flat.preamble).has_chapters
        ),
        bibliography,
    )


def _references(files: Files, main: str, flat: FlatSource) -> tuple[str | None, tuple[str, ...]]:
    """The `.bbl` if BibTeX wrote one, or else the `.bib` files the paper names."""
    if r"\begin{thebibliography}" in flat.body:
        return None, ()
    stem = main.rpartition(".")[0]
    written = [name for name in files if name.lower().endswith(".bbl")]
    chosen = f"{stem}.bbl" if f"{stem}.bbl" in files else next(iter(sorted(written)), None)
    if chosen is not None:
        text = strip_comments(decode(files[chosen]))
        # biblatex writes a database of its own there, not references.
        # Before it, BibTeX styles define macros in raw TeX. `BIBLIOGRAPHY_MACROS` has those.
        if (start := text.find(r"\begin{thebibliography}")) >= 0:
            return text[start:], ()
    names: dict[str, None] = {}
    for command in find_commands(flat.preamble + flat.body, _BIB_COMMANDS, 1):
        for name in command.arguments[0].split(","):
            name = name.strip().removesuffix(".bib") + ".bib"
            names[name] = None
    found = [decode(files[name]) for name in names if name in files]
    return None, tuple(found)


def convert_latex(path: Path, renderer: SnippetRenderer | None = None) -> LatexResult:
    """Convert a source archive. `renderer` draws what has no mapping, with TeX by default.

    Raises `LatexError`, or `MissingGraphicsError` if an image isn't there: a figure the source has
    must not vanish from the book.
    """
    files = read_archive(path)
    return convert_files(files, renderer)


def convert_files(files: Files, renderer: SnippetRenderer | None = None) -> LatexResult:
    try:
        return _convert(files, renderer)
    except RecursionError as error:
        raise LatexError("the source nests too deeply to read") from error


def _convert(files: Files, renderer: SnippetRenderer | None) -> LatexResult:
    source = prepare(files)
    problems = [
        Problem("latex.missing_file", f"the source asks for {name!r}, which isn't in it")
        for name in source.flat.missing
    ]
    tree, declared = _parse(source, problems)
    counters = Counters(document_class(source.flat.preamble))
    counters.configure(source.preamble + declared)
    items = source.body.items
    folders = graphics_folders(source.flat.preamble)

    def load(target: str, page: int) -> Asset | None:
        found = find_graphic(files, target, folders)
        return load_graphic(files, found, page) if found is not None else None

    if renderer is None:
        renderer = SnippetRenderer(files, source.flat.preamble + drawing_setup(source.flat.body))
    citations = Citations.from_items(items, plain_tex) if items else None
    mapper = BlockMapper(
        counters=counters,
        load=load,
        draw=renderer.draw,
        locator=Locator(files, source.flat.files),
        items=items,
        counter_commands=source.body.counters,
        citations=citations,
        problems=problems,
    )
    meta = tree["meta"]
    title, notes = title_parts(meta)
    for note in (*notes, *author_notes(meta)):
        mapper.add_note(note)
    abstract = meta.get("abstract", {})
    mapper.abstract(abstract.get("c", []) if abstract.get("t") == "MetaBlocks" else [])
    front = len(mapper.blocks)
    mapper.run(tree["blocks"])
    if mapper.missing:
        raise MissingGraphicsError(tuple(mapper.missing))
    return _finish(mapper, source, tidy_runs(mapper.inliner.runs(title)), meta, front)


def _parse(source: PreparedSource, problems: list[Problem]) -> tuple[Node, str]:
    """Run pandoc, again if it hands back environments or commands whose content is only text.

    Returns the tree and the theorems that had to be declared on the way.
    """
    declared = ""
    body = source.body.text
    environments: dict[str, None] = {}
    commands: dict[str, int] = {}
    reader = _Reader(source.preamble, source.bibliography)
    tree = reader.read(body)
    for _ in range(_MAX_PASSES):
        new = sorted(unknown_environments(tree["blocks"]) - set(environments))
        found = {
            name: count
            for name, count in unknown_commands(tree["blocks"]).items()
            if name not in commands
        }
        if not new and not found:
            break
        environments.update(dict.fromkeys(new))
        commands.update(found)
        theorems = [name for name in new if name in usual_theorems()]
        declared += "".join(f"\n\\newtheorem{{{n}}}{{{n.capitalize()}}}" for n in theorems)
        reader.preamble = source.preamble + declared
        formulas = {name for name in new if holds_maths(body, name)} - set(theorems)
        problems += [_unknown_formula(name) for name in sorted(formulas)]
        rest = [name for name in new if name not in theorems and name not in formulas]
        body = unwrap_commands(unwrap_unknown(body, rest), found)
        tree = reader.read(body)
    problems += reader.problems
    for name in environments:
        message = f"the environment {name!r} has no mapping, so its content is set as usual"
        if name in usual_theorems():
            message = f"nothing declares the theorem {name!r}, so its number may differ"
        if not holds_maths(body, name):
            problems.append(Problem("latex.unknown_environment", message))
    for name, count in commands.items():
        if name not in text_commands():
            problems.append(_unknown_command(name, count))
    return tree, declared


def _unknown_formula(name: str) -> Problem:
    message = f"the formula environment {name!r} has no mapping. It's drawn, and not counted"
    return Problem("latex.unknown_formula", message)


def _unknown_command(name: str, count: int) -> Problem:
    times = "once" if count == 1 else f"{count} times"
    message = f"\\{name} has no mapping (used {times}), so only its text was kept"
    return Problem("latex.unknown_command", message)


class _Reader:
    """Pandoc, and what to do when it can't read all of a paper."""

    def __init__(self, preamble: str, bibliography: Sequence[str]) -> None:
        self.preamble = preamble
        self.bibliography = tuple(bibliography)
        self.problems: list[Problem] = []
        """About the last body read."""
        self._broken: Problem | None = None
        self._deadline = 0.0

    def read(self, body: str) -> Node:
        self.problems = [self._broken] if self._broken else []
        try:
            return self._run(body)
        except BibliographyError as error:
            try:
                tree = read_latex(_document(self.preamble, body))
            except LatexError:
                return self._in_parts(body)
            self.bibliography = ()
            self._broken = Problem("latex.bibliography_failed", str(error))
            self.problems.append(self._broken)
            return tree
        except LatexError:
            return self._in_parts(body)

    def _run(self, body: str, preamble: str | None = None, timeout: float = TIMEOUT) -> Node:
        return read_latex(_document(preamble or self.preamble, body), self.bibliography, timeout)

    def _in_parts(self, body: str) -> Node:
        """Read a paper piece by piece, so that one bad construct costs only its paragraph."""
        # A part doesn't see what an earlier one defines.
        definitions = "\n".join(macro.source for macro in read_macros(body))
        preamble = f"{self.preamble}\n{definitions}"
        self._deadline = time.monotonic() + TIMEOUT
        trees = self._halves(split_top_level(body, r"\n[ \t]*\n"), preamble)
        blocks: list[Node] = []
        entries: dict[str, Node] = {}
        for tree in trees:
            for block in tree["blocks"]:
                if is_reference_list(block):
                    entries |= {entry["c"][0][0]: entry for entry in block["c"][1]}
                else:
                    blocks.append(block)
        if entries:
            # Each part lists what it cites. The style orders the whole list by author.
            ordered = sorted(
                entries.values(), key=lambda entry: node_text(entry["c"][1]).casefold()
            )
            blocks.append({"t": "Div", "c": [["refs", ["references"], []], ordered]})
        return {"meta": self._run("", preamble)["meta"] | _merged_meta(trees), "blocks": blocks}

    def _halves(self, parts: list[str], preamble: str) -> list[Node]:
        body = "\n\n".join(parts)
        if not body.strip():
            return []
        left = self._deadline - time.monotonic()
        try:
            if left <= 0:
                raise LatexError("pandoc needed too long for the rest of the paper")
            return [self._run(body, preamble, left)]
        except LatexError as error:
            if left <= 0:
                return [self._as_text(body, error)]
            if len(parts) > 1:
                middle = len(parts) // 2
                first, second = parts[:middle], parts[middle:]
                return [*self._halves(first, preamble), *self._halves(second, preamble)]
            # An environment that never ends keeps the rest of the paper in one part.
            pieces = [piece for piece in re.split(r"\n[ \t]*\n", body) if piece.strip()]
            if len(pieces) > 1:
                return self._halves(pieces, preamble)
            return [self._as_text(body, error)]

    def _as_text(self, body: str, error: LatexError) -> Node:
        """What's left when pandoc can't: the words, and a finding that says so."""
        text = plain_tex(body)
        if not text:
            return {"meta": {}, "blocks": []}
        reason = str(error).splitlines()[0]
        message = f"pandoc can't read a part, kept as plain text: {excerpt(text)!r} ({reason})"
        self.problems.append(Problem("latex.unreadable_part", message))
        return {"meta": {}, "blocks": [{"t": "Para", "c": [{"t": "Str", "c": text}]}]}


def _document(preamble: str, body: str) -> str:
    return f"{preamble}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"


def _merged_meta(trees: Sequence[Node]) -> Node:
    """The abstract is in the body, so it's in the metadata of the part that holds it."""
    return {key: value for tree in trees for key, value in tree["meta"].items() if value.get("c")}


def _finish(
    mapper: BlockMapper, source: PreparedSource, title, meta: Node, front: int
) -> LatexResult:
    """Print the references now that everything has its number, and put the document together."""
    titles = {name: theorem.title for name, theorem in mapper.counters.theorems.items()}
    names = ReferenceNames.from_preamble(source.preamble, titles)
    resolver = Resolver(mapper.targets, names)
    blocks = []
    for block in mapper.blocks:
        block = with_end_of_proof(map_block_runs(block, resolver.run))
        if isinstance(block, Equation) and block.latex:
            latex = resolver.latex(block.latex)
            block = Equation(
                id=block.id, alt=latex, number=block.number, latex=latex, asset=block.asset
            )
        blocks.append(block)
    problems = [*mapper.problems]
    problems += [_unknown_command(name, count) for name, count in mapper.unknown.items()]
    problems += [
        Problem("latex.unresolved_reference", f"nothing has the label {label!r}")
        for label in resolver.unresolved
    ]
    problems += _unresolved_citations(mapper, blocks)
    abstract = []
    for block in blocks[:front]:
        if isinstance(block, Paragraph):
            abstract += [Text(" "), *block.runs] if abstract else block.runs
    document = Document(
        meta=Meta(
            title=re.sub(r"\s+", " ", plain_text(map_runs(title, resolver.run))).strip(),
            authors=read_authors(meta) or read_author_blocks(source.flat.preamble),
            abstract=tuple(abstract),
            keywords=read_keywords(source.flat.preamble + source.flat.body),
            source_tier="latex",
        ),
        blocks=tuple(blocks),
        assets=mapper.assets,
        provenance=mapper.provenance,
    )
    return LatexResult(document, tuple(problems))


def _unresolved_citations(mapper: BlockMapper, blocks: Sequence) -> list[Problem]:
    keys = {block.key for block in blocks if getattr(block, "key", None)}
    return [
        Problem("latex.unresolved_citation", f"the reference list has no entry {key!r}")
        for key in mapper.inliner.cited
        if key not in keys and key != "*"
    ]


__all__ = [
    "LatexError",
    "LatexResult",
    "MissingGraphicsError",
    "SnippetRenderer",
    "convert_files",
    "convert_latex",
    "prepare",
]
