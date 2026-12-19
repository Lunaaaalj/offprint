"""Helpers for the LaTeX adapter's tests: a paper from a few lines, and what came out of it."""

from offprint.adapters.latex import LatexResult, SnippetRenderer, convert_files
from offprint.cleanup import plain_text
from offprint.ir import Document, Figure, ListItem, Paragraph, Reference, Table

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108000000003a7e9b550000"
    "000a49444154789c636000000002000148afa4710000000049454e44ae426082"
)
"""One grey pixel."""


def paper(body: str, preamble: str = "", document_class: str = "article") -> bytes:
    return (
        f"\\documentclass{{{document_class}}}\n{preamble}\n"
        f"\\begin{{document}}\n{body}\n\\end{{document}}\n"
    ).encode()


def convert(
    body: str, preamble: str = "", document_class: str = "article", **files: bytes
) -> LatexResult:
    """Convert a small paper. `files` are extra ones, with `__` for a dot. TeX never runs."""
    named = {name.replace("__", "."): data for name, data in files.items()}
    everything = {"main.tex": paper(body, preamble, document_class), **named}
    renderer = SnippetRenderer(everything, preamble, run=lambda *_: "no TeX in this test")
    return convert_files(everything, renderer)


def of_type[T](doc: Document, kind: type[T]) -> list[T]:
    return [block for block in doc.blocks if isinstance(block, kind)]


def texts(doc: Document, role: str | None = None) -> list[str]:
    """The text of every paragraph, or of those with a role."""
    paragraphs = of_type(doc, Paragraph)
    return [plain_text(p.runs) for p in paragraphs if role is None or p.role == role]


def items(doc: Document) -> list[str]:
    return [plain_text(item.runs) for item in of_type(doc, ListItem)]


def references(doc: Document) -> list[str]:
    return [plain_text(reference.runs) for reference in of_type(doc, Reference)]


def numbers(doc: Document, kind: type[Figure | Table]) -> list[str]:
    return [block.number for block in of_type(doc, kind)]


def codes(result: LatexResult) -> list[str]:
    return [problem.code for problem in result.problems]
