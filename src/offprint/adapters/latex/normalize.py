"""Rewrite the LaTeX that pandoc misreads into LaTeX it reads. Pure.

Pandoc's reader knows the common constructs and hands back the rest as raw source. Each step here
removes one reason for that, and says which. None of them changes what the reader of the paper
sees. `\\offprintmark{...}` is how a step leaves a note for the mapper: pandoc doesn't know the
command, so it comes back untouched, in its place.
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from offprint.adapters.latex.macros import Macro, read_macros
from offprint.adapters.latex.numbering import format_counter
from offprint.adapters.latex.plain import plain_tex
from offprint.adapters.latex.tex import (
    Command,
    Environment,
    find_commands,
    find_environments,
    maths_pattern,
    read_group,
    read_option,
    replace_commands,
    replace_environments,
    replace_maths,
    skip_space,
    split_top_level,
)

MARK = "offprintmark"
SUBEQUATIONS = "subequations"
SUBEQUATIONS_END = "subequations-end"
REFERENCES = "references"
REFERENCES_END = "references-end"
BIBITEM = "bibitem:"
RESTATABLE = "restatable:"
RESTATED = "restated:"
ALGORITHM = "algorithm"
TABLE = "table"
LABEL = "label:"
ITEM = "item:"
DRAWING = "offprintdrawing"
UNNUMBERED = "unnumbered"
COUNTER = "counter:"
HEADER_ROW = "header-row"
APPENDIX = "appendix"

_MAX_EXPANSIONS = 5


def mark(note: str) -> str:
    return rf"\{MARK}{{{note}}}"


# Macros


def style_definitions(styles: str) -> str:
    """The macros and theorems a paper's own package defines, for pandoc, which can't open it.

    A style file also redefines LaTeX's insides, which would break pandoc, so only a definition
    that doesn't touch them is kept: no `@`, and nothing redefined. `\\providecommand` defines a
    command that LaTeX may already have, as in `\\providecommand{\\section}{}`. Pandoc can't tell
    and would lose its own, so those are left out.
    """
    macros = [
        macro.source
        for macro in read_macros(styles)
        if "@" not in macro.source and re.match(r"\\(?:newcommand|Decl)", macro.source)
    ]
    theorems = re.findall(
        r"\\(?:newtheorem|declaretheorem|spnewtheorem)\*?[^\n@]*\}[^\n@]*$", styles, re.MULTILINE
    )
    return "\n".join((*macros, *theorems))


_STRUCTURE = re.compile(
    r"\\\\|\\(?:(?:begin|end)\s*\{|(?:shortstack|thead|makecell|parbox|multicolumn|multirow|hline"
    r"|cline|toprule|midrule|cmidrule|bottomrule|item|caption|captionof|label|includegraphics"
    r"|subfloat|section|subsection|subsubsection|chapter|bibitem)(?![A-Za-z]))"
)


def expand_structure_macros(text: str, macros: Iterable[Macro]) -> str:
    """Expand macros that hold what the other steps look for, such as `\\be` for an equation.

    Pandoc expands macros too, but after these steps. One for a table cell of two lines would
    reach it with its `\\\\`, and tear the row apart.
    """
    known = [macro for macro in macros if _STRUCTURE.search(macro.body)]
    for _ in range(_MAX_EXPANSIONS if known else 0):
        before = text
        for macro in known:
            text = _expand(text, macro)
        if text == before:
            break
    return text


_COUNTED = re.compile(r"\\(arabic|alph|Alph|roman|Roman)\s*(?:\*|\{[^{}]*\})")
_ITEM_START = r"\\item(?![A-Za-z])"


def spell_out_items(text: str, definitions: str = "") -> str:
    """Write each label of a list into its item, with a mark: `\\item[(H1)]` and `label=(\\alph*)`.

    Pandoc drops the first and doesn't know the second, and the text refers to both by name.
    """
    defaults: dict[tuple[str, int | None], str] = {}
    for command in find_commands(definitions, "setlist", 1):
        template = _label_template(command.arguments[0])
        names = [name.strip() for name in (command.option or "").split(",")]
        levels = [int(name) for name in names if name.isdecimal()]
        for name in names:
            if template is not None and name and not name.isdecimal():
                defaults |= {(name, level): template for level in (levels or [None])}
    # `\\newlist{steps}{enumerate}{2}` is an `enumerate` with settings of its own.
    kinds = {"enumerate": "enumerate", "itemize": "itemize"}
    for command in find_commands(definitions, "newlist", 3):
        kinds[command.arguments[0].strip()] = command.arguments[1].strip().rstrip("*")
    return _Items(defaults, kinds).spell_out(text, {}, {})


_SET_COUNT = re.compile(
    r"\\(setcounter|addtocounter)\s*\{enum(?:i|ii|iii|iv)\}\s*\{\s*(-?\d+)\s*\}"
)
_OLD_LABEL = re.compile(r"(?<![A-Za-z\\])([AaIi1])(?![A-Za-z])")
_OLD_STYLES = {"A": "Alph", "a": "alph", "I": "Roman", "i": "roman", "1": "arabic"}


@dataclass(frozen=True, slots=True)
class _Items:
    defaults: Mapping[tuple[str, int | None], str]
    kinds: Mapping[str, str]

    def spell_out(self, text: str, levels: Mapping[str, int], counts: dict[str, int]) -> str:
        """`levels` says how deep in each kind of list this is, and `counts` where `resume` is."""

        def rewrite(environment: Environment) -> str:
            return self._list(environment, levels, counts)

        return replace_environments(text, "|".join(map(re.escape, self.kinds)), rewrite)

    def _list(
        self, environment: Environment, levels: Mapping[str, int], counts: dict[str, int]
    ) -> str:
        name = environment.name
        kind = self.kinds[name]
        option, at = read_option(environment.body, 0)
        option = option or ""
        level = levels.get(name, 0) + 1
        inner: dict[str, int] = {}

        def nested(part: str) -> str:
            return self.spell_out(part, {**levels, name: level}, inner)

        parts = split_top_level(environment.body[at:], _ITEM_START)
        if kind not in ("enumerate", "itemize"):
            return rf"\begin{{{kind}}}{environment.body}\end{{{kind}}}"
        ordered = kind == "enumerate"
        template = (
            _label_template(option)
            or self.defaults.get((name, level))
            or self.defaults.get((name, None))
        )
        labels = [read_option(part, 0) for part in parts[1:]]
        start = re.search(r"start\s*=\s*(\d+)", option)
        resumed = re.search(r"\bresume\b", option) is not None
        moved = any(_SET_COUNT.search(part) for part in parts)
        own = any(label is not None for label, _ in labels)
        if ordered and template is None and (own or start or resumed or moved):
            old = _OLD_LABEL.search(option) if "=" not in option else None
            template = r"\arabic*."
            if old is not None:
                style = rf"\{_OLD_STYLES[old.group(1)]}*"
                template = f"{option[: old.start()]}{style}{option[old.end() :]}"
        count = int(start.group(1)) - 1 if start else counts.get(name, 0) if resumed else 0
        pieces = []
        for index, part in enumerate(parts):
            label, after = labels[index - 1] if index else (None, 0)
            if index and label is None and ordered:
                count += 1
                label = _fill_template(template, count) if template is not None else None
            if label is not None and not ordered and not re.search(r"\w", plain_tex(label)):
                label = None  # Another shape of bullet.
            for change in _SET_COUNT.finditer(part):
                value = int(change.group(2))
                count = value if change.group(1) == "setcounter" else count + value
            text = nested(_SET_COUNT.sub("", part[after:]))
            pieces.append(rf"\item {_lead(label)}{text}" if index else text)
        if ordered:
            counts[name] = count
        kept = f"[{option}]" if option and "=" not in option and template is None else ""
        return rf"\begin{{{kind}}}{kept}{''.join(pieces)}\end{{{kind}}}"


def _lead(label: str | None) -> str:
    """A label as the first words of its item, after a mark."""
    if label is None:
        return ""
    # In braces, it would be one more argument of the mark.
    whole = read_group(label, 0)
    bare = whole[0] if whole and whole[1] == len(label) else label
    return f"{mark(ITEM + plain_tag(label))} {bare} "


def _label_template(option: str) -> str | None:
    """The label of enumitem's `label=(\\alph*)`, if it counts."""
    found = re.search(r"(?<![a-z])label\*?\s*=\s*", option)
    if found is None:
        return None
    group = read_group(option, found.end())
    value = group[0] if group else re.match(r"[^,]*", option[found.end() :]).group()
    return value.strip() if _COUNTED.search(value) else None


def _fill_template(template: str, value: int) -> str:
    return _COUNTED.sub(lambda found: format_counter(found.group(1), value), template)


def plain_tag(tag: str) -> str:
    """The text of a `\\tag` or a label, which can hold maths."""
    return re.sub(r"[$^]|_(?=\w)", "", plain_tex(tag.replace("$", ""))).strip() or tag.strip("$")


def rename_own_listings(text: str, definitions: str) -> str:
    """Give the code environments of `\\lstnewenvironment{code}` the name pandoc knows."""
    for command in find_commands(definitions, "lstnewenvironment", 1):
        text = _rename(text, command.arguments[0].strip(), "lstlisting", 0)
    return text


def expand_own_environments(text: str, definitions: str) -> str:
    """Expand the paper's shorthand environments, such as `eq` for `equation`.

    Only those that hold another environment, for the same reason as the macros.
    """
    for command in find_commands(definitions, "newenvironment|renewenvironment", 1):
        name = command.arguments[0].strip()
        option, at = read_option(definitions, command.end)
        groups = _two_groups(definitions, at)
        if option is not None or groups is None or r"\begin" not in groups[0]:
            continue
        before, after, _ = groups
        text = replace_environments(
            text, re.escape(name), lambda e, a=before, b=after: f"{a}{e.body}{b}"
        )
    return text


def _expand(text: str, macro: Macro) -> str:
    letters = macro.name[-1].isalpha()
    pattern = re.compile(re.escape(macro.name) + (r"(?![A-Za-z@])[ \t]*" if letters else ""))
    pieces: list[str] = []
    at = 0
    while (found := pattern.search(text, at)) is not None:
        values, end = _arguments(text, found.end(), macro)
        pieces.append(text[at : found.start()])
        if values is None:
            pieces.append(found.group())
            at = found.end()
            continue
        pieces.append(
            re.sub(r"#(\d)", lambda m, v=values: _argument(v, int(m.group(1))), macro.body)
            if values
            else macro.body
        )
        at = end
    return "".join((*pieces, text[at:]))


def _argument(values: Sequence[str], number: int) -> str:
    """A macro can use more parameters than it declares. TeX stops there. This leaves a gap."""
    return values[number - 1] if 1 <= number <= len(values) else ""


def _arguments(text: str, at: int, macro: Macro) -> tuple[list[str] | None, int]:
    values: list[str] = []
    if macro.default is not None:
        option, at = read_option(text, at)
        values.append(macro.default if option is None else option)
    while len(values) < macro.parameters:
        group = read_group(text, at)
        if group is None:
            return None, at
        values.append(group[0])
        at = group[1]
    return values, at


_OPERATOR_NAME = re.compile(r"\\qopname\s*\\relax\s*(?P<limits>[mo])\s*(?=\{)")


def rename_commands(text: str, names: Mapping[str, str]) -> str:
    """Give a class's own command the name of the standard one that does the same."""
    for old, new in names.items():
        text = re.sub(rf"\\{old}(?![A-Za-z@])", lambda _, n=new: rf"\{n}", text)
    return text


_MATHS = re.compile(
    r"[_^]\s*[{\\\w]|\\(?:frac|sum|int|prod|leq?|geq?|in|math[a-z]+|left|right|cdot|infty)(?![a-z])"
)


def holds_maths(text: str, name: str) -> bool:
    """Whether an environment nobody knows is a formula: it has maths outside any `$`."""
    for environment in find_environments(text, re.escape(name)):
        if _MATHS.search(replace_maths(environment.body, lambda _: " ")):
            return True
    return False


def plain_operators(text: str) -> str:
    """Some papers use `\\qopname\\relax m{lim}`, which `\\operatorname*{lim}` is made of."""
    return _OPERATOR_NAME.sub(
        lambda found: r"\operatorname*" if found.group("limits") == "m" else r"\operatorname", text
    )


def expand_delimiters(text: str, definitions: str) -> str:
    """Expand what mathtools' `\\DeclarePairedDelimiter{\\abs}{\\lvert}{\\rvert}` defines.

    `\\abs{x}` keeps its size, `\\abs*{x}` fits its content, and `\\abs[\\big]{x}` is told its size.
    """
    bare = re.compile(r"(\\DeclarePairedDelimiter)\s*(\\[A-Za-z]+)")
    definitions = bare.sub(r"\1{\2}", definitions)
    # The declaration names the macro too, and mustn't be expanded itself.
    text = replace_commands(bare.sub(r"\1{\2}", text), "DeclarePairedDelimiter", 3, lambda _: "")
    for declared in find_commands(definitions, "DeclarePairedDelimiter", 3):
        name, left, right = (argument.strip() for argument in declared.arguments)

        def replace(command: Command, left: str = left, right: str = right) -> str:
            content = command.arguments[0]
            if command.starred:
                return rf"\left{left} {content}\right{right} "
            size = command.option or ""
            return f"{size}{left} {content}{size}{right} "

        # TeX takes the next token for an argument with no braces, as in `\\abs C`.
        text = re.sub(
            rf"({re.escape(name)})(?![A-Za-z@])\s*(\\[A-Za-z]+|[^\s{{}}\[\]*\\])", r"\1{\2}", text
        )
        for _ in range(_MAX_EXPANSIONS):
            changed = replace_commands(text, re.escape(name.lstrip("\\")), 1, replace)
            if changed == text:
                break
            text = changed
    return text


# Switches

_SWITCH = re.compile(
    r"\\(?:(?P<new>newbool|providebool|newtoggle|providetoggle)"
    r"|(?P<on>booltrue|toggletrue)|(?P<off>boolfalse|togglefalse)"
    r"|(?P<set>setbool|settoggle)|(?P<test>ifbool|iftoggle|notbool|nottoggle))(?![A-Za-z])"
)


def resolve_switches(text: str, switches: dict[str, bool] | None = None) -> str:
    """Keep the branch an etoolbox switch chooses, as in `\\ifbool{draft}{...}{...}`.

    Papers use these for a long and a short version. Pandoc would return both as raw source.
    `switches` holds the state so far, and is updated.
    """
    switches = {} if switches is None else switches
    pieces: list[str] = []
    at = 0
    while (found := _SWITCH.search(text, at)) is not None:
        pieces.append(text[at : found.start()])
        name = read_group(text, found.end())
        if name is None:
            pieces.append(found.group())
            at = found.end()
            continue
        key, at = name[0].strip(), name[1]
        if found.group("new"):
            switches[key] = False
        elif found.group("on") or found.group("off"):
            switches[key] = found.group("on") is not None
        elif found.group("set"):
            if (value := read_group(text, at)) is not None:
                switches[key], at = value[0].strip() == "true", value[1]
        elif (branches := _two_groups(text, at)) is not None:
            yes, no, at = branches
            negated = found.group("test").startswith("not")
            chosen = yes if switches.get(key, False) != negated else no
            pieces.append(resolve_switches(chosen, switches))
        else:
            pieces.append(text[found.start() : at])
    return "".join((*pieces, text[at:]))


def _two_groups(text: str, at: int) -> tuple[str, str, int] | None:
    first = read_group(text, at)
    second = read_group(text, first[1]) if first else None
    return (first[0], second[0], second[1]) if first and second else None


# Theorems

_MACRO_TITLE = re.compile(
    r"(\\newtheorem\*?\s*\{[^{}]*\}\s*(?:\[\w+\])?\s*)"
    r"\{\s*(?:\\protect\s*)?(\\[A-Za-z]+)\s*\}"
)
_KEY = re.compile(r"(\w+)\s*=\s*(\{[^{}]*\}|[^,]*)")


def plain_theorems(preamble: str) -> str:
    """Declare every theorem with `\\newtheorem`, the one form pandoc knows."""

    def declared(command: Command) -> str:
        options = {key: value.strip("{} ") for key, value in _KEY.findall(command.option or "")}
        declarations = []
        for name in command.arguments[0].split(","):
            name = name.strip()
            title = options.get("name") or options.get("title") or name.capitalize()
            star = "*" if options.get("numbered") in ("no", "false") else ""
            sibling = options.get("sibling") or options.get("numberlike")
            parent = options.get("parent") or options.get("numberwithin") or options.get("within")
            shared = f"[{sibling}]" if sibling and not star else ""
            within = f"[{parent}]" if parent and not star and not shared else ""
            declarations.append(rf"\newtheorem{star}{{{name}}}{shared}{{{title}}}{within}")
        return "\n".join(declarations)

    def springer(command: Command) -> str:
        star = "*" if command.starred else ""
        shared = f"[{command.option}]" if command.option and not star else ""
        return rf"\newtheorem{star}{{{command.arguments[0]}}}{shared}{{{command.arguments[1]}}}"

    preamble = _plain_titles(_options_last(preamble))
    preamble = replace_commands(preamble, "declaretheorem", 1, declared)
    return _drop_styles(replace_commands(preamble, "spnewtheorem", 2, springer))


def _plain_titles(preamble: str) -> str:
    """Spell out a title that is a macro, as in `\\newtheorem{lem}{\\protect\\lemmaname}`.

    LaTeX reads it when the theorem is set, by when the macro exists. Pandoc reads it here.
    """
    names = {macro.name: macro.body for macro in read_macros(preamble) if macro.parameters == 0}

    def replace(found: re.Match[str]) -> str:
        title = names.get(found.group(2))
        return found.group() if title is None else f"{found.group(1)}{{{title}}}"

    return _MACRO_TITLE.sub(replace, preamble)


def _options_last(preamble: str) -> str:
    """`\\declaretheorem{x}[options]` and `\\declaretheorem[options]{x}` are the same."""
    return re.sub(
        r"(\\declaretheorem)\s*(\{[^{}]*\})\s*(\[(?:[^\[\]{}]|\{[^{}]*\})*\])", r"\1\3\2", preamble
    )


def _drop_styles(preamble: str) -> str:
    """`\\spnewtheorem` ends with two font arguments, which `\\newtheorem` hasn't got."""
    return re.sub(
        r"(\\newtheorem\*?\{[^{}]*\}(?:\[\w+\])?\{[^{}]*\})(?:\{\\\w+\})+", r"\1", preamble
    )


def plain_restatable(body: str) -> str:
    """`restatable` is a theorem that is typeset again later, through a macro it names.

    The copy would repeat the theorem under the same number, so the macro becomes a reference.
    """
    names: list[str] = []

    def replace(environment: Environment) -> str:
        note, at = read_option(environment.body, 0)
        theorem = read_group(environment.body, at)
        macro = read_group(environment.body, theorem[1]) if theorem else None
        if theorem is None or macro is None:
            return environment.body
        names.append(macro[0].strip())
        option = f"[{note}]" if note is not None else ""
        text = mark(f"{RESTATABLE}{names[-1]}") + environment.body[macro[1] :]
        return rf"\begin{{{theorem[0]}}}{option}{text}\end{{{theorem[0]}}}"

    body = replace_environments(body, r"restatable\*?", replace)
    for name in filter(str.isalpha, names):
        body = re.sub(rf"\\{name}\*?(?![A-Za-z])", lambda _, n=name: mark(f"{RESTATED}{n}"), body)
    return body


# Layout

_BOXES = {
    # How many arguments each takes before the one it shows.
    "resizebox": 2,
    "scalebox": 1,
    "adjustbox": 1,
    "rotatebox": 1,
    "raisebox": 1,
    "makebox": 0,
    "framebox": 0,
    "mbox": 0,
    "fbox": 0,
    "centerline": 0,
    "colorbox": 1,
}
_RENAMED = {
    "figure*": "figure",
    "wrapfigure": "figure",
    "SCfigure": "figure",
    "sidewaysfigure": "figure",
    "sidewaysfigure*": "figure",
    "table*": "table",
    "wraptable": "table",
    "sidewaystable": "table",
    "sidewaystable*": "table",
    "SCtable": "table",
    "longtable*": "longtable",
    "IEEEeqnarray": "eqnarray",
    "IEEEeqnarray*": "eqnarray*",
    "IEEEproof": "proof",
    "tablenotes": "itemize",
    "Proof": "proof",
}
# How many arguments each takes that its new name doesn't.
_EXTRA_ARGUMENTS = {"wrapfigure": 2, "wraptable": 2, "IEEEeqnarray": 1, "IEEEeqnarray*": 1}
_TRANSPARENT = {
    # Environments that only lay their content out, and how many arguments each takes.
    "adjustbox": 1,
    "adjustwidth": 2,
    "adjustwidth*": 2,
    "multicols": 1,
    "multicols*": 1,
    "spacing": 1,
    "threeparttable": 0,
    "threeparttable*": 0,
    "measuredfigure": 0,
    "landscape": 0,
    "small": 0,
    "footnotesize": 0,
    "scriptsize": 0,
    "normalsize": 0,
    "large": 0,
    "singlespace": 0,
    "doublespace": 0,
    "onehalfspace": 0,
    "sloppypar": 0,
    "samepage": 0,
    "appendices": 0,
    "subappendices": 0,
    "flushleft": 0,
    "flushright": 0,
    "center": 0,
    "titlepage": 0,
    "tiny": 0,
    "Large": 0,
    "LARGE": 0,
    "huge": 0,
    "framed": 0,
    "mdframed": 0,
    "tcolorbox": 0,
    "strip": 0,
    "widetext": 0,
    "ThreePartTable": 0,
}
_APPENDICES = ("appendices", "subappendices")


_ALIGNMENT = re.compile(
    r"\\(?:centering|raggedright|raggedleft|arraybackslash|RaggedRight|RaggedLeft|Centering"
    r"|noindent|today|FloatBarrier|begingroup|endgroup|leavevmode)(?![A-Za-z])[ \t]*"
)


def drop_alignment(text: str) -> str:
    """Take out switches that take no argument. Pandoc reads what follows as one.

    `\\centering{\\includegraphics{a}}` would lose the image, and `\\arraybackslash 500` a value.
    """
    return _ALIGNMENT.sub("", text)


def unwrap_boxes(text: str) -> str:
    """Take content out of `\\resizebox` and the like, which pandoc keeps as raw source.

    A box of plain text in a formula stays: there, `\\mbox` says the content isn't maths.
    """
    shown = {name: skipped for name, skipped in _BOXES.items() if name not in ("mbox", "fbox")}
    text = replace_commands(text, "parbox", 2, _one_line)
    for _ in range(_MAX_EXPANSIONS):
        before = text
        for name, skipped in shown.items():
            text = replace_commands(text, name, skipped + 1, lambda box: box.arguments[-1])
        if text == before:
            break
    return text


def plain_environments(text: str) -> str:
    """Give starred, wrapped and rotated floats their plain name, and drop layout wrappers."""
    for old, new in _RENAMED.items():
        text = _rename(text, old, new, _EXTRA_ARGUMENTS.get(old, 0))
    for name, arguments in _TRANSPARENT.items():
        text = unwrap_environment(text, name, arguments)
    return text


def _rename(text: str, old: str, new: str, arguments: int) -> str:
    def replace(environment: Environment) -> str:
        at = _skip_arguments(environment.body, arguments) if arguments else 0
        return rf"\begin{{{new}}}{environment.body[at:]}\end{{{new}}}"

    return _until_stable(text, re.escape(old), replace)


def unwrap_environment(text: str, name: str, arguments: int = 0) -> str:
    """Remove an environment's `\\begin` and `\\end`, with their arguments, and keep its content."""

    def replace(environment: Environment) -> str:
        start = mark(APPENDIX) if name in _APPENDICES else ""
        content = environment.body[_skip_arguments(environment.body, arguments) :]
        return f"{start}\n{content}\n"

    return _until_stable(text, re.escape(name), replace)


def _until_stable(text: str, name: str, replace) -> str:
    """Replace nested environments too, from the outside in."""
    while next(find_environments(text, name), None) is not None:
        changed = replace_environments(text, name, replace)
        if changed == text:
            break
        text = changed
    return text


def _skip_arguments(text: str, arguments: int) -> int:
    _, at = read_option(text, 0)
    for _ in range(arguments):
        _, at = read_option(text, at)
        group = read_group(text, at)
        if group is None:
            break
        at = group[1]
    return read_option(text, at)[1] if arguments else at


def plain_lists(text: str) -> str:
    """Pandoc gives up on a list whose options it can't read. Most only set its spacing.

    It also gives up on a `description` with an item that describes nothing.
    """

    def replace(environment: Environment) -> str:
        option, at = read_option(environment.body, 0)
        body = plain_lists(environment.body[at:] if option is not None else environment.body)
        items = re.findall(r"\\item(?![A-Za-z])\s*(\[?)", body)
        if environment.name == "description" and not any(items):
            return rf"\begin{{itemize}}{body}\end{{itemize}}"
        if environment.name == "description":
            body = re.sub(r"\\item(?![A-Za-z])\s*(?!\s*\[)", lambda _: r"\item[] ", body)
        return _whole(environment, body)

    # A label before the first item is on what surrounds the list, and pandoc drops it.
    text = re.sub(
        r"(\\begin\{(?:enumerate|itemize)\}(?:\[[^\]]*\])?)\s*(\\label\{[^{}]*\})", r"\2\1", text
    )
    return replace_environments(text, "itemize|description", replace)


_WITH_SUBCAPTION = re.compile(r"\\subcaption(?![A-Za-z])")


def plain_floats(text: str) -> str:
    """Make every float a `figure` that says what it is, with its labels in its caption.

    Pandoc keeps a figure's caption whatever it holds. It drops a table's if it can't read the
    cells, and a label if it isn't where it expects one.
    """

    def part(environment: Environment) -> str:
        body = re.sub(r"\\subcaption(?![A-Za-z])", lambda _: r"\caption", environment.body)
        return rf"\begin{{subfigure}}{_labels_in_caption(body)}\end{{subfigure}}"

    def whole(environment: Environment) -> str:
        _, at = read_option(environment.body, 0)
        body = _caption_last(replace_environments(environment.body[at:], _PARTS, part))
        note = mark(TABLE) if environment.name == "table" else ""
        return "\n\n".join(
            rf"\begin{{figure}}{note}{_labels_in_caption(piece)}\end{{figure}}"
            for piece in _by_caption(body)
        )

    return replace_environments(text, "figure|table", whole)


_PARTS = "subfigure|subtable"
_CONTENT = re.compile(r"\\includegraphics|\\begin\{(?:tabular|longtable|tikzpicture|overpic)\}")
_LABELS = re.compile(r"(?:\s*\\label\s*\{[^{}]*\})*")


def _caption_last(body: str) -> str:
    """Put the caption of a float with parts after them. Pandoc keeps the last it reads."""
    captions = _own_captions(body)
    if len(captions) != 1 or next(find_environments(body, _PARTS), None) is None:
        return body
    start, end = captions[0].start, captions[0].end
    return f"{body[:start]}{body[end:]}{body[start:end]}"


def _by_caption(body: str) -> list[str]:
    """Cut a float with several captions into one for each: LaTeX numbers every caption.

    Two images side by side in minipages are the usual case. Where the first caption comes before
    anything else, each piece starts with its caption, and otherwise it ends with it.
    """
    captions = _own_captions(body)
    numbered = [caption for caption in captions if not _is_starred(caption)]
    if numbered and len(numbered) < len(captions):
        # Beside a numbered caption, `\\caption*` is a note. Pandoc would keep only one of them.
        body = replace_commands(
            body, "caption", 1, lambda c: _as_note(c) if _is_starred(c) else _as_is(c)
        )
    if len(numbered) < 2:
        return [body]
    body = re.sub(r"\\end\{minipage\}", "", body)
    body = re.sub(r"\\begin\{minipage\}(?:\[[^\]]*\])*\s*\{[^{}]*\}", "", body)
    captions = _own_captions(body)
    content = _CONTENT.search(body)
    if content is not None and content.start() > captions[0].start:
        cuts = [caption.start for caption in captions[1:]]
    else:
        cuts = [_LABELS.match(body, caption.end).end() for caption in captions[:-1]]
    return [body[start:end] for start, end in pairwise((0, *cuts, len(body)))]


def _is_starred(caption: Command) -> bool:
    return mark(UNNUMBERED) in caption.arguments[0]


def _as_note(caption: Command) -> str:
    return f"\n\n{caption.arguments[0].replace(mark(UNNUMBERED), '')}\n\n"


def _as_is(caption: Command) -> str:
    return rf"\caption{{{caption.arguments[0]}}}"


def _own_captions(body: str) -> list[Command]:
    """The captions of a float itself, not of its parts."""
    parts = [(part.start, part.end) for part in find_environments(body, _PARTS)]
    return [
        caption
        for caption in find_commands(body, "caption", 1)
        if not any(start < caption.start < end for start, end in parts)
    ]


def _labels_in_caption(body: str) -> str:
    """Move the labels of a float, not those of its parts or equations, into its caption."""
    labels: list[str] = []

    def take(command: Command) -> str:
        labels.append(mark(LABEL + " ".join(command.arguments[0].split())))
        return ""

    pieces: list[str] = []
    at = 0
    for inner in find_environments(body, rf"{_PARTS}|{_WITH_LABELS}"):
        pieces += [replace_commands(body[at : inner.start], "label", 1, take)]
        pieces.append(body[inner.start : inner.end])
        at = inner.end
    stripped = "".join((*pieces, replace_commands(body[at:], "label", 1, take)))
    if not labels:
        return body
    for caption in _own_captions(stripped):
        at = stripped.index("{", caption.start) + 1
        return f"{stripped[:at]}{''.join(labels)}{stripped[at:]}"
    return body


_WITH_LABELS = r"(?:equation|align|gather|eqnarray|multline|lstlisting)\*?"


def plain_subfigures(text: str) -> str:
    """`\\subfloat[caption]{image}` and `\\subfigure[caption]{image}` become environments."""

    def replace(command: Command) -> str:
        caption = rf"\caption{{{command.option}}}" if command.option else ""
        width = r"{\linewidth}"
        content = command.arguments[0]
        return rf"\begin{{subfigure}}{width}{content}{caption}\end{{subfigure}}"

    def boxed(command: Command) -> str:
        caption, content = command.arguments
        return replace(Command(command.name, caption, (content,), command.start, command.end))

    def page(environment: Environment) -> str:
        if not _WITH_SUBCAPTION.search(environment.body):
            return _whole(environment, environment.body)
        at = _skip_arguments(environment.body, 1)
        body = _WITH_SUBCAPTION.sub(lambda _: r"\caption", environment.body[at:])
        return rf"\begin{{subfigure}}{{\linewidth}}{body}\end{{subfigure}}"

    text = replace_environments(text, "minipage", page)
    # `\begin{subfigure}` has no backslash before its name, so it isn't matched here.
    text = replace_commands(text, "subfloat|subfigure", 1, replace)
    return replace_commands(text, "subcaptionbox", 2, boxed)


_FLOATS = "|".join(("figure", "table", "longtable", *map(re.escape, _RENAMED)))


def float_captions(text: str) -> str:
    """`\\captionof{table}{...}` makes a float of what's around it, or of itself alone."""

    def surrounding(environment: Environment) -> str:
        found = next(find_commands(environment.body, "captionof", 2), None)
        if found is None:
            return _whole(environment, environment.body)
        own = _RENAMED.get(environment.name, environment.name)
        kinds = {c.arguments[0].strip() for c in find_commands(environment.body, "captionof", 2)}
        if kinds - {own} and (apart := _side_by_side(environment.body, own)) is not None:
            return apart
        if environment.name in _FLOAT_NAMES:
            return _whole(environment, environment.body)
        kind = found.arguments[0].strip()
        at = _skip_arguments(environment.body, 1) if environment.name == "minipage" else 0
        return rf"\begin{{{kind}}}{environment.body[at:]}\end{{{kind}}}"

    text = replace_environments(text, rf"{_FLOATS}|center|minipage", surrounding)
    pieces: list[str] = []
    at = 0
    for environment in find_environments(text, _FLOATS):
        pieces += [_alone(text[at : environment.start]), text[environment.start : environment.end]]
        at = environment.end
    return "".join((*pieces, _alone(text[at:])))


def _side_by_side(body: str, kind: str) -> str | None:
    """A float for each minipage, if every caption is in one: a table beside a figure."""
    pages = list(find_environments(body, "minipage"))
    captions = [*find_commands(body, "caption", 1), *find_commands(body, "captionof", 2)]
    if len(pages) < 2 or not all(
        any(page.start < caption.start < page.end for page in pages) for caption in captions
    ):
        return None
    floats = []
    for page in pages:
        found = next(find_commands(page.body, "captionof", 2), None)
        name = found.arguments[0].strip() if found else kind
        if name not in ("figure", "table"):
            name = "figure"
        floats.append(
            rf"\begin{{{name}}}{page.body[_skip_arguments(page.body, 1) :]}\end{{{name}}}"
        )
    return "\n\n".join(floats)


_FLOAT_NAMES = frozenset(("figure", "table", "longtable", *_RENAMED))


def _alone(text: str) -> str:
    def replace(caption: Command) -> str:
        kind, words = caption.arguments
        return rf"\begin{{{kind.strip()}}}\caption{{{words}}}\end{{{kind.strip()}}}"

    return replace_commands(text, "captionof", 2, replace)


# Headings


def plain_parts(text: str, *, chapters: bool) -> str:
    """Make `\\part` a heading without a number. Pandoc would push every section a level down."""
    count = 0

    def replace(command: Command) -> str:
        nonlocal count
        count += not command.starred
        number = "" if command.starred else f"Part {format_counter('Roman', count)}. "
        heading = "chapter" if chapters else "section"
        return rf"\{heading}*{{{number}{command.arguments[0]}}}"

    return replace_commands(text, "part", 1, replace)


def plain_captions(text: str) -> str:
    """Drop the short title of `\\caption[short]{long}`, meant for a list of figures.

    `\\caption*` prints no number, which pandoc doesn't say, so it gets a mark.
    """

    def replace(command: Command) -> str:
        note = mark(UNNUMBERED) if command.starred else ""
        return rf"\caption{{{note}{command.arguments[0]}}}"

    text = replace_commands(text, "captionof", 2, lambda c: rf"\caption{{{c.arguments[1]}}}")
    return replace_commands(text, "caption", 1, replace)


def plain_algorithms(text: str) -> str:
    """An algorithm is a float with a drawing in it: the IR has no block for one."""

    def replace(environment: Environment) -> str:
        _, at = read_option(environment.body, 0)
        body = environment.body[at:]
        captions = [f"\\caption{{{c.arguments[0]}}}" for c in find_commands(body, "caption", 1)]
        labels = [f"\\label{{{c.arguments[0]}}}" for c in find_commands(body, "label", 1)]
        steps = replace_commands(body, "caption", 1, lambda _: "")
        if "\\begin{algorithmic}" not in steps:
            # algorithm2e: its commands only work inside its own environment.
            steps = rf"\begin{{algorithm}}[H]{steps}\end{{algorithm}}"
        drawing = rf"\begin{{{DRAWING}}}{steps}\end{{{DRAWING}}}"
        head = "".join((*captions[:1], *labels[:1]))
        return rf"\begin{{figure}}{mark(ALGORITHM)}{head}{drawing}\end{{figure}}"

    return replace_environments(text, r"algorithm\*?|algorithm2e|procedure", replace)


def plain_front_commands(text: str) -> str:
    """Some classes take the abstract as a command. The environment says the same."""
    return replace_commands(
        text, "abstract", 1, lambda c: rf"\begin{{abstract}}{c.arguments[0]}\end{{abstract}}"
    )


@dataclass(frozen=True, slots=True)
class _Column:
    align: str
    maths: bool = False
    joint: str = ""
    """What `@{...}` sets between this column and the next, as in `r@{.}l` for decimals."""


_SPACING = re.compile(
    r"\\(?:hspace\*?|hskip|extracolsep|kern)\s*(?:\{[^{}]*\}|[-\d.]+\s*[a-z]+)"
    r"|\\(?:q?quad|enspace|enskip|thinspace|hfill|fill|tabcolsep|[,;:! ])|[~{}\s]"
)


def _columns(spec: str, types: Mapping[str, str] | None = None) -> list[_Column]:
    """The columns of a specification, with what it adds to their cells.

    Pandoc gives up on a table over `>{...}`, `@{...}` or a type the paper defines. `types` has
    the paper's own, by letter.
    """
    columns: list[_Column] = []
    maths = False
    at = 0
    while at < len(spec) and len(columns) < _MAX_COLUMNS:
        character = spec[at]
        at += 1
        if character in "@!<>":
            group = read_group(spec, at)
            if group is None:
                continue
            content, at = group
            if character == ">":
                maths = maths or content.rstrip().endswith(("$", r"\("))
            elif character in "@!" and columns and _SPACING.sub("", content):
                columns[-1] = replace(columns[-1], joint=content)
        elif character == "*":
            count = read_group(spec, at)
            inner = read_group(spec, count[1]) if count else None
            if count is None or inner is None:
                break
            repeats = int(count[0]) if count[0].strip().isdecimal() else 1
            columns += _columns(inner[0], types) * min(repeats, _MAX_COLUMNS)
            at = inner[1]
        elif character.isalpha():
            _, at = read_option(spec, at)  # siunitx's `S[table-format=1.2]`.
            while (group := read_group(spec, at)) is not None:
                at = group[1]  # The width of `p{3cm}`, or the arguments of dcolumn's `D`.
            own = (types or {}).get(character)
            if own is not None:
                columns += _columns(own, {k: v for k, v in (types or {}).items() if k != character})
            else:
                align = character if character in "lcr" else "l"
                columns.append(_Column(align, maths))
            maths = False
    if columns and columns[-1].joint:
        columns[-1] = replace(columns[-1], joint="")  # After the last, it's only an edge.
    return columns[:_MAX_COLUMNS]


def _aligned(columns: Sequence[_Column]) -> str:
    return "".join(column.align for column in columns)


_LEADING = re.compile(
    r"(?:\s*\\(?:hline|toprule|midrule|bottomrule|cline\s*\{[^{}]*\}|noalign\s*\{[^{}]*\}"
    r"|cmidrule\s*(?:\([^()]*\))?\s*\{[^{}]*\})(?![A-Za-z])(?:\[[^\]]*\])?)*\s*"
)


def _plain_rows(rows: str, columns: Sequence[_Column]) -> tuple[str, str]:
    """Do to the cells what their columns would, and keep each on one line.

    Returns the column types and the rows. Two columns with something between them become one.
    """
    joined = {index for index, column in enumerate(columns) if column.joint}
    plain = []
    for row in split_top_level(rows, _ROW):
        cells = split_top_level(row, r"(?<!\\)&")
        kept: list[str] = []
        at = 0
        glue = ""
        for cell in cells:
            span = next(find_commands(cell, "multicolumn", 3), None)
            width = int(span.arguments[0]) if span and span.arguments[0].strip().isdecimal() else 1
            start = _LEADING.match(cell).end() if at == 0 else 0
            lead, text = cell[:start], cell[start:]
            text = _single_line(text)
            if span is not None:
                inside = len(joined & set(range(at, at + width - 1)))
                count = span.arguments[0]
                text = text.replace(f"{{{count}}}", f"{{{width - inside}}}", 1) if inside else text
            elif at < len(columns) and columns[at].maths and text.strip() and "$" not in text:
                text = f"${text.strip()}$"
            if glue and kept:
                both = kept[-1].strip() and text.strip()
                kept[-1] = f"{kept[-1].rstrip()}{glue if both else ''}{text.strip()}"
            else:
                kept.append(lead + text)
            end = at + width - 1
            glue = columns[end].joint if end < len(columns) and end in joined else ""
            at += width
        plain.append(" & ".join(kept))
    types = [c.align for i, c in enumerate(columns) if i - 1 not in joined]
    return "".join(types), " \\\\\n".join(plain)


def _single_line(cell: str) -> str:
    """A `\\\\` inside a cell breaks its line. Pandoc would end the row there."""
    cell = re.sub(r"\\begin\{minipage\}(?:\[[^\]]*\])*\s*\{[^{}]*\}|\\end\{minipage\}", " ", cell)
    if r"\begin" in cell or "$" in cell:
        return cell
    return _LINE_BREAK.sub(" ", cell)


_COLUMN_TYPE = "newcolumntype"


def plain_tables(text: str, definitions: str = "") -> str:
    """Turn every kind of table into `tabular` or `longtable`, with plain columns."""
    types: dict[str, str] = {}
    for command in find_commands(definitions, _COLUMN_TYPE, 1):
        option, at = read_option(definitions, command.end)
        meaning = read_group(definitions, at)
        if option is None and meaning is not None:
            types[command.arguments[0].strip()] = meaning[0]

    def rewrite(environment: Environment) -> str:
        body = plain_tables(environment.body, definitions)
        _, at = read_option(body, 0)
        if environment.name in _SIZED_TABLES:
            width = read_group(body, at)
            _, at = read_option(body, width[1] if width else at)
        spec = read_group(body, at)
        if spec is None:
            return _whole(environment, body)
        at = read_option(body, spec[1])[1] if environment.name.startswith("Nice") else spec[1]
        rows = re.sub(r"\\CodeAfter(?![A-Za-z]).*", "", body[at:], flags=re.DOTALL)
        rows = re.sub(r"\\addlinespace(?![A-Za-z])\s*(?:\[[^\]]*\])?", "", rows)
        rows = replace_commands(rows, "Block", 2, lambda block: block.arguments[1])
        rows = replace_commands(rows, "multicolumn", 3, _plain_span)
        rows = replace_commands(rows, "shortstack|thead|makecell", 1, _one_line)
        columns, rows = _plain_rows(_first_heads(rows), _columns(spec[0], types))
        name = "longtable" if environment.name == "longtable" else "tabular"
        return rf"\begin{{{name}}}{{{columns}}}{rows}\end{{{name}}}"

    return replace_environments(text, _TABLES, rewrite)


_LINE_BREAK = re.compile(r"\\\\\*?(?:[ \t]*\[[^\]\n]*\])?")


def _one_line(cell: Command) -> str:
    """A cell with lines of its own. Pandoc would take each for a row."""
    return f"{{{_LINE_BREAK.sub(' ', cell.arguments[-1])}}}"


_RULES = re.compile(
    r"\\(?:hline|toprule|midrule|bottomrule|noalign\s*\{[^{}]*\}|tabularnewline)(?![A-Za-z])"
    r"(?:\[[^\]]*\])?"
)


def _has_cells(rows: str) -> bool:
    """Whether there's text in these rows, besides a caption and rules."""
    rows = replace_commands(_PART_RULE.sub("", rows), "caption|label", 1, lambda _: "")
    return bool(re.sub(r"\\\\(?:\[[^\]]*\])?|[&\s]", "", _RULES.sub("", rows)))


_LONG_PARTS = re.compile(r"\\end(firsthead|head|foot|lastfoot)(?![A-Za-z])")


def _first_heads(rows: str) -> str:
    """Keep what a `longtable` prints once: its first head, its rows and its last foot.

    Each of its heads and feet ends with a command that says what it was. The others repeat on
    every page. A caption stays, wherever it is.
    """
    pieces = _LONG_PARTS.split(rows)
    if len(pieces) == 1:
        return rows
    parts = dict(zip(pieces[1::2], pieces[0::2], strict=False))
    head = parts.get("firsthead", parts.get("head", ""))
    foot = parts.get("lastfoot", parts.get("foot", ""))
    dropped = "".join(part for part in parts.values() if part not in (head, foot))
    caption = ""
    if not any(find_commands(head + foot, "caption", 1)):
        found = next(find_commands(dropped, "caption", 1), None)
        if found is not None:
            caption = dropped[found.start : _LABELS.match(dropped, found.end).end()] + r" \\ "
    rule = r" \midrule " if _has_cells(head) else ""
    return f"{caption}{head}{rule}{pieces[-1]} {foot}"


def _plain_span(cell: Command) -> str:
    count, spec, content = cell.arguments
    return rf"\multicolumn{{{count.strip()}}}{{{_aligned(_columns(spec)) or 'l'}}}{{{content}}}"


_SIZED_TABLES = ("tabular*", "tabularx", "tabulary", "NiceTabular*", "NiceTabularX", "xltabular")
_TABLES = r"tabular[*xy]?|longtable|NiceTabular[*X]?|xltabular"
_MAX_COLUMNS = 200
_RULE = re.compile(r"\\(?:midrule|hline|toprule)(?![A-Za-z])")
_TOP_RULE = re.compile(r"\s*(?:\\(?:toprule|hline)(?![A-Za-z])(?:\[[^\]]*\])?\s*)*")
_PART_RULE = re.compile(
    r"\\(?:cmidrule|cline)(?![A-Za-z])\s*(?:\([^()]*\))?\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}"
)
_ROW = r"\\\\(?:\*)?(?:[ \t]*\[[^\]\n]*\])?|\\tabularnewline(?![A-Za-z])"


def mark_header_rows(text: str) -> str:
    """Mark every row of a header with several. Pandoc takes only the first row for one.

    What's above the first `\\midrule` is the header. With `\\hline`, which may also divide the
    body, it has to look like a header too: a partial rule or a spanning cell.
    """

    def replace(environment: Environment) -> str:
        at = _after_columns(environment)
        # Below the header, pandoc takes the range of a partial rule for the text of a cell.
        plain = _whole(environment, _PART_RULE.sub("", environment.body))
        start = _TOP_RULE.match(environment.body, at).end()
        rule = _RULE.search(environment.body, start)
        if rule is None:
            return plain
        head = environment.body[start : rule.start()]
        rows = [row for row in split_top_level(_PART_RULE.sub("", head), _ROW) if row.strip()]
        levels = _PART_RULE.search(head) or "\\multicolumn" in head or "\\multirow" in head
        several = sum(map(_has_cells, rows)) > 1
        if not several or not (rule.group() == r"\midrule" or levels):
            return plain
        lines = [_mark_row(row.strip()) if _has_cells(row) else row.strip() for row in rows]
        marked = "".join(f"{line} \\\\\n" for line in lines)
        rest = _PART_RULE.sub("", environment.body[rule.start() :])
        return _whole(environment, environment.body[:start] + marked + rest)

    return replace_environments(text, "tabular|longtable", replace)


_SPANNING = re.compile(r"\s*\\(multicolumn|multirow)(?![A-Za-z])")


def _mark_row(row: str) -> str:
    """Mark a header row in its first plain cell. Pandoc only knows a span that starts its cell."""
    cells = split_top_level(row, "&")
    plain = [index for index, cell in enumerate(cells) if not _SPANNING.match(cell)]
    # An empty cell may be under a `\multirow`, and then pandoc drops it with the mark.
    filled = [index for index in plain if cells[index].strip()]
    if filled:
        cells[filled[0]] = f"{mark(HEADER_ROW)} {cells[filled[0]].lstrip()}"
        return " & ".join(cells)
    for index, cell in enumerate(cells):
        command = next(find_commands(cell, "multicolumn|multirow", 3), None)
        if command is not None:
            start = command.end - 1 - len(command.arguments[2])
            cells[index] = f"{cell[:start]}{mark(HEADER_ROW)} {cell[start:]}"
            break
    return " & ".join(cells)


def _whole(environment: Environment, body: str) -> str:
    return rf"\begin{{{environment.name}}}{body}\end{{{environment.name}}}"


def _after_columns(environment: Environment) -> int:
    """Where the rows start, after the position and the column types."""
    _, at = read_option(environment.body, 0)
    group = read_group(environment.body, at)
    return group[1] if group else at


# Equations


def mark_subequations(text: str) -> str:
    """Pandoc drops `subequations`, and with it the letters of `(3a)` and `(3b)`."""

    def replace(environment: Environment) -> str:
        return f"\n\n{mark(SUBEQUATIONS)}{environment.body}{mark(SUBEQUATIONS_END)}\n\n"

    return replace_environments(text, SUBEQUATIONS, replace)


_COUNTER_COMMAND = re.compile(
    r"\\(?:(?:(?:setcounter|addtocounter)(?!\s*\{enumi)|numberwithin|counterwithin|counterwithout)(?![A-Za-z])\*?"
    r"|renewcommand\*?\s*(?=\{?\s*\\the[A-Za-z])|(?P<none>appendix|appendices)(?![A-Za-z]))"
)
_BARE_COMMAND = re.compile(r"\s*\\[A-Za-z]+")


def mark_counters(text: str) -> tuple[str, tuple[str, ...]]:
    """Mark the commands that change the numbering. Pandoc acts on some and returns others.

    Returns the text and the commands, in the order the marks number them.
    """
    commands: list[str] = []
    pieces: list[str] = []
    at = 0
    while (found := _COUNTER_COMMAND.search(text, at)) is not None:
        end = found.end() if found.group("none") else _after_arguments(text, found.end(), 2)
        if end is None:
            pieces.append(text[at : found.end()])
            at = found.end()
            continue
        commands.append(text[found.start() : end])
        pieces += [text[at : found.start()], mark(f"{COUNTER}{len(commands) - 1}")]
        at = end
    return "".join((*pieces, text[at:])), tuple(commands)


def _after_arguments(text: str, at: int, arguments: int) -> int | None:
    """Where a command's arguments end. One can be a bare command, as in `\\thefigure`."""
    for _ in range(arguments):
        group = read_group(text, at)
        bare = _BARE_COMMAND.match(text, at) if group is None else None
        if group is None and bare is None:
            return None
        at = group[1] if group is not None else bare.end()
    return at


# Front and back matter

_KEYWORDS = r"keywords?|Keywords|IEEEkeywords|kwd"


def drop_keywords(text: str) -> str:
    """They go in the metadata, which the book prints after the abstract."""
    text = replace_environments(text, _KEYWORDS, lambda _: "")
    return replace_commands(text, _KEYWORDS, 1, lambda _: "")


def split_authors(preamble: str) -> str:
    """NeurIPS papers separate authors with `\\And` and `\\AND`, which pandoc doesn't know."""
    return re.sub(r"\\(?:And|AND)(?![A-Za-z])", lambda _: r"\and", preamble)


def plain_acknowledgments(text: str) -> str:
    """Give an acknowledgments environment the heading it prints."""

    def replace(environment: Environment) -> str:
        _, at = read_option(environment.body, 0)
        return rf"\section*{{Acknowledgments}}{environment.body[at:]}"

    name = r"ack|acks|[aA]cknowledge?ments?"
    text = replace_environments(text, name, replace)
    return re.sub(
        r"\\(?:acknowledge?ments?|ack)(?![A-Za-z])\s*(?!\{)",
        lambda _: r"\section*{Acknowledgments} ",
        text,
    )


def drop_two_column_title(text: str) -> str:
    """`\\twocolumn[...]` holds a title block that spans both columns."""
    pieces: list[str] = []
    at = 0
    for found in re.finditer(r"\\twocolumn(?![A-Za-z])", text):
        option, end = read_option(text, found.end())
        pieces += [text[at : found.start()], option or ""]
        at = end
    return "".join((*pieces, text[at:]))


def place_bibliography(text: str, bbl: str | None) -> str:
    """Mark where the references go, and put the `.bbl` there if there is one.

    BibTeX's output is read entry by entry. Without it, the references come from the `.bib`
    files, and pandoc formats them.
    """
    entries = f"\n\n{bbl}\n\n" if bbl is not None else f"\n\n{mark(REFERENCES)}\n\n"
    placed = False

    def replace(_: Command) -> str:
        nonlocal placed
        first, placed = not placed, True
        return entries if first else ""

    text = replace_commands(text, "bibliography", 1, replace)
    text = replace_commands(text, "bibliographystyle|addbibresource", 1, lambda _: "")
    return re.sub(
        r"\\printbibliography(?![A-Za-z])(?:\s*\[[^\]]*\])?",
        lambda _: replace(Command("printbibliography", None, (), 0, 0)),
        text,
    )


_ITEM = re.compile(r"\\bibitem(?![A-Za-z])")


@dataclass(frozen=True, slots=True)
class BibItem:
    key: str
    label: str | None


def mark_bibitems(text: str) -> tuple[str, tuple[BibItem, ...]]:
    """Turn `thebibliography` into marked paragraphs, one per `\\bibitem`."""
    items: list[BibItem] = []

    def replace(environment: Environment) -> str:
        first = _ITEM.search(environment.body)
        if first is None:
            return ""
        pieces = [f"\n\n{mark(REFERENCES)}\n\n"]
        for part in _ITEM.split(environment.body[first.start() :])[1:]:
            label, at = read_option(part, 0)
            key = read_group(part, skip_space(part, at))
            if key is None:
                continue
            items.append(BibItem(key[0].strip(), label))
            # A blank line inside an entry would end its paragraph.
            entry = re.sub(r"\s*\\newblock(?![A-Za-z])\s*|\s*\n\s*", " ", part[key[1] :]).strip()
            pieces.append(f"{mark(f'{BIBITEM}{len(items) - 1}')} {entry}\n\n")
        pieces.append(f"{mark(REFERENCES_END)}\n\n")
        return "".join(pieces)

    return replace_environments(text, "thebibliography", replace), tuple(items)


# Everything together


@dataclass(frozen=True, slots=True)
class NormalBody:
    text: str
    items: tuple[BibItem, ...]
    """What each `bibitem` mark stands for."""
    counters: tuple[str, ...]
    """What each `counter` mark stands for."""


def normalize_body(
    body: str,
    macros: Sequence[Macro],
    bbl: str | None,
    definitions: str = "",
    *,
    chapters: bool = False,
) -> NormalBody:
    """Run every step on the body, in the order they depend on each other.

    `definitions` is the preamble, for the environments it defines.
    """
    body = place_bibliography(body, bbl)
    body, counters = mark_counters(body)
    body = drop_alignment(drop_keywords(body))
    body = expand_own_environments(expand_structure_macros(body, macros), definitions)
    body = rename_own_listings(body, definitions)
    body = expand_delimiters(plain_operators(body), definitions)
    body = drop_two_column_title(body)
    body = plain_front_commands(body)
    body = plain_algorithms(body)
    body = unwrap_boxes(body)
    body = plain_parts(plain_restatable(body), chapters=chapters)
    body = float_captions(body)
    body = plain_environments(body)
    body = mark_header_rows(plain_tables(body, definitions))
    body = plain_lists(spell_out_items(body, definitions))
    body = plain_captions(body)
    body = plain_floats(plain_subfigures(body))
    body = plain_acknowledgments(body)
    body, items = mark_bibitems(mark_subequations(body))
    return NormalBody(body, items, counters)


_UNTOUCHED = maths_pattern(
    rf"tikzcd|tikzpicture|pspicture|picture|forest|circuitikz|overpic|{DRAWING}"
)


def unwrap_commands(text: str, names: Collection[str]) -> str:
    """Replace commands nobody knows with their arguments, so that those are read as usual.

    Not in maths, where `\\text` and others do mean something, nor in drawings and listings.
    """
    if not names:
        return text
    pattern = "|".join(map(re.escape, names))
    pieces: list[str] = []
    at = 0
    for found in _UNTOUCHED.finditer(text):
        if re.fullmatch(r"\\[^A-Za-z]", found.group()):
            continue  # An escape. It only matters for what comes after it.
        pieces += [_unwrap(text[at : found.start()], pattern), found.group()]
        at = found.end()
    return "".join((*pieces, _unwrap(text[at:], pattern)))


def _unwrap(text: str, pattern: str) -> str:
    command = re.compile(rf"\\(?:{pattern})(?![A-Za-z@])\*?")
    pieces: list[str] = []
    at = 0
    while (found := command.search(text, at)) is not None:
        pieces.append(text[at : found.start()])
        _, at = read_option(text, found.end())
        while (group := read_group(text, at)) is not None:
            pieces.append(f"{_unwrap(group[0], pattern)} ")
            at = group[1]
        if pieces[-1].endswith(" ") and text[at : at + 1] in ".,;:)":
            pieces[-1] = pieces[-1].rstrip()
    return "".join((*pieces, text[at:]))


def unwrap_unknown(text: str, names: Collection[str]) -> str:
    """Drop the tags of environments nobody knows, so that their content is read as usual."""
    for name in names:
        text = unwrap_environment(text, name)
    return text
