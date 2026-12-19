"""The images of a paper: find the file `\\includegraphics` means, and make it a PNG or JPEG."""

import io
import re
import shutil
import subprocess
from collections.abc import Sequence

import pymupdf
from PIL import Image, UnidentifiedImageError

from offprint.adapters.latex.archive import Files
from offprint.adapters.latex.errors import LatexError
from offprint.adapters.latex.flatten import find_file
from offprint.ir import Asset

EXTENSIONS = (
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".eps",
    ".ps",
    ".gif",
    ".PDF",
    ".PNG",
    ".JPG",
    ".EPS",
)
# Wide enough for a 300 ppi screen held sideways, and no larger than a page image needs to be.
TARGET_WIDTH = 1600
MAX_ZOOM = 8.0
_GS_TIMEOUT = 60


class GraphicError(LatexError):
    """An image's file is there, but it can't be read."""


def graphics_folders(preamble: str) -> tuple[str, ...]:
    """The folders of `\\graphicspath{{figures/}{plots/}}`, after the main file's own."""
    found = re.search(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)\s*\}", preamble)
    folders = re.findall(r"\{([^{}]*)\}", found.group(1)) if found else []
    return ("", *(folder.strip() for folder in folders))


def find_graphic(files: Files, target: str, folders: Sequence[str]) -> str | None:
    """The path of an image inside the source."""
    target = target.strip().strip('"')
    for folder in folders:
        if (path := find_file(files, target, folder, EXTENSIONS)) is not None:
            return path
    return None


def load_graphic(files: Files, path: str, page: int = 1) -> Asset:
    """Read an image, drawing it if it's a PDF or PostScript."""
    data = files[path]
    if data.startswith(b"%PDF"):
        return draw_pdf(data, path, page)
    if data.startswith((b"%!", b"\xc5\xd0\xd3\xc6")):
        return draw_pdf(_postscript_to_pdf(data, path), path)
    try:
        with Image.open(io.BytesIO(data)) as image:
            mime = Image.MIME.get(image.format or "", "application/octet-stream")
            return Asset(id=path, mime=mime, bytes=data, width=image.width, height=image.height)
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
    ) as error:
        raise GraphicError(f"latex.graphic_unreadable: {path} isn't an image: {error}") from error


def draw_pdf(data: bytes, name: str, page: int = 1) -> Asset:
    """Draw one page of a PDF as a PNG."""
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            shown = document[min(page, len(document)) - 1]
            zoom = min(TARGET_WIDTH / max(shown.rect.width, 1), MAX_ZOOM)
            pixels = shown.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            png = pixels.tobytes("png")
    except (RuntimeError, ValueError, IndexError) as error:
        raise GraphicError(f"latex.graphic_unreadable: can't draw {name}: {error}") from error
    identifier = name if page == 1 else f"{name}#{page}"
    return Asset(
        id=identifier, mime="image/png", bytes=png, width=pixels.width, height=pixels.height
    )


def _postscript_to_pdf(data: bytes, name: str) -> bytes:
    """Old papers have EPS figures. Ghostscript is optional, so without it this says so."""
    ghostscript = shutil.which("gs")
    if ghostscript is None:
        message = f"{name} is PostScript. Install Ghostscript (`gs`) to convert it"
        raise GraphicError(f"latex.graphic_unreadable: {message}")
    command = [ghostscript, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop"]
    command += ["-sDEVICE=pdfwrite", "-sOutputFile=-", "-"]
    try:
        result = subprocess.run(command, input=data, capture_output=True, timeout=_GS_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GraphicError(f"latex.graphic_unreadable: Ghostscript failed on {name}") from error
    if not result.stdout.startswith(b"%PDF"):
        raise GraphicError(f"latex.graphic_unreadable: Ghostscript can't read {name}")
    return result.stdout
