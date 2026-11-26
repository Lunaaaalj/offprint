"""Run the generic table steps on one page's detections, as this template needs them.

Tables ruled like booktabs, with `tables.baseline_rows` in the profile, take their rows from where
the text sits instead (`split_band`).
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import pairwise

from offprint.adapters.pdf.roles import classify, first_span
from offprint.cleanup import (
    TableOptions,
    cell_lines,
    cell_text,
    fill_cells_from_spans,
    join_header_rows,
    join_wrapped_rows,
    merge_phantom_columns,
    trim_swallowed_column,
)
from offprint.cleanup.geometry import area, centre, contains_point, intersection_area, union
from offprint.cleanup.text import excerpt
from offprint.extraction import ExtractedTable, Line, Span, TableCell, TextBlock
from offprint.ir import BBox, Problem
from offprint.profiles.schema import Profile

type Row = tuple[TableCell | None, ...]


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


def fit_to_lines(table: ExtractedTable, blocks: Sequence[TextBlock]) -> ExtractedTable:
    """Grow a detection to the whole boxes of the text lines centred inside it.

    Without ruled lines at its edges, detection ends a table at the glyphs, so the descenders of
    its last line stick out, and the block of the table's text no longer lies inside it.
    """
    boxes = [
        line.bbox
        for block in blocks
        if block.page == table.page
        for line in block.lines
        if contains_point(table.bbox, centre(line.bbox))
    ]
    return replace(table, bbox=union((table.bbox, *boxes)))


def _y(span: Span) -> float:
    return (span.bbox[1] + span.bbox[3]) / 2


def _entries(row: Row) -> list[tuple[int, Span]]:
    """Return the spans of a row with text, each with its column."""
    return [
        (column, span)
        for column, cell in enumerate(row)
        if cell is not None
        for span in cell.spans
        if span.text.strip()
    ]


def _line_centres(ys: Iterable[float], tolerance: float) -> list[float]:
    """Cluster y-centres that are at most `tolerance` from their line's first, top to bottom."""
    lines: list[list[float]] = []
    for y in sorted(ys):
        if lines and y - lines[-1][0] <= tolerance:
            lines[-1].append(y)
        else:
            lines.append([y])
    return [sum(line) / len(line) for line in lines]


def _main_flags(entries: Sequence[tuple[int, Span]], script_ratio: float) -> list[bool]:
    """Say of each span whether it is set at the band's text size, not as a sub- or superscript."""
    limit = script_ratio * max((span.size for _, span in entries), default=0)
    return [span.size >= limit for _, span in entries]


def band_lines(row: Row, *, line_tolerance: float, script_ratio: float) -> list[float]:
    """Return the y-centres of a band's text lines, from its spans at the main size."""
    entries = _entries(row)
    flags = _main_flags(entries, script_ratio)
    ys = (_y(span) for (_, span), main in zip(entries, flags, strict=True) if main)
    return _line_centres(ys, line_tolerance)


def _nearest(y: float, centres: Sequence[float]) -> int:
    return min(range(len(centres)), key=lambda index: abs(centres[index] - y))


def _label_row(y: float, centres: Sequence[float], tolerance: float) -> int:
    """Place a line of the first column: on its row, or on the row above it if between rows.

    A label set between rows, vertically centred on a group, or the second line of a wrapped label,
    belongs to the row it follows, so it can't start a row of its own.
    """
    index = _nearest(y, centres)
    if abs(centres[index] - y) <= tolerance:
        return index
    above = [index for index, centre in enumerate(centres) if centre < y]
    return above[-1] if above else 0


def _script_column(
    script: Span, column: int, mains: Sequence[tuple[int, Span]], tolerance: float
) -> int:
    """Return the column of the base a script touches on its left, or its own column."""
    left = [(c, span) for c, span in mains if span.bbox[0] < script.bbox[0]]
    if not left:
        return column
    base_column, base = max(left, key=lambda item: item[1].bbox[2])
    return base_column if script.bbox[0] - base.bbox[2] <= tolerance else column


def split_band(row: Row, *, line_tolerance: float, script_ratio: float) -> tuple[Row, ...]:
    """Split a detected row that holds several text lines into one row per line.

    The lines come from the main-size spans of the data columns, every column but the first, so
    that a sparse first column, a label between rows or a wrapped label adds no row. A first-column
    line joins its own row, or the row above it (`_label_row`). A smaller span is a sub- or
    superscript: it joins the nearest row, in the column of the base it touches on its left.
    """
    entries = _entries(row)
    first = 0 if row and row[0] is not None else -1
    is_main = _main_flags(entries, script_ratio)
    mains = [entry for entry, main in zip(entries, is_main, strict=True) if main]
    centres = _line_centres((_y(s) for c, s in mains if c != first), line_tolerance)
    if len(centres) < 2:
        return (row,)

    placed: dict[tuple[int, int], list[Span]] = {}
    for (column, span), main in zip(entries, is_main, strict=True):
        if not main:
            index = _nearest(_y(span), centres)
            on_row = [(c, s) for c, s in mains if _nearest(_y(s), centres) == index]
            column = _script_column(span, column, on_row, line_tolerance)
        elif column == first:
            index = _label_row(_y(span), centres, line_tolerance)
        else:
            index = _nearest(_y(span), centres)
        placed.setdefault((index, column), []).append(span)

    box = union(cell.bbox for cell in row if cell is not None)
    edges = [box[1], *((a + b) / 2 for a, b in pairwise(centres)), box[3]]
    return tuple(
        tuple(
            None
            if cell is None
            else TableCell(
                spans=tuple(placed.get((index, column), ())),
                bbox=(cell.bbox[0], top, cell.bbox[2], bottom),
            )
            for column, cell in enumerate(row)
        )
        for index, (top, bottom) in enumerate(pairwise(edges))
    )


def split_rows_at_baselines(
    table: ExtractedTable, *, line_tolerance: float, script_ratio: float
) -> ExtractedTable:
    """Split every row of a table that holds several text lines, with `split_band`."""
    rows = tuple(
        split
        for row in table.rows
        for split in split_band(row, line_tolerance=line_tolerance, script_ratio=script_ratio)
    )
    return replace(table, rows=rows)


def _stack(rows: Sequence[Row]) -> Row:
    """Join rows into one, column by column."""
    width = max(len(row) for row in rows)
    stacked: list[TableCell | None] = []
    for column in range(width):
        cells = [row[column] for row in rows if column < len(row) and row[column] is not None]
        if not cells:
            stacked.append(None)
            continue
        spans = tuple(span for cell in cells for span in cell.spans)
        stacked.append(TableCell(spans=spans, bbox=union(cell.bbox for cell in cells)))
    return tuple(stacked)


def header_from_bands(
    table: ExtractedTable, *, line_tolerance: float, script_ratio: float
) -> ExtractedTable:
    """Take the band above a booktabs table's first rule as its header, if it has none yet.

    In a two-level header the upper level spans columns over a shorter rule, so detection makes it
    a band of its own, with nothing over the first column. Then the next band, if it is one line
    and isn't the last, is the lower level, and both become one header row. A band of several
    lines stays one header row. A table of one band has no rule to tell its header by.
    """
    bands = [row for row in table.rows if _entries(row)]
    if table.header or len(bands) < 2:
        return table
    count = 1
    first_cell_empty = not any(column == 0 for column, _ in _entries(bands[0]))
    if first_cell_empty and len(bands) > 2:
        lines = band_lines(bands[1], line_tolerance=line_tolerance, script_ratio=script_ratio)
        count = 2 if len(lines) == 1 else 1
    return replace(table, header=_stack(bands[:count]), rows=tuple(bands[count:]))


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
    return merge_phantom_columns(table) if _entries(table.header[:1]) else table
