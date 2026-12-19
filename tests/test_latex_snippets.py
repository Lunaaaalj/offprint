"""Drawing what has no mapping: the one place that runs TeX, and only if it's there."""

import shutil

import pytest
from latex_support import paper

from offprint.adapters.latex import SnippetRenderer, convert_files
from offprint.adapters.latex.snippets import run_pdflatex, snippet_document
from offprint.ir import Figure

needs_tex = pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex isn't installed")
TIKZ = r"\begin{tikzpicture}\draw (0,0) rectangle (2,1);\end{tikzpicture}"


def test_the_fragment_gets_the_papers_preamble_and_a_page_of_its_size() -> None:
    document = snippet_document("\\documentclass{article}\\usepackage{tikz}", "X")

    assert document.startswith("\\documentclass{article}\\usepackage{tikz}")
    assert "tightpage" in document
    assert "\\begin{preview}\nX\n\\end{preview}" in document


def test_a_fragment_is_drawn_once() -> None:
    runs: list[str] = []
    renderer = SnippetRenderer({}, "", run=lambda document, _: runs.append(document) or "failed")

    assert [renderer.draw("X"), renderer.draw("X")] == ["failed", "failed"]
    assert len(runs) == 1


def test_without_tex_it_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)

    assert run_pdflatex("", {}) == "pdflatex isn't installed"


@needs_tex
def test_a_tikz_picture_becomes_a_figure() -> None:
    body = rf"\begin{{figure}}{TIKZ}\caption{{A box.}}\end{{figure}}"
    result = convert_files({"main.tex": paper(body, r"\usepackage{tikz}")})

    [figure] = [block for block in result.document.blocks if isinstance(block, Figure)]
    asset = result.document.assets[figure.asset]
    assert (figure.number, asset.mime) == ("1", "image/png")
    assert asset.width > 1.5 * asset.height
    assert [problem.code for problem in result.problems] == ["latex.fragment_drawn"]


@needs_tex
def test_texs_own_error_is_reported() -> None:
    document = snippet_document(r"\documentclass{article}", r"\nosuchmacro")

    assert run_pdflatex(document, {}) == "pdflatex failed: Undefined control sequence."


@needs_tex
def test_a_fragment_cant_run_commands_or_read_outside_its_folder(tmp_path) -> None:
    secret = tmp_path / "secret.tex"
    secret.write_text("SECRET")
    proof = tmp_path / "proof"
    commands = snippet_document(
        r"\documentclass{article}", rf"x\immediate\write18{{touch {proof}}}"
    )
    reading = snippet_document(r"\documentclass{article}", rf"\input{{{secret}}}")

    assert isinstance(run_pdflatex(commands, {}), bytes)
    assert not proof.exists()
    assert isinstance(run_pdflatex(reading, {}), str)
