"""Cleanup steps: pure functions on IR or extraction data, each with its own unit test (#4).

Importing this package fills the registry, so `registered()` lists every step.
"""

from offprint.cleanup.captions import CaptionOptions, merge_touching_blocks, regroup_lines
from offprint.cleanup.paragraphs import ParagraphOptions, join_paragraphs
from offprint.cleanup.registry import CleanupStep, registered, step
from offprint.cleanup.runs import drop_prefix, join_runs, plain_text, tidy_runs
from offprint.cleanup.table_rows import (
    fit_to_lines,
    header_from_bands,
    split_rows_at_baselines,
)
from offprint.cleanup.tables import (
    TableOptions,
    cell_lines,
    cell_text,
    fill_cells_from_spans,
    join_continued_tables,
    join_header_rows,
    join_wrapped_rows,
    merge_phantom_columns,
    pair_captions,
    square_rows,
    trim_swallowed_column,
)
from offprint.cleanup.text import (
    ScriptOptions,
    TextOptions,
    clean_text,
    collapse_whitespace,
    dehyphenate,
    expand_ligatures,
    fix_combining_marks,
    keep_hyphen_from_vocabulary,
    script_positions,
    separate_words,
    spans_to_runs,
    strip_control_characters,
    vocabulary,
)

__all__ = [
    "CaptionOptions",
    "CleanupStep",
    "ParagraphOptions",
    "ScriptOptions",
    "TableOptions",
    "TextOptions",
    "cell_lines",
    "cell_text",
    "clean_text",
    "collapse_whitespace",
    "dehyphenate",
    "drop_prefix",
    "expand_ligatures",
    "fill_cells_from_spans",
    "fit_to_lines",
    "fix_combining_marks",
    "header_from_bands",
    "join_continued_tables",
    "join_header_rows",
    "join_paragraphs",
    "join_runs",
    "join_wrapped_rows",
    "keep_hyphen_from_vocabulary",
    "merge_phantom_columns",
    "merge_touching_blocks",
    "pair_captions",
    "plain_text",
    "regroup_lines",
    "registered",
    "script_positions",
    "separate_words",
    "spans_to_runs",
    "split_rows_at_baselines",
    "square_rows",
    "step",
    "strip_control_characters",
    "tidy_runs",
    "trim_swallowed_column",
    "vocabulary",
]
