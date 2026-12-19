"""Read an arXiv source into memory: a tarball, or one gzipped or plain `.tex` file.

Nothing is extracted to disk, so a member's name can't write outside a folder, and links are never
followed. The sizes are limited, because an archive is untrusted and compresses well.
"""

import gzip
import io
import json
import re
import tarfile
import zlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from offprint.adapters.latex.errors import LatexError

MAX_BYTES = 400_000_000
MAX_FILES = 5_000
_SINGLE_FILE = "main.tex"
_README = "00README.json"
_DOCUMENT_CLASS = re.compile(r"^[^%\n]*\\document(?:class|style)\b", re.MULTILINE)
_BEGIN_DOCUMENT = re.compile(r"^[^%\n]*\\begin\s*\{document\}", re.MULTILINE)
_USUAL_NAMES = ("main", "ms", "paper", "article", "manuscript")

type Files = Mapping[str, bytes]


def read_archive(path: Path) -> Files:
    """The files of a source, by their path inside it."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise LatexError(f"can't read {path}: {error}") from error
    return unpack(data, path.name)


def unpack(data: bytes, name: str = "the source") -> Files:
    """Unpack a source held in memory. Pure."""
    if data.startswith(b"%PDF"):
        raise LatexError(f"{name} is a PDF: arXiv has no TeX source for this paper")
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            return _members(archive, name)
    except tarfile.ReadError:
        pass
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        raise LatexError(f"{name} is a damaged archive: {error}") from error
    if data.startswith(b"\x1f\x8b"):
        data = _gunzip(data, name)
    if not _DOCUMENT_CLASS.search(decode(data)):
        raise LatexError(f"{name} is neither a tar archive nor a LaTeX file")
    return {_SINGLE_FILE: data}


def _members(archive: tarfile.TarFile, name: str) -> Files:
    files: dict[str, bytes] = {}
    total = 0
    for member in archive:
        if not member.isfile():
            continue
        path = clean_path(member.name)
        if path is None:
            continue
        total += member.size
        if total > MAX_BYTES or len(files) >= MAX_FILES:
            raise LatexError(f"{name} unpacks to more than {MAX_BYTES} bytes or {MAX_FILES} files")
        content = archive.extractfile(member)
        files[path] = content.read() if content is not None else b""
    if not files:
        raise LatexError(f"{name} holds no files")
    return files


def _gunzip(data: bytes, name: str) -> bytes:
    try:
        with gzip.open(io.BytesIO(data)) as stream:
            plain = stream.read(MAX_BYTES + 1)
    except (OSError, EOFError, zlib.error) as error:
        raise LatexError(f"{name} is damaged: {error}") from error
    if len(plain) > MAX_BYTES:
        raise LatexError(f"{name} unpacks to more than {MAX_BYTES} bytes")
    return plain


def clean_path(name: str, folder: str = "") -> str | None:
    """A path inside the archive, with `.` and `..` resolved. `None` if it leaves it. Pure."""
    parts: list[str] = []
    for part in (*PurePosixPath(folder).parts, *PurePosixPath(name).parts):
        if part == "/":
            return None
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts) or None


def decode(data: bytes) -> str:
    """Text of a `.tex` file, with one kind of line end. Old papers are Latin-1."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def find_main(files: Files) -> str:
    """The file to typeset: the one arXiv's manifest names, or the likeliest whole document."""
    if (named := _toplevel(files)) is not None:
        return named
    documents = []
    for name, data in files.items():
        if name.lower().endswith((".tex", ".ltx", ".latex")):
            text = decode(data)
            if _DOCUMENT_CLASS.search(text) and _BEGIN_DOCUMENT.search(text):
                documents.append(name)
    if not documents:
        raise LatexError(r"no file in the source has both \documentclass and \begin{document}")

    def rank(name: str) -> tuple[int, bool, int, str]:
        usual = PurePosixPath(name).stem.lower() in _USUAL_NAMES
        return name.count("/"), not usual, -len(files[name]), name

    return min(documents, key=rank)


def _toplevel(files: Files) -> str | None:
    """The main file in arXiv's `00README.json`, if there is one and it exists."""
    try:
        sources = json.loads(files[_README])["sources"]
        found = [item["filename"] for item in sources if item.get("usage") == "toplevel"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    texts = [name for name in found if name in files and name.lower().endswith((".tex", ".ltx"))]
    return texts[0] if texts else None
