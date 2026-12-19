"""Title, authors and keywords from what pandoc read of the front matter. Pure.

Every class has its own way to write authors, and a wrong name is worse than none, because the
registry has them. So only names that look like names are kept, all of them or nothing.
"""

import re
from collections.abc import Iterable, Sequence

from offprint.adapters.latex.pandoc import Node
from offprint.adapters.latex.plain import compose, plain_tex
from offprint.adapters.latex.tex import find_commands, find_environments
from offprint.ir import Author

_NAME = re.compile(r"[^\W\d_][^\d_@:;()\[\]{}/\\,$]*")
_MARKS = " *∗†‡§¶‖,;\N{NO-BREAK SPACE}"
_SEPARATOR = re.compile(r"\s*(?:,|;|\\and|\\quad|\\qquad|\band\b|&)\s*")
_AUTHOR_BLOCKS = r"(?:IEEE)?authorblockN"
_KEYWORDS = r"keywords?|Keywords|IEEEkeywords|kwd"


def node_text(nodes: Iterable[Node]) -> str:
    """The words of inline nodes, without notes, marks, maths or raw commands."""
    words: list[str] = []
    for node in nodes:
        kind, content = node["t"], node.get("c")
        if kind == "Str":
            words.append(content)
        elif kind in ("Space", "SoftBreak"):
            words.append(" ")
        elif kind == "LineBreak":
            words.append("\n")
        elif kind in ("Emph", "Strong", "SmallCaps", "Underline"):
            words.append(node_text(content))
        elif kind in ("Span", "Quoted", "Link"):
            words.append(node_text(content[1]))
        elif kind in ("Para", "Plain"):
            words.append(node_text(content) + "\n")
    return compose("".join(words))


def title_parts(meta: Node) -> tuple[list[Node], list[list[Node]]]:
    """The title's inlines and the notes attached to it."""
    inlines = meta.get("title", {}).get("c", [])
    if meta.get("title", {}).get("t") != "MetaInlines":
        return [], []
    notes = [node["c"] for node in inlines if node["t"] == "Note"]
    return [node for node in inlines if node["t"] != "Note"], notes


def _author_groups(meta: Node) -> list[list[Node]]:
    value = meta.get("author", {})
    items = value.get("c", []) if value.get("t") == "MetaList" else [value]
    groups = []
    for item in items:
        content = item.get("c", [])
        groups.append(content if isinstance(content, list) else [])
    return groups


def author_notes(meta: Node) -> list[list[Node]]:
    return [
        node["c"] for group in _author_groups(meta) for node in group if node.get("t") == "Note"
    ]


def read_authors(meta: Node) -> tuple[Author, ...]:
    """The authors, or none if any entry doesn't read as names."""
    authors: list[Author] = []
    for group in _author_groups(meta):
        lines = [line.strip() for line in node_text(group).split("\n") if line.strip()]
        if not lines:
            continue
        names = [name.strip(_MARKS) for name in _SEPARATOR.split(lines[0])]
        names = [name for name in names if name]
        if not names or not all(map(_is_name, names)):
            return ()
        places = tuple(line for line in lines[1:] if "@" not in line)
        own = (", ".join(places),) if places and len(names) == 1 else ()
        authors += [Author(name=name, affiliations=own) for name in names]
    return tuple(authors)


def read_author_blocks(preamble: str) -> tuple[Author, ...]:
    """Authors of classes that give each a command of their own, such as IEEE's."""
    found = find_commands(preamble, _AUTHOR_BLOCKS, 1)
    lines = [plain_tex(command.arguments[0].split(r"\\")[0]) for command in found]
    names = [name.strip(_MARKS) for line in lines for name in _SEPARATOR.split(line)]
    names = [name for name in names if name]
    return tuple(Author(name=name) for name in names) if all(map(_is_name, names)) else ()


def _is_name(text: str) -> bool:
    words = text.split()
    return 2 <= len(words) <= 6 and _NAME.fullmatch(text) is not None and words[0][0].isupper()


def read_keywords(source: str) -> tuple[str, ...]:
    """The keywords of a command or an environment, in the preamble or the body."""
    texts = [command.arguments[0] for command in find_commands(source, _KEYWORDS, 1)]
    texts += [environment.body for environment in find_environments(source, _KEYWORDS)]
    if not texts:
        return ()
    parts: Sequence[str] = re.split(r"\\and(?![A-Za-z])|\\sep(?![A-Za-z])|[,;\n]|\\\\", texts[0])
    words = (plain_tex(part.replace("$", "")).strip(" .") for part in parts)
    return tuple(dict.fromkeys(word for word in words if word))
