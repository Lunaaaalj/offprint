"""Rows from baselines in tables ruled like booktabs (#36), on the smallest bands that show them.

Detection splits rows at ruled lines only. A booktabs table has a rule above and below the header
and around groups of rows, so each group comes out as one detected row, a "band", with several
lines in every cell. The geometry here imitates the NeurIPS fixture: 10 pt text on an 11 pt pitch,
7 pt exponents raised about 3 points.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from offprint.adapters.pdf import PdfResult, read_pdf
from offprint.adapters.pdf.assemble import TableElement, page_elements
from offprint.adapters.pdf.extract import open_pdf, read_pages
from offprint.adapters.pdf.tables import (
    clean_table,
    merged_row_problems,
    merged_rows,
    table_options,
    trim_detections,
)
from offprint.cleanup import (
    TableOptions,
    cell_text,
    fit_to_lines,
    header_from_bands,
    plain_text,
    split_rows_at_baselines,
)
from offprint.cleanup.table_rows import band_lines, split_band
from offprint.extraction import ExtractedTable, Line, Span, TableCell, TextBlock
from offprint.ir import Document, Table
from offprint.profiles import Profile, load_profile

NEURIPS = load_profile("neurips")
FRONTIERS = load_profile("frontiers")
FONT = "NimbusRomNo9L-Regu"
LINES = {"line_tolerance": 4.0, "script_ratio": 0.88}
OPTIONS = TableOptions(line_tolerance=4.0)
COLUMNS = ((100.0, 180.0), (180.0, 260.0), (260.0, 340.0))
PDF = Path(__file__).parent / "fixtures" / "neurips-2026-2611.09197" / "paper.pdf"

type Row = tuple[TableCell | None, ...]


def span(text: str, x0: float, y: float, *, size: float = 10.0, width: float = 0.0) -> Span:
    """A span centred on `y`, as wide as its text at about half the size per character."""
    x1 = x0 + (width or len(text) * size / 2)
    return Span(text=text, bbox=(x0, y - size / 2, x1, y + size / 2), page=1, font=FONT, size=size)


def band(top: float, bottom: float, *spans: Span, columns=COLUMNS) -> Row:
    """A detected row: one cell per column, holding the spans centred in it."""

    def inside(box: tuple[float, float], item: Span) -> bool:
        middle = (item.bbox[0] + item.bbox[2]) / 2
        return box[0] <= middle <= box[1]

    return tuple(
        TableCell(
            spans=tuple(item for item in spans if inside(box, item)),
            bbox=(box[0], top, box[1], bottom),
        )
        for box in columns
    )


def at(column: int, text: str, y: float, **options: float) -> Span:
    """A span set at the left of a column, a few points in."""
    return span(text, COLUMNS[column][0] + 4, y, **options)


def texts(rows: tuple[Row, ...]) -> list[list[str]]:
    return [[cell_text(cell, OPTIONS) for cell in row] for row in rows]


def table_of(*rows: Row) -> ExtractedTable:
    return ExtractedTable(rows=rows, bbox=(100, 90, 340, 200), page=1)


# split_band


def test_a_band_of_three_lines_becomes_three_rows() -> None:
    row = band(
        90,
        125,
        *(at(0, label, y) for label, y in (("Base", 100), ("Big", 111), ("Huge", 122))),
        *(at(1, value, y) for value, y in (("24.6", 100), ("25.1", 111), ("26.0", 122))),
    )

    assert texts(split_band(row, **LINES)) == [
        ["Base", "24.6", ""],
        ["Big", "25.1", ""],
        ["Huge", "26.0", ""],
    ]


def test_a_sparse_column_keeps_its_value_on_its_own_row() -> None:
    row = band(
        90,
        125,
        at(0, "Base", 100),
        at(0, "Big", 111),
        at(0, "Huge", 122),
        at(1, "24.6", 100),
        at(1, "25.1", 111),
        at(1, "26.0", 122),
        at(2, "2.3", 111),
    )

    assert texts(split_band(row, **LINES))[1] == ["Big", "25.1", "2.3"]
    assert [row[2] for row in texts(split_band(row, **LINES))] == ["", "2.3", ""]


def test_an_empty_first_cell_still_makes_a_row() -> None:
    # The group label is only on the group's first row; the second row is not a wrapped line.
    row = band(90, 114, at(0, "Large Map", 100), at(1, "0.607", 100), at(1, "0.608", 111))

    assert texts(split_band(row, **LINES)) == [["Large Map", "0.607", ""], ["", "0.608", ""]]


def test_rows_cut_the_band_halfway_between_lines() -> None:
    row = band(90, 125, at(0, "A", 100), at(1, "1", 100), at(0, "B", 111), at(1, "2", 111))

    tops = [row[0].bbox[1] for row in split_band(row, **LINES)]
    bottoms = [row[0].bbox[3] for row in split_band(row, **LINES)]

    assert (tops, bottoms) == ([90, 105.5], [105.5, 125])


def test_a_band_of_one_line_is_left_alone() -> None:
    row = band(90, 110, at(0, "Base", 100), at(1, "24.6", 100))

    assert split_band(row, **LINES) == (row,)


def test_an_exponent_stays_on_its_row_and_in_its_cell() -> None:
    # "10⁻⁴": the exponent is smaller and its centre sits about 3 points above the line's.
    row = band(
        90,
        125,
        at(0, "Learning rate", 100),
        span("10", 184, 100),
        span("−4", 194, 97.2, size=7),
        at(0, "Discount", 111),
        at(1, "0.995", 111),
    )

    rows = split_band(row, **LINES)

    assert texts(rows) == [["Learning rate", "10−4", ""], ["Discount", "0.995", ""]]


def test_an_exponent_spilling_into_the_next_column_goes_back_to_its_base() -> None:
    base = span("10", 250, 100, width=9)
    exponent = span("−4", 259.5, 97.2, size=7, width=6)
    row = band(90, 125, at(0, "Rate", 100), base, exponent, at(0, "Clip", 111), at(1, "0.2", 111))

    assert exponent in row[2].spans
    assert texts(split_band(row, **LINES))[0] == ["Rate", "10−4", ""]


def test_an_exponent_on_its_own_does_not_make_a_row() -> None:
    # Measured over the whole band, exponents never start a line of their own.
    row = band(90, 125, at(1, "10", 100), span("−4", 194, 97.2, size=7), at(1, "8", 111))

    assert band_lines(row, **LINES) == [100.0, 111.0]


def test_a_label_between_two_rows_joins_the_first_of_its_group() -> None:
    # Table 3 of the Transformer paper: "(A)" is centred on the group of rows it names.
    row = band(90, 125, at(0, "(A)", 105.5), at(1, "1", 100), at(1, "4", 111), at(2, "512", 100))

    assert texts(split_band(row, **LINES)) == [["(A)", "1", "512"], ["", "4", ""]]


def test_the_second_line_of_a_wrapped_label_stays_with_its_row() -> None:
    # The next row's values are as far below as the label's first line is above: it goes up.
    row = band(
        90,
        136,
        at(0, "Inertia", 100),
        at(0, "probability", 111),
        at(1, "0.3", 100),
        at(0, "Discount", 122),
        at(1, "0.99", 122),
    )

    assert texts(split_band(row, **LINES)) == [
        ["Inertia probability", "0.3", ""],
        ["Discount", "0.99", ""],
    ]


def test_a_merged_first_cell_makes_every_column_a_data_column() -> None:
    first = TableCell(spans=(at(0, "a", 100), at(0, "b", 111)), bbox=(100, 90, 260, 125))
    row = (
        first,
        None,
        TableCell(spans=(at(2, "1", 100), at(2, "2", 111)), bbox=(260, 90, 340, 125)),
    )

    rows = split_band(row, **LINES)

    assert [[cell_text(c, OPTIONS) for c in r] for r in rows] == [["a", "", "1"], ["b", "", "2"]]
    assert all(r[1] is None for r in rows)


def test_splitting_a_table_splits_each_of_its_bands() -> None:
    table = table_of(
        band(90, 114, at(0, "A", 100), at(1, "1", 100), at(0, "B", 111), at(1, "2", 111)),
        band(114, 126, at(0, "C", 120), at(1, "3", 120)),
    )

    split = split_rows_at_baselines(table, **LINES)

    assert texts(split.rows) == [["A", "1", ""], ["B", "2", ""], ["C", "3", ""]]


# header_from_bands


def two_level_header() -> list[Row]:
    """A spanning upper level over the data columns, above its own short rule."""
    upper = (
        TableCell(spans=(), bbox=(100, 70, 180, 80)),
        TableCell(spans=(span("Large Map", 200, 75),), bbox=(180, 70, 340, 80)),
        None,
    )
    lower = band(80, 90, at(0, "Model", 85), at(1, "Opt", 85), at(2, "Act", 85))
    return [upper, lower]


def body() -> Row:
    return band(90, 114, at(0, "A", 100), at(1, "1", 100), at(0, "B", 111), at(1, "2", 111))


def test_a_two_level_header_becomes_one_header_row() -> None:
    table = header_from_bands(table_of(*two_level_header(), body()), **LINES)

    assert [cell_text(cell, OPTIONS) for cell in table.header] == ["Model", "Large Map Opt", "Act"]
    assert len(table.rows) == 1


def test_the_band_above_the_first_rule_is_the_header() -> None:
    header = band(80, 90, at(1, "BLEU", 85), at(2, "Cost", 85))
    table = header_from_bands(table_of(header, body()), **LINES)

    assert [cell_text(cell, OPTIONS) for cell in table.header] == ["", "BLEU", "Cost"]
    assert table.rows == (body(),)


def test_a_body_band_after_an_empty_stub_head_is_not_a_header_level() -> None:
    header = band(70, 80, at(1, "Large Map", 75))
    table = header_from_bands(table_of(header, body(), body()), **LINES)

    assert [cell_text(cell, OPTIONS) for cell in table.header] == ["", "Large Map", ""]
    assert len(table.rows) == 2


def test_a_header_of_several_lines_stays_one_row() -> None:
    header = band(70, 90, at(1, "Data", 75), at(1, "augmentation", 85))
    table = header_from_bands(table_of(header, body()), **LINES)

    assert [cell_text(cell, OPTIONS) for cell in table.header] == ["", "Data augmentation", ""]


def test_a_header_found_by_its_font_or_a_single_band_is_kept() -> None:
    named = replace(table_of(body()), header=band(80, 90, at(0, "Name", 85)))

    assert header_from_bands(named, **LINES) == named
    assert header_from_bands(table_of(body()), **LINES) == table_of(body())


# clean_table with the profile


def detection(*rows: Row) -> ExtractedTable:
    return ExtractedTable(
        rows=tuple(tuple(TableCell(spans=(), bbox=c.bbox) for c in row) for row in rows),
        bbox=(100, 70, 340, 125),
        page=1,
    )


def booktabs() -> tuple[ExtractedTable, list[Span]]:
    header = band(70, 90, at(1, "BLEU", 80), at(2, "Cost", 80))
    group = band(
        90,
        125,
        at(0, "(A)", 105.5),
        at(1, "24.6", 100),
        at(2, "2.3", 100),
        at(1, "25.1", 111),
        at(1, "26.0", 122),
    )
    spans = [item for row in (header, group) for cell in row for item in cell.spans]
    return detection(header, group), spans


def test_the_profile_turns_a_booktabs_detection_into_its_rows() -> None:
    table, spans = booktabs()

    cleaned = clean_table(table, spans, NEURIPS)

    assert [cell_text(cell, OPTIONS) for cell in cleaned.header] == ["", "BLEU", "Cost"]
    assert texts(cleaned.rows) == [["(A)", "24.6", "2.3"], ["", "25.1", ""], ["", "26.0", ""]]


def test_without_baseline_rows_the_band_stays_one_row() -> None:
    table, spans = booktabs()
    profile = replace(NEURIPS, tables=replace(NEURIPS.tables, baseline_rows=None))

    cleaned = clean_table(table, spans, profile)

    assert len(cleaned.rows) == 2
    assert cell_text(cleaned.rows[1][1], OPTIONS) == "24.6 25.1 26.0"


def test_only_profiles_that_ask_for_it_split_rows_at_baselines() -> None:
    assert NEURIPS.tables.baseline_rows is not None
    assert FRONTIERS.tables.baseline_rows is None


# fit_to_lines


def block_of(*boxes: tuple[float, float, float, float]) -> TextBlock:
    lines = tuple(
        Line(spans=(span("x", box[0], (box[1] + box[3]) / 2),), bbox=box) for box in boxes
    )
    return TextBlock(lines=lines, bbox=boxes[0], page=1)


def test_a_detection_grows_to_the_descenders_of_its_last_line() -> None:
    table = ExtractedTable(rows=(), bbox=(100, 90, 340, 125), page=1)
    inside = block_of((100, 116, 330, 127.5))
    below = block_of((100, 140, 330, 150))

    assert fit_to_lines(table, [inside, below]).bbox == (100, 90, 340, 127.5)


def test_only_profiles_with_baseline_rows_fit_their_detections() -> None:
    table = ExtractedTable(rows=(), bbox=(100, 90, 340, 125), page=1)
    block = block_of((100, 116, 330, 127.5))

    assert trim_detections([table], [block], NEURIPS)[0].bbox[3] == 127.5
    single = replace(FRONTIERS, page=replace(FRONTIERS.page, split_x=None))
    assert trim_detections([table], [block], single)[0].bbox[3] == 125


# merged_rows, the signal behind `table.merged_rows`


def collapsed() -> ExtractedTable:
    """The issue's example: one row holding three models and their scores."""
    labels = ("Deep-Att + PosUnk [39]", "GNMT + RL [38]", "ConvS2S [9]")
    row = band(
        90,
        125,
        *(at(0, label, y, width=70) for label, y in zip(labels, (100, 111, 122), strict=True)),
        *(at(1, v, y) for v, y in (("24.6", 100), ("25.16", 111), ("26.03", 122))),
        *(at(2, v, y) for v, y in (("39.92", 100), ("39.20", 111), ("40.46", 122))),
    )
    header = band(80, 90, at(0, "Model", 85), at(1, "EN-DE", 85), at(2, "EN-FR", 85))
    return replace(table_of(row), header=header)


def test_a_collapsed_row_is_found() -> None:
    assert merged_rows(collapsed(), OPTIONS) == (1,)


def test_the_same_rows_split_at_their_baselines_pass() -> None:
    split = split_rows_at_baselines(collapsed(), **LINES)

    assert len(split.rows) == 3
    assert merged_rows(split, OPTIONS) == ()


def test_wrapped_words_are_not_merged_rows() -> None:
    row = band(
        90,
        114,
        at(0, "Random forest", 100),
        at(0, "(Khan, 2022)", 111),
        at(1, "It handles non-linearity", 100, size=6),
        at(1, "well and is robust", 111, size=6),
    )

    assert merged_rows(table_of(row), OPTIONS) == ()


def test_values_beside_a_single_line_are_not_merged_rows() -> None:
    # Two values stacked in a cell by design, with a one-line label: nothing is level twice.
    row = band(90, 114, at(0, "PPO", 105.5), at(1, "0.607", 100), at(1, "817", 111))

    assert merged_rows(table_of(row), OPTIONS) == ()


def test_each_merged_row_is_a_problem_on_its_page() -> None:
    problems = merged_row_problems(collapsed(), NEURIPS)

    assert [(p.code, p.page) for p in problems] == [("table.merged_rows", 1)]
    assert "row 1 of a table holds several rows" in problems[0].message
    assert "24.6 25.16 26.03" in problems[0].message


# The NeurIPS fixture: six booktabs tables


@pytest.fixture(scope="module")
def pages():
    with open_pdf(PDF) as pdf:
        return read_pages(pdf, NEURIPS.fonts)


def cleaned_tables(pages, profile: Profile) -> list[ExtractedTable]:
    return [
        element.table
        for page in pages
        for element in page_elements(page, profile)
        if isinstance(element, TableElement)
    ]


def test_the_fixture_tables_have_a_row_per_line(pages) -> None:
    rows = [len(t.rows) for t in cleaned_tables(pages, NEURIPS)]

    assert rows == [8, 8, 9, 6, 16, 9]


@pytest.fixture(scope="module")
def converted() -> PdfResult:
    return read_pdf(PDF)


@pytest.fixture(scope="module")
def collapsed_conversion() -> PdfResult:
    """The fixture read as a profile without `baseline_rows` reads it: rows between rules merge."""
    tables = replace(NEURIPS.tables, baseline_rows=None, line_tolerance=2.5)
    return read_pdf(PDF, replace(NEURIPS, tables=tables))


@pytest.fixture(scope="module")
def doc(converted: PdfResult) -> Document:
    return converted.document


def merged_pages(result: PdfResult) -> list[int | None]:
    return [p.page for p in result.problems if p.code == "table.merged_rows"]


def test_the_adapter_reports_no_merged_rows_in_the_fixture(converted: PdfResult) -> None:
    assert merged_pages(converted) == []


def test_the_adapter_reports_the_rows_that_collapse_without_baseline_rows(
    collapsed_conversion: PdfResult,
) -> None:
    # Tables 1 to 4 and 6; table 5 is split per line by detection itself.
    assert merged_pages(collapsed_conversion) == [12, 12, 13, 14, 14, 15]


def test_merged_rows_are_found_on_cleaned_tables_of_every_page(pages) -> None:
    profile = replace(NEURIPS, tables=replace(NEURIPS.tables, baseline_rows=None))
    options = table_options(profile)

    found = [t.page for t in cleaned_tables(pages, profile) if merged_rows(t, options)]

    assert found == [12, 13, 14, 14, 15]


def rows_of(doc: Document, number: str) -> list[list[str]]:
    table = next(b for b in doc.blocks if isinstance(b, Table) and b.number == number)
    return [[plain_text(cell) for cell in row] for row in (table.header, *table.rows)]


def test_values_stay_beside_their_labels(doc: Document) -> None:
    assert rows_of(doc, "6")[:3] == [
        ["Method", "Large", "Stochastic"],
        ["PPO", "99.6", "105.9"],
        ["PPO-PLS", "181.7", "126.2"],
    ]
    assert rows_of(doc, "3")[3] == ["Learning rate", "5 × 10−4", "2 × 10−3"]


def test_a_two_level_header_of_the_fixture_is_one_row(doc: Document) -> None:
    assert rows_of(doc, "2")[0] == [
        "Hyperparameter",
        "Large Map Opt Act",
        "Stochastic Map Opt",
        "Act",
    ]
