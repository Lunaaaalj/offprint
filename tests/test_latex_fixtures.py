"""The two LaTeX fixtures, from the resolver's cache to a book that passes the gate (#11).

The expected numbers were read off the papers' PDFs, not from this adapter's output.
"""

import shutil
from pathlib import Path

import pytest
from recorded_cache import recorded_meta, store_source

from offprint.adapters.latex import LatexResult, convert_latex
from offprint.cleanup import plain_text
from offprint.ir import (
    Bold,
    Cite,
    Document,
    Equation,
    Figure,
    Heading,
    Paragraph,
    Reference,
    Run,
    Runs,
    Table,
    map_block_runs,
    validate,
)
from offprint.pipeline import Conversion, convert_to_epub
from offprint.sources import ArxivId

FIXTURES = Path(__file__).parent / "fixtures"
MATH = ArxivId("2611.07303")
STAT = ArxivId("2611.06376")
SOURCES = {
    MATH: FIXTURES / "arxiv-math-2611.07303" / "paper.tar.gz",
    STAT: FIXTURES / "arxiv-stat-2611.06376" / "paper.tar.gz",
}
RECORDINGS = {MATH: "arxiv-math-metadata", STAT: "arxiv-stat-metadata"}


@pytest.fixture(scope="module")
def math() -> LatexResult:
    return convert_latex(SOURCES[MATH])


@pytest.fixture(scope="module")
def stat() -> LatexResult:
    return convert_latex(SOURCES[STAT])


def of_type[T](doc: Document, kind: type[T]) -> list[T]:
    return [block for block in doc.blocks if isinstance(block, kind)]


def equation_numbers(doc: Document) -> list[str]:
    return [block.number for block in of_type(doc, Equation) if block.number]


def statements(doc: Document) -> list[str]:
    """The head of every theorem-like block."""
    return [
        plain_text(block.runs[0].runs).rstrip(".")
        for block in of_type(doc, Paragraph)
        if block.role == "statement" and isinstance(block.runs[0], Bold)
    ]


def headings(doc: Document) -> list[str]:
    return [
        " ".join(filter(None, (block.number, plain_text(block.runs))))
        for block in of_type(doc, Heading)
    ]


def test_both_are_valid_and_nothing_went_unmapped(math: LatexResult, stat: LatexResult) -> None:
    for result in (math, stat):
        assert validate(result.document) == []
        assert result.problems == ()


def test_every_numbered_equation_appears_once_with_its_latex(
    math: LatexResult, stat: LatexResult
) -> None:
    assert equation_numbers(math.document) == [
        "3.1", "3.2", "3.3", "4.1", "4.2", "5.1", "5.2", "5.3",
    ]  # fmt: skip
    assert equation_numbers(stat.document) == [
        *(str(number) for number in range(1, 10)),
        *(f"S{number}" for number in range(1, 6)),
    ]
    for result in (math, stat):
        assert all(equation.latex for equation in of_type(result.document, Equation))


def test_the_theorems_are_numbered_as_printed(math: LatexResult) -> None:
    assert statements(math.document) == [
        "Theorem 1.1",
        "Definition 2.1", "Definition 2.2", "Example 2.3", "Definition 2.4",
        "Definition 3.1", "Lemma 3.2", "Example 3.3", "Lemma 3.4", "Proposition 3.5",
        "Lemma 3.6", "Example 3.7",
        "Corollary 4.1", "Remark 4.2",
        "Corollary 5.1", "Remark 5.2", "Lemma 5.3", "Proposition 5.4", "Example 5.5",
        "Lemma 5.6", "Proposition 5.7",
        "Question 1", "Question 2", "Question 3", "Question 4",
    ]  # fmt: skip


def test_the_sections(math: LatexResult, stat: LatexResult) -> None:
    assert headings(math.document)[:5] == [
        "1 Introduction",
        "Formalization",
        "Acknowledgments",
        "2 Background",
        "3 Preliminary Lemmas",
    ]
    assert headings(stat.document)[-5:] == [
        "A.1 Clocks with age-dependent ring times",
        "A.2 Constant-rate clocks",
        "A.3 Exponential immaturity and general adult hazards",
        "B Numerical verification",
        "Notes",
    ]


def test_every_citation_and_reference_resolves(math: LatexResult, stat: LatexResult) -> None:
    for result, count in ((math, 18), (stat, 21)):
        entries = of_type(result.document, Reference)
        assert len(entries) == count
        cited: set[str] = set()

        def visit(runs: Runs, cited: set[str] = cited) -> None:
            for run in runs:
                if isinstance(run, Cite):
                    cited.add(run.target)
                elif hasattr(run, "runs"):
                    visit(run.runs)

        def text(run: Run) -> Runs:
            assert "??" not in plain_text((run,))
            return (run,)

        for block in of_type(result.document, Paragraph):
            visit(block.runs)
            map_block_runs(block, text)
        assert {entry.key for entry in entries} <= cited


def test_the_pdf_figures_and_the_table(stat: LatexResult) -> None:
    doc = stat.document

    figures = of_type(doc, Figure)
    assert [figure.number for figure in figures] == ["1", "2", "3", "S1"]
    assert all(plain_text(figure.caption) for figure in figures)
    assert {doc.assets[figure.asset].mime for figure in figures} == {"image/png"}
    [table] = of_type(doc, Table)
    assert table.number == "S1"
    assert [plain_text(cell) for cell in table.header] == [
        "Year", "Age", "Value", "Absolute difference", "Analytic bound",
    ]  # fmt: skip
    assert len(table.rows) == 18


def test_the_front_matter(math: LatexResult) -> None:
    meta = math.document.meta

    assert meta.title == "Gaps in the Most Frequent Sizes of Integer Sumsets"
    assert [author.name for author in meta.authors] == [
        "Saad A. Awan", "Steven J. Miller", "Linh Nguyen", "Steven Senger", "Elvis Wong",
    ]  # fmt: skip
    assert meta.abstract


def test_blocks_say_where_they_came_from(math: LatexResult) -> None:
    places = [place.note for place in math.document.provenance.values()]

    assert all(places)
    assert {place.rpartition(":")[0] for place in places} >= {
        "sections/introduction.tex",
        "sections/main-theorem.tex",
    }


# The books


@pytest.fixture(scope="module", params=[MATH, STAT], ids=str)
def book(
    chromium: None, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Conversion:
    """Converted by its arXiv id, as after `offprint resolve`."""
    target: ArxivId = request.param
    cache_dir = tmp_path_factory.mktemp("cache")
    store_source(cache_dir, recorded_meta(target, RECORDINGS[target]), target, SOURCES[target])
    outdir = tmp_path_factory.mktemp("book")
    return convert_to_epub(f"arxiv:{target}", outdir, cover=False, cache_dir=cache_dir)


def test_the_book_passes_the_gate_with_nothing_to_report(book: Conversion) -> None:
    assert book.report.verdict == "pass"
    assert [finding.message for finding in book.report.findings] == []


def test_the_book_has_the_words_of_the_source(book: Conversion) -> None:
    coverage = book.report.check("coverage.words")

    assert coverage.status == "pass"
    assert coverage.value is not None and coverage.value >= 0.995


def test_epubcheck_passes_where_it_is_installed(book: Conversion) -> None:
    expected = "skip" if shutil.which("epubcheck") is None else "pass"

    assert book.report.check("epubcheck").status == expected
