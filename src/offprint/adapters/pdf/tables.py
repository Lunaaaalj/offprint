"""Run the generic table steps on one page's detections, as this template needs them.

Tables ruled like booktabs, with `tables.baseline_rows` in the profile, take their rows from where
the text sits instead (`offprint.cleanup.table_rows`).
"""

import re
from collections.abc import Sequence
from itertools import pairwise

from offprint.adapters.pdf.roles import classify, first_span
from offprint.cleanup import (
    TableOptions,
    cell_lines,
    cell_text,
    fill_cells_from_spans,
    fit_to_lines,
    header_from_bands,
    join_header_rows,
    join_wrapped_rows,
    merge_phantom_columns,
    split_rows_at_baselines,
    trim_swallowed_column,
)
from offprint.cleanup.geometry import area, centre, intersection_area, union
from offprint.cleanup.text import excerpt
from offprint.extraction import ExtractedTable, Line, Span, TextBlock
from offprint.ir import BBox, Problem
from offprint.profiles.schema import Profile


def table_options(profile: Profile) -> TableOptions:
    tables = profile.tables
    return TableOptions(
        line_tolerance=tables.line_tolerance,
        word_gap=tables.word_gap,
        reference_headers=tables.reference_headers,
        year_pattern=tables.year_pattern,
    )


def running_text_boxes(blocks: Sequence[TextBlock], profile: Profile) -> list[BBox]:
    """Return the blocks that are certainly running text, not cells of a table."""
    tables = profile.tables
    boxes = []
    for block in blocks:
        span = first_span(block)
        if (
            span is not None
            and span.font.startswith(tuple(tables.text_fonts))
            and span.size >= tables.text_min_size
            and len(block.lines) >= tables.text_min_lines
        ):
            boxes.append(block.bbox)
    return boxes


def trim_detections(
    tables: Sequence[ExtractedTable], blocks: Sequence[TextBlock], profile: Profile
) -> list[ExtractedTable]:
    """Undo detections that swallowed a text column, dropping any with no cells left.

    Tables whose rows come from baselines are first fitted to their lines (`fit_to_lines`).
    """
    if profile.tables.baseline_rows is not None:
        tables = [fit_to_lines(table, blocks) for table in tables]
    split_x = profile.page.split_x
    if split_x is None:
        return list(tables)
    boxes = running_text_boxes(blocks, profile)
    trimmed = (
        trim_swallowed_column(
            table,
            boxes,
            split_x=split_x,
            min_overlap=profile.tables.swallow_overlap,
            margin=profile.tables.keep_margin,
        )
        for table in tables
    )
    return [table for table in trimmed if table is not None]


def drop_detections_in_figures(
    tables: Sequence[ExtractedTable], figures: Sequence[BBox], profile: Profile
) -> list[ExtractedTable]:
    """Drop detections that are really part of a figure, such as the frame of a chart."""
    limit = profile.tables.swallow_overlap

    def in_figure(table: ExtractedTable) -> bool:
        box = table.bbox
        return any(intersection_area(box, figure) > limit * area(box) for figure in figures)

    return [table for table in tables if not in_figure(table)]


_VALUE = re.compile(r"[-−+±×–.,%()\[\]\d\s]+")
"""A line that holds only numbers and the signs between them: a value, not words."""


def _stacks_values(lines: Sequence[Line]) -> bool:
    """Whether a cell has two lines in a row that are both values, which text doesn't wrap into."""
    values = [_VALUE.fullmatch(_line_text(line)) is not None for line in lines]
    return any(before and after for before, after in pairwise(values))


def _line_text(line: Line) -> str:
    return "".join(span.text for span in line.spans).strip()


def _level(lines: Sequence[Line], other: Sequence[Line], tolerance: float) -> bool:
    """Whether each of `lines` has a line of `other` level with it."""
    ys = [centre(line.bbox)[1] for line in other]
    return all(any(abs(centre(line.bbox)[1] - y) <= tolerance for y in ys) for line in lines)


def merged_rows(table: ExtractedTable, options: TableOptions) -> tuple[int, ...]:
    """Return the rows, counted from 1, that still hold several rows of the source in one.

    That's a row with a cell where two values sit one above the other (`_stacks_values`), and whose
    cells with text, at least two, share at least two lines level with each other. Rows that
    detection didn't split look like that. Wrapped text doesn't: it breaks between words, so its
    lines aren't values. A script on a line of its own doesn't count against being level.
    """
    found = []
    for number, row in enumerate(table.rows, start=1):
        cells = [lines for lines in (cell_lines(cell, options) for cell in row) if lines]
        if len(cells) < 2:
            continue
        fewest = min(cells, key=len)
        level = len(fewest) > 1 and all(
            _level(fewest, other, options.line_tolerance) for other in cells
        )
        if level and any(_stacks_values(lines) for lines in cells):
            found.append(number)
    return tuple(found)


def merged_row_problems(table: ExtractedTable, profile: Profile) -> list[Problem]:
    """Report each row of a cleaned table that `merged_rows` finds, as `table.merged_rows`."""
    options = table_options(profile)
    problems = []
    for number in merged_rows(table, options):
        row = table.rows[number - 1]
        text = excerpt(" | ".join(cell_text(cell, options) for cell in row))
        boxes = [cell.bbox for cell in row if cell is not None]
        problems.append(
            Problem(
                code="table.merged_rows",
                message=f"page {table.page}: row {number} of a table holds several rows: {text!r}",
                page=table.page,
                bbox=union(boxes) if boxes else table.bbox,
            )
        )
    return problems


def clean_table(table: ExtractedTable, spans: Sequence[Span], profile: Profile) -> ExtractedTable:
    """Turn one detection into a header and rows. Tables across pages are joined afterwards."""
    options = table_options(profile)

    def is_header(span: Span) -> bool:
        role = classify(span, profile, page=table.page, context="table")
        return role == "table_header"

    table = fill_cells_from_spans(table, spans)
    table = join_header_rows(table, is_header)
    baseline_rows = profile.tables.baseline_rows
    if baseline_rows is None:
        table = join_wrapped_rows(table, options)
        return merge_phantom_columns(table)

    lines = {"line_tolerance": options.line_tolerance, "script_ratio": baseline_rows.script_ratio}
    table = header_from_bands(table, **lines)
    table = split_rows_at_baselines(table, **lines)
    # booktabs leaves the head of the first column empty on purpose: that's no phantom column.
    stub_head = cell_text(table.header[0], options) if table.header else ""
    return merge_phantom_columns(table) if stub_head else table
