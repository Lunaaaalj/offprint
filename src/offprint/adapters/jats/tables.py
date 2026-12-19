"""HTML-like `<table>` to the IR's rectangular header and rows. Pure, apart from the problems."""

from offprint.adapters.jats.inline import inline_runs
from offprint.adapters.jats.xml import Element, local
from offprint.adapters.table_grid import RawCell, square_grid
from offprint.ir import Cell, Problem

# HTML's own limit. The attributes are untrusted, and every extra column costs memory.
_MAX_COLSPAN = 1000


def read_table(
    table: Element, problems: list[Problem]
) -> tuple[tuple[Cell, ...], list[list[Cell]]]:
    """The header and rows of a `<table>`, all the same width."""
    head = [_cells(row, problems) for row in _section_rows(table, "thead")]
    body = [
        _cells(row, problems)
        for section in ("tbody", "tfoot")
        for row in _section_rows(table, section)
    ]
    body += [_cells(row, problems) for row in table.findall("tr")]
    return square_grid(head, body)


def _section_rows(table: Element, section: str) -> list[Element]:
    return [row for found in table.findall(section) for row in found.findall("tr")]


def _cells(row: Element, problems: list[Problem]) -> list[RawCell]:
    return [
        RawCell(
            inline_runs(cell, problems),
            rowspan=_span(cell, "rowspan", 1 << 16),
            colspan=_span(cell, "colspan", _MAX_COLSPAN),
        )
        for cell in row
        if local(cell) in ("td", "th")
    ]


def _span(cell: Element, attribute: str, limit: int) -> int:
    try:
        value = int(cell.get(attribute, "1"))
    except ValueError:
        return 1
    return min(max(value, 1), limit)
