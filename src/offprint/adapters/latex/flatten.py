"""One text from the files of a source: comments out, `\\input` files in. Pure."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from offprint.adapters.latex.archive import Files, clean_path, decode
from offprint.adapters.latex.conditionals import resolve_conditionals
from offprint.adapters.latex.errors import LatexError
from offprint.adapters.latex.tex import find_commands, read_group, skip_space

_VERBATIM = r"verbatim\*?|Verbatim|lstlisting|minted|alltt"
# What can hold a `%` that isn't a comment comes first, so it is skipped whole.
_COMMENTS = re.compile(
    rf"""
      (?P<keep>
          \\begin\{{(?P<env>{_VERBATIM})\}}.*?\\end\{{(?P=env)\}}
        | \\verb\*?(?P<bar>[^\sA-Za-z*]).*?(?P=bar)
        | \\(?:url|path)\s*\{{[^{{}}\n]*\}}
        | \\href\s*\{{[^{{}}\n]*\}}
        | \\.
      )
    | %[^\n]*(?P<end>\n(?=[ \t]*\n))  # before a blank line, which must still end the paragraph
    | %[^\n]*(?:\n[ \t]*)?
    """,
    re.VERBOSE | re.DOTALL,
)
_HIDDEN = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}", re.DOTALL)
_INCLUDE = re.compile(
    r"\\(?:(?P<plain>input|include|subfile|subfileinclude)|(?P<from>(?:sub)?import))(?![A-Za-z@])\s*"
)
_BARE_NAME = re.compile(r"[^\s{}\\]+")
_BEGIN = re.compile(r"\\begin\s*\{document\}")
_END = re.compile(r"\\end\s*\{document\}")
_MAX_DEPTH = 20
MAX_TEXT = 20_000_000
_STYLES = "usepackage|RequirePackage|documentclass|LoadClass"


_OWN_LISTING = re.compile(r"\\lstnewenvironment\s*\{(\w+)\}")


def own_listings(files: Files) -> str:
    """The names of the paper's own code environments, as a pattern. A `%` in one is code."""
    texts = (decode(data) for name, data in files.items() if name.endswith((".tex", ".sty")))
    return "|".join(sorted({name for text in texts for name in _OWN_LISTING.findall(text)}))


def strip_comments(text: str, listings: str = "") -> str:
    """Take out comments. Code listings and URLs keep their `%`.

    `listings` has the names of the paper's own, from `own_listings`.
    """
    if listings:
        own = re.compile(rf"\\begin\{{(?P<own>{listings})\}}.*?\\end\{{(?P=own)\}}", re.DOTALL)
        pieces: list[str] = []
        at = 0
        for found in own.finditer(text):
            pieces += [strip_comments(text[at : found.start()]), found.group()]
            at = found.end()
        return "".join((*pieces, strip_comments(text[at:])))

    def replace(found: re.Match[str]) -> str:
        return found.group("keep") or found.group("end") or ""

    return _HIDDEN.sub("", _COMMENTS.sub(replace, text))


@dataclass(frozen=True, slots=True)
class FlatSource:
    """A paper as one text, split where the document begins."""

    preamble: str
    body: str
    missing: tuple[str, ...] = ()
    """Files the body asks for that aren't in the source."""
    files: tuple[str, ...] = ()
    """The files read, in the order they first appear."""


@dataclass
class _Reader:
    files: Files
    read: dict[str, None] = field(default_factory=dict)
    listings: str = ""
    switches: dict[str, bool | None] = field(default_factory=dict)
    """The values of the paper's `\\newif` conditions so far."""
    open: list[str] = field(default_factory=list)
    """The files being read, to stop one that includes itself."""
    size: int = 0
    missing: dict[str, None] = field(default_factory=dict)

    def expand(self, name: str, folder: str, depth: int) -> str:
        self.read[name] = None
        text = _document_body(strip_comments(decode(self.files[name]), self.listings))
        self.size += len(text)
        if self.size > MAX_TEXT:
            raise LatexError(f"the source expands to more than {MAX_TEXT} characters")
        self.open.append(name)
        expanded = self.expand_text(text, folder, depth)
        self.open.pop()
        return expanded

    def expand_text(self, text: str, folder: str, depth: int) -> str:
        # Before the includes, so that a file only a hidden branch asks for isn't missed.
        text = resolve_conditionals(text, self.switches)
        pieces: list[str] = []
        at = 0
        while (found := _INCLUDE.search(text, at)) is not None:
            target, end = self._target(text, found, folder)
            pieces.append(text[at : found.start()])
            if target is None:
                pieces.append(text[found.start() : end])
            else:
                wanted, inner = target
                path = self._find(wanted, inner, folder)
                if path is None or path in self.open or depth >= _MAX_DEPTH:
                    self.missing[wanted] = None
                else:
                    # `\include` starts a page, so its text never joins the paragraph before.
                    gap = "\n\n" if found.group("plain") in ("include", "subfile") else ""
                    pieces += [gap, self.expand(path, inner, depth + 1), gap]
            at = end
        return "".join((*pieces, text[at:]))

    @staticmethod
    def _target(text: str, found: re.Match[str], folder: str) -> tuple[tuple[str, str] | None, int]:
        """The file a command asks for, and the folder the files inside it are relative to."""
        first = read_group(text, found.end())
        if found.group("from"):
            second = read_group(text, first[1]) if first else None
            if first is None or second is None:
                return None, found.end()
            inner = clean_path(first[0].strip(), folder if "sub" in found.group() else "") or ""
            return (second[0].strip(), inner), second[1]
        if first is not None:
            return (first[0].strip().strip('"'), folder), first[1]
        bare = _BARE_NAME.match(text, skip_space(text, found.end()))
        if bare is None or found.group("plain") != "input":
            return None, found.end()
        return (bare.group(), folder), bare.end()

    def _find(self, name: str, inner: str, folder: str) -> str | None:
        for base in dict.fromkeys((inner, folder, "")):
            if (path := find_file(self.files, name, base, (".tex", ".ltx"))) is not None:
                return path
        return None


def find_file(files: Files, name: str, folder: str, extensions: tuple[str, ...]) -> str | None:
    """Find a file the way TeX does: as it is named, or with one of `extensions`."""
    path = clean_path(name.strip(), folder)
    if path is None:
        return None
    return next((path + end for end in (*extensions, "") if path + end in files), None)


def _document_body(text: str) -> str:
    """A `subfile` is a whole document. Only what's between its `document` tags counts."""
    begin = _BEGIN.search(text)
    if begin is None:
        return text
    end = _END.search(text, begin.end())
    return text[begin.end() : end.start() if end else len(text)]


def flatten(files: Files, main: str) -> FlatSource:
    """Read `main` and everything it includes.

    A preamble mostly includes TeX's own files, so only what the body can't find is reported.
    """
    listings = own_listings(files)
    text = strip_comments(decode(files[main]), listings)
    begin = _BEGIN.search(text)
    if begin is None:
        raise LatexError(f"{main} has no \\begin{{document}}")
    folder = main.rpartition("/")[0]
    head = _Reader(files, listings=listings)
    preamble = head.expand_text(text[: begin.start()], folder, depth=0)
    reader = _Reader(
        files, {main: None, **head.read}, listings=listings, switches=dict(head.switches)
    )
    reader.open.append(main)
    body = reader.expand_text(_document_body(text), folder, depth=0)
    # Once more on the whole: a switch set in one file can decide a condition in another.
    switches: dict[str, bool | None] = dict(head.switches)
    preamble = resolve_conditionals(preamble, switches)
    body = resolve_conditionals(body, {**reader.switches, **switches})
    return FlatSource(preamble, body, tuple(reader.missing), tuple(reader.read))


def local_styles(files: Mapping[str, bytes], preamble: str) -> str:
    """The text of the class and packages that came with the paper, comments out."""
    texts: dict[str, str] = {}
    pending = [preamble]
    while pending:
        for command in find_commands(pending.pop(0), _STYLES, 1):
            extension = ".cls" if "lass" in command.name else ".sty"
            for name in command.arguments[0].split(","):
                path = find_file(files, name, "", (extension,))
                if path is not None and path.endswith(extension) and path not in texts:
                    texts[path] = strip_comments(decode(files[path]))
                    pending.append(texts[path])
    return "\n".join(texts.values())
