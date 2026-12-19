"""Draw a fragment of LaTeX that has no mapping, such as a TikZ picture, as an image.

This is the only place that runs TeX, and only if it's installed: a paper without such fragments
never needs it. The fragment is set with the paper's own preamble. TeX can run commands and read
files, so shell escape is off and `openin_any=p` keeps it inside the folder it runs in, which holds
only the paper's own files, and TeX's own.
"""

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from offprint.adapters.latex.archive import Files
from offprint.adapters.latex.graphics import GraphicError, draw_pdf
from offprint.adapters.latex.normalize import read_macros
from offprint.adapters.latex.tex import read_group, skip_space
from offprint.ir import Asset

TIMEOUT = 60
_JOB = "offprint-fragment"
_ERROR = re.compile(r"^! (.+)$", re.MULTILINE)
# What the paper's own class would do with page size, headers and columns has no place here.
_PAGE = r"""
\usepackage[active,tightpage]{preview}
\setlength{\PreviewBorder}{3pt}
\pagestyle{empty}
"""
_PASSED = ("PATH", "HOME", "SystemRoot", "TEMP", "TMP")

type RunTex = Callable[[str, Files], bytes | str]
"""Typesets a document. Returns the PDF, or why there is none."""


@dataclass
class SnippetRenderer:
    files: Files
    preamble: str
    """The paper's, as it is in the source."""
    run: RunTex | None = None
    _drawn: dict[str, Asset | str] = field(default_factory=dict)

    def draw(self, code: str) -> Asset | str:
        """The image of a fragment, or why it couldn't be drawn."""
        if code not in self._drawn:
            self._drawn[code] = self._draw(code)
        return self._drawn[code]

    def _draw(self, code: str) -> Asset | str:
        document = snippet_document(self.preamble, code)
        try:
            result = (self.run or run_pdflatex)(document, self.files)
        except (OSError, ValueError) as error:
            # Names a tar can hold and a disk can't: `a` beside `a/b`, or one far too long.
            return f"can't set up the files for pdflatex: {error}"
        if isinstance(result, str):
            return result
        name = f"fragment-{sha256(document.encode()).hexdigest()[:16]}"
        try:
            return draw_pdf(result, name)
        except GraphicError as error:
            return str(error)


_SETUP = re.compile(
    r"\\(?:tikzset|pgfplotsset|usetikzlibrary|usepgfplotslibrary|tikzstyle|definecolor|colorlet)"
    r"(?![A-Za-z])"
)


def drawing_setup(body: str) -> str:
    """What the body defines for its drawings, which also need it on a page of their own. Pure."""
    found = [macro.source for macro in read_macros(body)]
    for command in _SETUP.finditer(body):
        end = command.end()
        while (group := read_group(body, end) or read_group(body, end, "[", "]")) is not None:
            end = group[1]
            if body.startswith("=", skip_space(body, end)):
                end = skip_space(body, end) + 1
        found.append(body[command.start() : end])
    return "\n" + "\n".join(found) + "\n" if found else ""


def snippet_document(preamble: str, code: str) -> str:
    """A document that holds only `code`, on a page cut to its size. Pure."""
    return (
        f"{preamble}{_PAGE}\\begin{{document}}\n\\begin{{preview}}\n"
        f"{code.strip()}\n\\end{{preview}}\n\\end{{document}}\n"
    )


def run_pdflatex(document: str, files: Files) -> bytes | str:
    binary = shutil.which("pdflatex")
    if binary is None:
        return "pdflatex isn't installed"
    environment = {key: os.environ[key] for key in _PASSED if key in os.environ}
    environment |= {"openin_any": "p", "openout_any": "p", "shell_escape": "f"}
    command = [binary, "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error"]
    with tempfile.TemporaryDirectory(prefix="offprint-tex-") as name:
        folder = Path(name).resolve()
        for path, data in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (folder / f"{_JOB}.tex").write_text(document, encoding="utf-8")
        try:
            result = subprocess.run(
                [*command, f"{_JOB}.tex"],
                cwd=folder,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return f"pdflatex didn't finish in {TIMEOUT} seconds"
        except OSError as error:
            return f"pdflatex didn't start: {error}"
        output = folder / f"{_JOB}.pdf"
        if result.returncode == 0 and output.is_file():
            return output.read_bytes()
    log = result.stdout.decode("utf-8", "replace")
    found = _ERROR.search(log)
    return f"pdflatex failed: {found.group(1)}" if found else "pdflatex made no PDF"
