"""Run pandoc's LaTeX reader and return its syntax tree.

The binary comes with the `pypandoc-binary` wheel, so its version is pinned in `uv.lock` and the
same paper converts the same way everywhere. A pandoc on PATH is never used. `--sandbox` keeps it
from opening any file but the ones named here, whatever the paper asks for.
"""

import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

from offprint.adapters.latex.errors import LatexError

TIMEOUT = 120
_MAX_UNCLOSED = 8
"""Pandoc tries every way to read open braces, and each one doubles its time."""
type Node = dict[str, Any]
"""`{"t": type, "c": content}`, as in pandoc's JSON."""


class BibliographyError(LatexError):
    """Pandoc can't read the paper's `.bib`. The rest of the paper may be fine."""


def read_latex(source: str, bibliography: Sequence[str] = (), timeout: float = TIMEOUT) -> Node:
    """Parse a document. With `bibliography`, the text of `.bib` files, citations are resolved."""
    if _unclosed(source) > _MAX_UNCLOSED:
        raise LatexError("pandoc can't read the source: its braces don't close")
    if not bibliography:
        return _run(source, [], timeout)
    with tempfile.TemporaryDirectory(prefix="offprint-bib-") as folder:
        path = Path(folder) / "references.bib"
        path.write_text("\n\n".join(bibliography), encoding="utf-8")
        try:
            return _run(source, ["--citeproc", "--bibliography", str(path)], timeout)
        except LatexError as error:
            # Without the bibliography the same source may parse, so the caller can try.
            raise BibliographyError(str(error)) from error


def _unclosed(source: str) -> int:
    """How many braces are still open at the end."""
    # An escape goes as a pair, or the brace in `\\\\}` would look like `\\}`.
    braces = re.findall(r"\\.|[{}]", source, re.DOTALL)
    return braces.count("{") - braces.count("}")


def _run(source: str, options: list[str], timeout: float) -> Node:
    name = "pandoc.exe" if sys.platform == "win32" else "pandoc"
    command = ["--sandbox", "--from", "latex+raw_tex", "--to", "json", *options]
    try:
        with as_file(files("pypandoc") / "files" / name) as binary:
            result = subprocess.run(
                [str(binary), *command],
                input=source.encode("utf-8", "replace"),
                capture_output=True,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired:
        raise LatexError(f"pandoc didn't finish in {timeout:.0f} seconds") from None
    except (OSError, ModuleNotFoundError) as error:
        raise LatexError(f"pandoc isn't available: {error}") from error
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise LatexError(f"pandoc can't read the source: {message}")
    return json.loads(result.stdout)
