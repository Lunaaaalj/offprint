"""Pandoc's block nodes to IR blocks.

`BlockMapper` walks the tree in the paper's order, counting as LaTeX does. Images and drawings
arrive through callbacks, so the walk does no I/O.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from offprint.adapters.latex.classes import layout_commands, text_commands
from offprint.adapters.latex.displays import DRAWN, Formula, read_display
from offprint.adapters.latex.front import node_text
from offprint.adapters.latex.inline import (
    DisplayMath,
    Fragment,
    InlineImage,
    Inliner,
    Piece,
    arguments,
    command_name,
    mark_note,
    raw_reference,
    raw_text,
    trailing,
)
from offprint.adapters.latex.locate import Locator
from offprint.adapters.latex.normalize import (
    ALGORITHM,
    APPENDIX,
    BIBITEM,
    COUNTER,
    DRAWING,
    HEADER_ROW,
    ITEM,
    LABEL,
    MARK,
    REFERENCES,
    REFERENCES_END,
    RESTATABLE,
    RESTATED,
    SUBEQUATIONS,
    SUBEQUATIONS_END,
    TABLE,
    UNNUMBERED,
    BibItem,
    plain_tag,
)
from offprint.adapters.latex.numbering import Counters, Repeats, letter, roman
from offprint.adapters.latex.pandoc import Node
from offprint.adapters.latex.plain import plain_tex
from offprint.adapters.latex.references import (
    REFERENCE_COMMANDS,
    Citations,
    Target,
    link_doi,
    reference_note,
)
from offprint.adapters.latex.tex import find_environments
from offprint.adapters.table_grid import RawCell, square_grid
from offprint.cleanup import plain_text, tidy_runs
from offprint.ir import (
    Asset,
    Block,
    Bold,
    Equation,
    Figure,
    Heading,
    ListItem,
    Paragraph,
    ParagraphRole,
    Problem,
    Provenance,
    Reference,
    Run,
    Runs,
    Sup,
    Table,
    Text,
)

ADAPTER = "latex"
DRAWN_ENVIRONMENTS = frozenset(
    {
        DRAWING, "tikzpicture", "pspicture", "picture", "forest", "circuitikz", "tikzcd", "axis",
        "prooftree", "dependency", "algorithmic", "tabular", "longtable", "overpic",
    }
)  # fmt: skip
"""Environments that are drawn as an image when pandoc hands them back."""
_MAPPED_COMMANDS = frozenset({MARK, "label", "hyperref", "begin", "end"})
_SPACES = frozenset({"quad", "qquad", "enspace", "enskip", "thinspace"})
_HEADINGS = ("section", "subsection", "subsubsection")
_REFERENCE_TITLE = re.compile(r"(?:references|bibliography|literature cited)\W*", re.IGNORECASE)
_BEGIN = re.compile(r"\\begin\s*\{([^{}]*)\}")
_END_OF_PROOF = "\N{WHITE MEDIUM SQUARE}"
_LABEL_STYLES = {
    "Decimal": str,
    "LowerAlpha": letter,
    "UpperAlpha": lambda value: letter(value).upper(),
}

type LoadGraphic = Callable[[str, int], Asset | None]
type Draw = Callable[[str], Asset | str]
"""Draws a fragment of LaTeX. Returns why not if it can't."""


def environment_name(raw: str) -> str | None:
    found = _BEGIN.match(raw.strip())
    return found.group(1) if found else None


def unknown_environments(node: object) -> set[str]:
    """The environments pandoc handed back that aren't for drawing: their content is text."""
    if isinstance(node, list):
        return set().union(*map(unknown_environments, node)) if node else set()
    if not isinstance(node, dict):
        return set()
    if node.get("t") in ("RawBlock", "RawInline"):
        name = environment_name(node["c"][1])
        return {name} - DRAWN_ENVIRONMENTS if name else set()
    return unknown_environments(list(node.values()))


def unknown_commands(node: object) -> Counter[str]:
    """The commands pandoc handed back that have arguments and no mapping, with their count."""
    found: Counter[str] = Counter()
    if isinstance(node, list):
        for item in node:
            found += unknown_commands(item)
    elif isinstance(node, dict):
        if node.get("t") == "Cite":
            return found  # Its raw `\cite` has a mapping of its own.
        if node.get("t") not in ("RawBlock", "RawInline"):
            return unknown_commands(list(node.values()))
        raw = node["c"][1]
        name = command_name(raw)
        known = name in _MAPPED_COMMANDS or name in REFERENCE_COMMANDS or name in layout_commands()
        if name and not known and environment_name(raw) is None and arguments(raw):
            found[name] += 1
    return found


@dataclass
class _Parts:
    """What a float holds, in order."""

    images: list[tuple[InlineImage | Fragment, Runs, str | None]] = field(default_factory=list)
    """Each with its own caption and label, for subfigures. Tables have them too."""
    tables: list[tuple[Node, Runs, str | None]] = field(default_factory=list)
    text: list[Runs] = field(default_factory=list)


@dataclass
class BlockMapper:
    """Maps one paper. Keeps the numbering, provenance and problems as it goes."""

    counters: Counters
    load: LoadGraphic
    draw: Draw
    locator: Locator
    items: Sequence[BibItem] = ()
    citations: Citations | None = None
    counter_commands: Sequence[str] = ()
    blocks: list[Block] = field(default_factory=list)
    assets: dict[str, Asset] = field(default_factory=dict)
    provenance: dict[str, Provenance] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
    missing: dict[str, None] = field(default_factory=dict)
    targets: dict[str, Target] = field(default_factory=dict)
    unknown: dict[str, int] = field(default_factory=dict)
    """Commands with no mapping, and how often each appears."""

    def __post_init__(self) -> None:
        self.inliner = Inliner(self._raw, self._note, self.citations)
        self._counts: dict[str, int] = {}
        self._current = Target("section", "")
        self._notes: list[tuple[int, list[Node]]] = []
        self._entry: int | None = None
        self._in_references = False
        self._subequation: tuple[str, int] | None = None
        self._formatted: list[Node] = []
        self._role: ParagraphRole = "body"
        self._repeats = Repeats()
        self._lead: Runs = ()
        """The title of a `\\paragraph`, until its text comes."""

    # Entry points

    def abstract(self, blocks: Iterable[Node]) -> None:
        self._within("abstract", blocks)

    def run(self, blocks: list[Node]) -> None:
        # citeproc puts the formatted references last. They go where the paper has them.
        self._formatted = [node for node in blocks if is_reference_list(node)]
        self.inliner.entries = {key: node_text(inlines) for key, inlines in self._entries()}
        self._walk([node for node in blocks if not is_reference_list(node)])
        self._flush_lead()
        if self._formatted:
            self._start_references()
        self._write_notes()

    def add_note(self, inlines: list[Node]) -> None:
        """A note with no mark in the text, such as `\\thanks` on the title."""
        self._notes.append((0, inlines))

    # Output

    def _next_id(self, prefix: str) -> str:
        self._counts[prefix] = self._counts.get(prefix, 0) + 1
        return f"{prefix}-{self._counts[prefix]}"

    def _add(self, block: Block, text: str, labels: Sequence[str] = ()) -> None:
        if not isinstance(block, Paragraph):
            self._flush_lead()
        self.blocks.append(block)
        place = self.locator.find(text, labels)
        self.provenance[block.id] = Provenance(adapter=ADAPTER, note=place)

    def _problem(self, code: str, message: str, block_id: str | None = None) -> None:
        self.problems.append(Problem(code, message, block_id))

    def _paragraph(self, runs: Runs, role: ParagraphRole | None = None) -> None:
        runs = tidy_runs(runs)
        if runs:
            lead, self._lead = self._lead, ()
            runs = tidy_runs((*lead, *runs))
            block = Paragraph(id=self._next_id("p"), runs=runs, role=role or self._role)
            self._add(block, plain_text(runs))

    def _flush_lead(self) -> None:
        """Give a run-in title its own paragraph if no text follows it."""
        if self._lead:
            lead, self._lead = self._lead, ()
            self._paragraph(lead)

    def _within(self, role: ParagraphRole, blocks: Iterable[Node]) -> None:
        before, self._role = self._role, role
        self._walk(blocks)
        self._role = before

    def _set_target(self, target: Target, *labels: str | None) -> None:
        """Point what follows at `target`, as `\\refstepcounter` does for the next `\\label`."""
        self._current = target
        for label in labels:
            if label:
                self.targets[label] = target

    # Blocks

    def _walk(self, blocks: Iterable[Node], depth: int = 0) -> None:
        for node in blocks:
            self._block(node, depth)

    def _block(self, node: Node, depth: int) -> None:
        content = node.get("c")
        match node["t"]:
            case "Para" | "Plain":
                self._flow(content)
            case "Header":
                self._heading(*content)
            case "Div":
                self._division(content[0], content[1], depth)
            case "BlockQuote":
                self._walk(content, depth)
            case "BulletList":
                self._list(content, lambda _: None, depth)
            case "OrderedList":
                self._ordered_list(content[0], content[1], depth)
            case "DefinitionList":
                self._definitions(content, depth)
            case "Figure":
                self._figure(*content)
            case "Table":
                self._table(node, label=None)
            case "CodeBlock":
                self._listing(*content)
            case "LineBlock":
                for line in content:
                    self._flow(line)
            case "RawBlock":
                self._flow([{"t": "RawInline", "c": content}])

    def _flow(self, inlines: Iterable[Node]) -> None:
        """A paragraph, split around the displays and images in it."""
        pending: list[Run] = []
        for piece in self._in_order(inlines):
            if not isinstance(piece, DisplayMath | InlineImage | Fragment):
                pending.append(piece)
                continue
            self._finish(pending)
            self._piece(piece)
        self._finish(pending)

    def _in_order(self, inlines: Iterable[Node]) -> Iterator[Piece]:
        """Map one node at a time, so that a display is numbered before the label after it."""
        for node in inlines:
            yield from self.inliner.pieces([node])

    def _finish(self, pending: list[Run]) -> None:
        runs = tuple(pending)
        pending.clear()
        if self._entry is not None:
            self._bibitem(runs)
        else:
            self._paragraph(runs)

    def _piece(self, piece: DisplayMath | InlineImage | Fragment) -> None:
        if isinstance(piece, DisplayMath):
            self._display(piece.latex)
        else:
            self._float_images([(piece, (), None)], None, ())

    def _heading(self, level: int, attributes: list, inlines: list[Node]) -> None:
        runs = tidy_runs(self.inliner.runs(inlines))
        label, classes = attributes[0], attributes[1]
        names = ("chapter", *_HEADINGS) if self.counters.rules.has_chapters else _HEADINGS
        if level > len(names):
            # `\paragraph` runs into the text after it.
            self._flush_lead()
            self._lead = (Bold(runs), Text(" "))
            return
        level = max(level, 1)
        number = None
        if "unnumbered" not in classes:
            number = self.counters.step(names[level - 1])
            kind = "appendix" if self.counters.in_appendix else "section"
            self._set_target(Target(kind, number, runs), label)
        self._add_heading(runs, level, number)

    def _add_heading(self, runs: Runs, level: int, number: str | None = None) -> None:
        if not runs:
            return
        # The IR's levels go down one at a time, and a paper may skip one.
        above = [block.level for block in self.blocks if isinstance(block, Heading)]
        level = min(level, (above[-1] if above else 0) + 1)
        block = Heading(id=self._next_id("h"), level=level, runs=runs, number=number)
        self._add(block, plain_text(runs))

    def _division(self, attributes: list, blocks: list[Node], depth: int) -> None:
        label, classes = attributes[0], attributes[1]
        theorem = next((name for name in classes if name in self.counters.theorems), None)
        if theorem is not None:
            self._statement(theorem, blocks)
        elif len(blocks) == 1 and blocks[0]["t"] == "Table":
            self._table(blocks[0], label)
        else:
            self._walk(blocks, depth)

    def _listing(self, attributes: list, text: str) -> None:
        options = {key: value.strip("{}") for key, value in attributes[2]}
        if caption := options.get("caption"):
            number = self.counters.step("lstlisting")
            self._set_target(Target("listing", number), attributes[0])
            self._paragraph((Bold((Text(f"Listing {number}."),)), Text(f" {plain_tex(caption)}")))
        elif attributes[0]:
            self.targets[attributes[0]] = self._current
        self._code(text)

    def _code(self, text: str) -> None:
        """One paragraph a line. The IR has no code block, and the line breaks matter."""
        for line in text.split("\n"):
            indent = len(line) - len(line.lstrip(" "))
            if line.strip():
                block = Paragraph(
                    id=self._next_id("p"),
                    runs=(Text("\N{NO-BREAK SPACE}" * indent + line.strip()),),
                    role="small",
                )
                self._add(block, line)

    # Theorems

    def _statement(self, name: str, blocks: list[Node]) -> None:
        theorem = self.counters.theorems[name]
        if theorem.counter is not None:
            number = self.counters.step(theorem.counter)
            self._set_target(Target(theorem.title, number))
            blocks = _renumber(blocks, number)
        else:
            blocks = _renumber(blocks, None)
        if theorem.italic:
            blocks = [_upright(block) for block in blocks]
        self._within("statement", blocks)

    # Lists

    def _ordered_list(self, style: list, items: list[list[Node]], depth: int) -> None:
        start, kind, delimiter = style[0], style[1]["t"], style[2]["t"]
        plain = kind in ("DefaultStyle", "Decimal") and delimiter in ("DefaultDelim", "Period")

        def label(index: int) -> str | None:
            number = self._item_number(kind, start + index)
            if plain:
                self._current = Target("item", number)
                return None
            around = {"TwoParens": "({})", "OneParen": "{})"}.get(delimiter, "{}.")
            shown = around.format(number)
            self._current = Target("item", shown.rstrip("."))
            return shown

        # The book numbers a list itself, and starts again after a break. Then the number is text.
        if plain and any(map(_breaks, items)):
            self._list(items, lambda index: f"{label(index) or start + index}.", depth)
            return
        self._list(items, label, depth, ordered=plain)

    @staticmethod
    def _item_number(kind: str, value: int) -> str:
        if kind in ("LowerRoman", "UpperRoman"):
            return roman(value) if kind == "LowerRoman" else roman(value).upper()
        return _LABEL_STYLES.get(kind, str)(value)

    def _list(
        self,
        items: list[list[Node]],
        label: Callable[[int], str | None],
        depth: int,
        *,
        ordered: bool = False,
    ) -> None:
        for index, item in enumerate(items):
            # A label of its own is in the item's text, behind a mark.
            own = _has_label(item)
            shown = None if own else label(index)
            lead: Runs = (Text(f"{shown} "),) if shown else ()
            self._list_item(item, lead, ordered=ordered and not own, depth=depth)

    def _list_item(self, blocks: list[Node], lead: Runs, *, ordered: bool, depth: int) -> None:
        """One entry. Its paragraphs join. After a break it goes on as a paragraph."""
        pending: list[Run] = list(lead)
        started = False

        def flush() -> None:
            nonlocal started
            runs = tidy_runs(tuple(pending))
            pending.clear()
            if runs and started:
                # What follows a formula isn't another item.
                self._paragraph(runs)
            elif runs:
                started = True
                block = ListItem(id=self._next_id("li"), runs=runs, ordered=ordered, depth=depth)
                self._add(block, plain_text(runs))

        for block in blocks:
            if block["t"] not in ("Para", "Plain"):
                flush()
                self._block(block, depth + 1)
                continue
            pending.append(Text(" "))
            for piece in self._in_order(block["c"]):
                if isinstance(piece, DisplayMath | InlineImage | Fragment):
                    flush()
                    self._piece(piece)
                else:
                    pending.append(piece)
        flush()

    def _definitions(self, entries: list, depth: int) -> None:
        for term, definitions in entries:
            lead = (Bold(self.inliner.runs(term)), Text(" "))
            self._list_item(
                [block for blocks in definitions for block in blocks],
                lead,
                ordered=False,
                depth=depth,
            )

    # Equations

    def _display(self, latex: str) -> None:
        for part in read_display(latex):
            if isinstance(part, Formula):
                self._equation(part)
            else:
                self._paragraph((Text(plain_tex(part.latex)),))

    def _equation(self, formula: Formula) -> None:
        number = None
        if formula.tag is not None:
            number = plain_tag(formula.tag)
        elif formula.numbered:
            number = self._equation_number()
        if number is not None:
            self._set_target(Target("equation", number), *formula.labels)
        else:
            for label in formula.labels:
                self.targets[label] = self._current
        if not formula.latex:
            return
        block_id = self._next_id("equation")
        asset = None
        if DRAWN.search(formula.latex):
            asset = self._drawing(rf"$\displaystyle {formula.latex}$", block_id)
        block = Equation(
            id=block_id, alt=formula.latex, number=number, latex=formula.latex, asset=asset
        )
        self._add(block, formula.latex, formula.labels)

    def _equation_number(self) -> str:
        if self._subequation is None:
            return self.counters.step("equation")
        parent, count = self._subequation
        self._subequation = (parent, count + 1)
        return f"{parent}{letter(count + 1)}"

    # Floats

    def _parts(self, nodes: Iterable[Node], caption: Runs = (), label: str | None = None) -> _Parts:
        parts = _Parts()
        for node in nodes:
            match node["t"]:
                case "Figure":
                    attributes, own, inner = node["c"]
                    known = set(self.targets)
                    text, _ = self._caption(own)
                    # The label can also be in the caption, where pandoc leaves it.
                    inside = next((name for name in self.targets if name not in known), None)
                    found = self._parts(inner, text, attributes[0] or inside)
                case "Div":
                    found = self._parts(node["c"][1], caption, label)
                case "Table":
                    found = _Parts(tables=[(node, caption, label)])
                case "Para" | "Plain":
                    found = self._inline_parts(node["c"], caption, label)
                case "RawBlock":
                    found = self._inline_parts([{**node, "t": "RawInline"}], caption, label)
                case _:
                    self._block(node, 0)
                    continue
            parts.images += found.images
            parts.tables += found.tables
            parts.text += found.text
        return parts

    def _inline_parts(self, inlines: Iterable[Node], caption: Runs, label: str | None) -> _Parts:
        parts = _Parts()
        text: list[Run] = []
        for node in inlines:
            for piece in self.inliner.pieces([node]):
                if isinstance(piece, InlineImage | Fragment):
                    parts.images.append((piece, caption, label))
                elif isinstance(piece, DisplayMath) and DRAWN.search(piece.latex):
                    drawing = Fragment(rf"$\displaystyle {piece.latex}$")
                    parts.images.append((drawing, caption, label))
                elif isinstance(piece, DisplayMath):
                    self._display(piece.latex)
                else:
                    text.append(piece)
        runs = tidy_runs(tuple(text))
        if re.search(r"[^\W\d_]{2}", plain_text(runs)):
            parts.text.append(runs)
        return parts

    def _caption(self, caption: list) -> tuple[Runs, bool]:
        """A caption's text, and whether it prints a number."""
        inlines = [node for block in caption[1] for node in block.get("c", [])]
        numbered = not any(
            node["t"] == "RawInline" and mark_note(node["c"][1]) == UNNUMBERED for node in inlines
        )
        return tidy_runs(self.inliner.runs(inlines)), numbered and bool(inlines)

    def _figure(self, attributes: list, caption: list, blocks: list[Node]) -> None:
        kind = next((kind for kind in (ALGORITHM, TABLE) if _is_marked(blocks, kind)), "figure")
        numbered = _is_numbered(caption)
        if numbered:
            number = self.counters.step(kind)
            self._set_target(Target(kind, number), attributes[0])
        runs, _ = self._caption(caption)
        parts = self._parts(blocks)
        shown = None
        if numbered:
            shown = number if kind == "figure" else f"{kind.capitalize()} {number}"
        if kind == TABLE and parts.tables:
            self._tables(parts, number if numbered else None, runs)
            return
        if parts.images:
            self._float_images(parts.images, shown, runs)
        elif not parts.tables:
            message = f"{kind} {shown or 'with no number'} has no image, so only its text was kept"
            self._problem("latex.figure_without_image", message)
            self._paragraph(runs)
        for table, own, _ in parts.tables:
            self._table(table, label=None, caption=own if parts.images else (*runs, *own))
        for text in parts.text:
            self._paragraph(text, "small")

    def _tables(self, parts: _Parts, number: str | None, caption: Runs) -> None:
        """A table float. The first table in it has its number and caption, as with images."""
        for index, (table, own, label) in enumerate(parts.tables, start=1):
            if label and number is not None:
                self.targets[label] = Target("table", f"{number}{letter(index)}")
            several = own and len(parts.tables) > 1
            lettered: Runs = (Text(f" ({letter(index)}) "), *own) if several else own
            runs = (
                tidy_runs((*caption, Text(" "), *lettered)) if index == 1 else tidy_runs(lettered)
            )
            part = number if number is None or index == 1 else f"{number}.{index}"
            self._table(table, None, runs, number=part)
        for text in parts.text:
            self._paragraph(text, "small")
        if parts.images:
            self._float_images(parts.images, None, ())

    def _float_images(
        self,
        images: Sequence[tuple[InlineImage | Fragment, Runs, str | None]],
        number: str | None,
        caption: Runs,
    ) -> None:
        """One `Figure` per image, because the IR's have one each.

        The first has the caption of the whole, and each its own. Parts are numbered `2`, `2.2`,
        as in the JATS adapter, but `\\ref` to one prints `2b`, as LaTeX does.
        """
        for index, (piece, own, label) in enumerate(images, start=1):
            if label and number is not None:
                self.targets[label] = Target("figure", f"{number}{letter(index)}")
            base = number or self._unnumbered("figure")
            shown = self._repeats.name("figure", base if index == 1 else f"{base}.{index}")
            lettered: Runs = (
                (Text(f" ({letter(index)}) "), *own) if own and len(images) > 1 else own
            )
            runs = tidy_runs(
                (*caption, Text(" "), *lettered) if index == 1 or not own else lettered
            )
            block_id = f"figure-{shown}"
            if isinstance(piece, Fragment):
                asset = self._drawing(piece.latex, block_id)
            else:
                asset = self._image(piece)
            if asset is None:
                # A missing image stops the conversion. A failed drawing is reported above.
                self._paragraph(runs)
                continue
            block = Figure(id=block_id, number=shown, asset=asset, caption=runs)
            self._add(block, plain_text(runs), (label,) if label else ())

    def _unnumbered(self, kind: str) -> str:
        self._counts[f"U{kind}"] = self._counts.get(f"U{kind}", 0) + 1
        return f"U{self._counts[f'U{kind}']}"

    def _image(self, image: InlineImage) -> str | None:
        page = dict(image.options).get("page", "1")
        asset = self.load(image.target, int(page) if page.isdecimal() else 1)
        if asset is None:
            self.missing[image.target] = None
            return None
        self.assets[asset.id] = asset
        return asset.id

    def _drawing(self, latex: str, block_id: str) -> str | None:
        inner = next(find_environments(latex.strip(), DRAWING), None)
        code = inner.body if inner else latex
        drawn = self.draw(code)
        named = _BEGIN.search(code) or re.search(r"\\(xymatrix)", code)
        what = named.group(1) if named else command_name(code) or "a fragment"
        if isinstance(drawn, str):
            self._problem("latex.fragment_failed", f"can't draw {what}: {drawn}")
            return None
        self._problem("latex.fragment_drawn", f"{what} is shown as an image", block_id)
        self.assets[drawn.id] = drawn
        return drawn.id

    # Tables

    def _table(
        self, node: Node, label: str | None, caption: Runs = (), number: str | None = None
    ) -> None:
        attributes, own_caption, _, head, bodies, foot = node["c"]
        if number is not None:
            number = self._repeats.name("table", number)  # Its float has counted it.
        elif _is_numbered(own_caption):
            number = self.counters.step("table")
            self._set_target(Target("table", number), label, attributes[0])
            number = self._repeats.name("table", number)
        else:
            number = self._unnumbered("table")
        runs, _ = self._caption(own_caption)
        everything = [*head[1], *(row for body in bodies for row in (*body[2], *body[3]))]
        marked = [index for index, row in enumerate(everything, start=1) if _is_header_row(row)]
        split = max(marked[-1] if marked else 0, len(head[1]))
        header = [self._row(row) for row in everything[:split]]
        rows = [self._row(row) for row in everything[split:]]
        rows += [self._row(row) for row in foot[1]]
        rows = [row for row in rows if any(cell.runs for cell in row)]
        names, grid = square_grid(header, rows)
        if not names:
            return
        block = Table(
            id=f"table-{number}",
            number=number,
            caption=runs or caption,
            header=names,
            rows=tuple(tuple(row) for row in grid),
        )
        self._add(block, plain_text(runs), (label,) if label else ())

    def _row(self, row: list) -> list[RawCell]:
        return [RawCell(self._cell(cell[4]), cell[2], cell[3]) for cell in row[1]]

    def _cell(self, blocks: Iterable[Node]) -> Runs:
        runs: list[Run] = []
        for block in blocks:
            if block["t"] in ("Para", "Plain"):
                runs += (Text(" "), *self.inliner.runs(block["c"]))
            elif block["t"] == "Table":
                for body in block["c"][4]:
                    for row in (*block["c"][3][1], *body[3]):
                        runs += [
                            run for cell in row[1] for run in (Text(" "), *self._cell(cell[4]))
                        ]
            elif block["t"] in ("BulletList", "OrderedList"):
                items = block["c"] if block["t"] == "BulletList" else block["c"][1]
                for index, item in enumerate(items):
                    runs += (Text("; " if index else " "), *self._cell(item))
            elif block["t"] == "BlockQuote":
                runs += (Text(" "), *self._cell(block["c"]))
            elif block["t"] in ("Div", "CodeBlock"):
                inner = block["c"][1]
                text = (Text(inner),) if isinstance(inner, str) else self._cell(inner)
                runs += (Text(" "), *text)
            elif block["t"] == "RawBlock":
                runs += self.inliner.runs([{**block, "t": "RawInline"}])
        return tidy_runs(tuple(runs))

    # Notes and references

    def _note(self, blocks: list[Node]) -> Run:
        number = self._counts["note"] = self._counts.get("note", 0) + 1
        self._notes.append((number, blocks))
        return Sup((Text(str(number)),))

    def _write_notes(self) -> None:
        """The IR has no footnotes yet (#44), so they follow the paper, as in the JATS adapter."""
        if not self._notes:
            return
        self._add_heading((Text("Notes"),), 1)
        while self._notes:
            number, blocks = self._notes.pop(0)
            lead = f"{number} " if number else ""
            for block in blocks:
                if block["t"] in ("Para", "Plain"):
                    self._paragraph((Text(lead), *self.inliner.runs(block["c"])), "small")
                    lead = ""
                else:
                    self._within("small", [block])

    def _start_references(self) -> None:
        last = self.blocks[-1] if self.blocks else None
        titled = isinstance(last, Heading) and _REFERENCE_TITLE.fullmatch(plain_text(last.runs))
        if not titled:
            self._add_heading((Text("References"),), 1)
        for key, inlines in self._entries():
            self._reference(tidy_runs(self.inliner.runs(inlines)), key)
        self._formatted = []

    def _entries(self) -> Iterator[tuple[str, list[Node]]]:
        """What citeproc wrote for each reference, by key."""
        for group in self._formatted:
            for entry in group["c"][1]:
                inlines = [node for block in entry["c"][1] for node in block.get("c", [])]
                yield entry["c"][0][0].removeprefix("ref-"), inlines

    def _bibitem(self, runs: Runs) -> None:
        assert self._entry is not None
        item, self._entry = self.items[self._entry], None
        marker = self.citations.marker(item.key) if self.citations else None
        lead: Runs = (Text(f"[{marker}] "),) if marker else ()
        self._reference(tidy_runs((*lead, *runs)), item.key)

    def _reference(self, runs: Runs, key: str) -> None:
        if runs:
            block = Reference(id=self._next_id("ref"), runs=runs, key=key, doi=link_doi(runs))
            self._add(block, plain_text(runs))

    # Raw LaTeX

    def _raw(self, raw: str) -> Sequence[Piece]:
        """What a command pandoc doesn't know becomes."""
        if (note := mark_note(raw)) is not None:
            return self._mark(note)
        if (reference := raw_reference(raw)) is not None:
            return (reference,)
        if environment_name(raw) is not None:
            return (Fragment(raw),)
        name = command_name(raw)
        if name == "label":
            for label in arguments(raw):
                self.targets[" ".join(label.split())] = self._current
            return ()
        if name is None:
            return ()
        if name in _SPACES:
            return (Text(" "),)
        if name in layout_commands():
            # Pandoc can take what follows a switch for its argument. That text must survive.
            rest = plain_tex(trailing(raw))
            return (Text(rest),) if rest else ()
        if name == "hyperref":
            return (Text(raw_text(raw)),)
        if name not in text_commands():
            self.unknown[name] = self.unknown.get(name, 0) + 1
        text = raw_text(raw)
        return (Text(text),) if text else ()

    def _mark(self, note: str) -> Sequence[Piece]:
        if note.startswith(COUNTER):
            self.counters.configure(self.counter_commands[int(note.removeprefix(COUNTER))])
        elif note == APPENDIX:
            self.counters.appendix()
        elif note == SUBEQUATIONS:
            number = self.counters.step("equation")
            self._subequation = (number, 0)
            self._current = Target("equation", number)
        elif note == SUBEQUATIONS_END:
            self._subequation = None
        elif note == REFERENCES:
            if self._formatted or self.items:
                self._start_references()
        elif note == REFERENCES_END:
            self._entry = None
        elif note.startswith(BIBITEM):
            self._entry = int(note.removeprefix(BIBITEM))
        elif note.startswith(ITEM):
            self._current = Target("item", note.removeprefix(ITEM).rstrip("."))
        elif note.startswith(LABEL):
            self.targets[note.removeprefix(LABEL)] = self._current
        elif note.startswith(RESTATABLE):
            self.targets[note] = self._current
        elif note.startswith(RESTATED):
            name = RESTATABLE + note.removeprefix(RESTATED)
            return (Text("("), reference_note("Cref", name), Text(", restated.)"))
        return ()


def is_reference_list(node: Node) -> bool:
    return node["t"] == "Div" and node["c"][0][0] == "refs"


def _is_header_row(row: list) -> bool:
    return any(
        node["t"] == "RawInline" and mark_note(node["c"][1]) == HEADER_ROW
        for cell in row[1]
        for block in cell[4]
        if block["t"] in ("Para", "Plain")
        for node in block["c"]
    )


def _is_numbered(caption: list) -> bool:
    """Whether a float has a caption that prints a number: that's what makes LaTeX count it."""
    inlines = [node for block in caption[1] for node in block.get("c", [])]
    starred = any(
        node["t"] == "RawInline" and mark_note(node["c"][1]) == UNNUMBERED for node in inlines
    )
    return bool(inlines) and not starred


def _has_label(item: list[Node]) -> bool:
    """Whether an item starts with a label of its own, which `spell_out_items` has marked."""
    nodes = item[:1]
    while nodes:
        node = nodes[0]
        if node["t"] in ("RawInline", "RawBlock"):
            note = mark_note(node["c"][1])
            return note is not None and note.startswith(ITEM)
        if node["t"] not in ("Para", "Plain", "Emph", "Strong"):
            return False
        nodes = node["c"][:1]
    return False


def _breaks(item: list[Node]) -> bool:
    """Whether something in an item, such as a displayed formula, ends the list around it."""
    for node in item:
        content = node.get("c")
        if node["t"] in ("Para", "Plain", "Emph", "Strong"):
            if _breaks(content):
                return True
        elif node["t"] == "Math":
            if content[0]["t"] == "DisplayMath":
                return True
        elif node["t"] in ("Div", "Figure", "Table", "CodeBlock", "BlockQuote", "Image"):
            return True
    return False


def _is_marked(blocks: Iterable[Node], note: str) -> bool:
    """Whether a normalisation step said what kind of float this is."""
    for node in blocks:
        content = node.get("c")
        if node["t"] in ("RawInline", "RawBlock") and mark_note(content[1]) == note:
            return True
        if node["t"] in ("Para", "Plain") and _is_marked(content, note):
            return True
    return False


def _renumber(blocks: list[Node], number: str | None) -> list[Node]:
    """Pandoc numbers theorems too, but knows no sections, and numbers starred ones.

    Put LaTeX's number in the head, or none.
    """
    if not blocks or blocks[0]["t"] not in ("Para", "Plain") or not blocks[0]["c"]:
        return blocks
    head, *rest = blocks[0]["c"]
    # A remark's head is in italics, and the rest are bold.
    if head["t"] not in ("Strong", "Emph") or not head["c"] or head["c"][-1]["t"] != "Str":
        return blocks
    if not head["c"][-1]["c"].rstrip(".").isdecimal():
        return blocks
    title = head["c"][:-1]
    if number is not None:
        shown = {**head, "c": [*title, {"t": "Str", "c": number}]}
    else:
        shown = {**head, "c": title[:-1] if title and title[-1]["t"] == "Space" else title}
    return [{**blocks[0], "c": [shown, *rest]}, *blocks[1:]]


def _upright(node: Node) -> Node:
    """Undo the italics of a whole theorem, which tire the eye on a small screen.

    The style of the block says it's a theorem. Pandoc wraps each paragraph in one `Emph`, after
    the head, so that one opens up and any emphasis inside it stays.
    """
    content = node.get("c")
    if node["t"] in ("Para", "Plain") and content and content[-1]["t"] == "Emph":
        return {**node, "c": [*content[:-1], *content[-1]["c"]]}
    if node["t"] == "BulletList":
        return {**node, "c": [[_upright(block) for block in item] for item in content]}
    if node["t"] == "OrderedList":
        items = [[_upright(block) for block in item] for item in content[1]]
        return {**node, "c": [content[0], items]}
    return node


def with_end_of_proof(block: Block) -> Block:
    """Pandoc ends a proof with a square few fonts have. Use a common one.

    Its `\\qed` also puts a bell and a zero before it, where it means a no-break space.
    """
    if isinstance(block, Paragraph) and _END_OF_PROOF in plain_text(block.runs):
        runs = _swap_text(block.runs, "\a0" + _END_OF_PROOF, "\N{NO-BREAK SPACE}" + _END_OF_PROOF)
        return replace(block, runs=_swap_text(runs, _END_OF_PROOF, "\N{WHITE SQUARE}"))
    return block


def _swap_text(runs: Runs, old: str, new: str) -> Runs:
    return tuple(Text(run.text.replace(old, new)) if isinstance(run, Text) else run for run in runs)
