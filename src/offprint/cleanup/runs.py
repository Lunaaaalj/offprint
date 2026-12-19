"""Helpers for working with IR runs. They hold no judgement, so they aren't cleanup steps."""

import re
from dataclasses import replace

from offprint.cleanup.text import KeepHyphen, hyphen_break
from offprint.ir import MathInline, Run, Runs, Text

_SPACES = re.compile(r"[ \t\r\n]+")


def plain_text(runs: Runs) -> str:
    return "".join(_run_text(run) for run in runs)


def _run_text(run: Run) -> str:
    if isinstance(run, Text | MathInline):
        return run.text
    return plain_text(run.runs)


def _ends_in_text(runs: Runs) -> bool:
    if not runs:
        return False
    last = runs[-1]
    if isinstance(last, MathInline):
        return False
    return isinstance(last, Text) or _ends_in_text(last.runs)


def _without_last_character(runs: Runs) -> Runs:
    last = runs[-1]
    if isinstance(last, Text):
        shorter: Runs = (Text(last.text[:-1]),) if len(last.text) > 1 else ()
    elif isinstance(last, MathInline):
        return runs
    else:
        shorter = (replace(last, runs=_without_last_character(last.runs)),)
    return runs[:-1] + shorter


def drop_prefix(runs: Runs, count: int) -> Runs:
    """Remove the first `count` characters of the text, keeping the styling of what's left."""
    kept: list[Run] = []
    for run in runs:
        length = len(_run_text(run))
        if count >= length:
            count -= length
        elif count == 0:
            kept.append(run)
        else:
            kept.append(_without_prefix(run, count))
            count = 0
    return tuple(kept)


def _without_prefix(run: Run, count: int) -> Run:
    if isinstance(run, Text):
        return Text(run.text[count:])
    if isinstance(run, MathInline):
        return replace(run, text=run.text[count:], latex=None, asset=None)
    return replace(run, runs=drop_prefix(run.runs, count))


def join_runs(left: Runs, right: Runs, keep_hyphen: KeepHyphen | None = None) -> Runs:
    """Join two pieces of a sentence that a line, column or page break separated."""
    if not left or not right:
        return left + right
    how = hyphen_break(plain_text(left), plain_text(right), keep_hyphen)
    if how == "join" and _ends_in_text(left):
        return _coalesce(_without_last_character(left) + right)
    if how == "keep":
        return _coalesce(left + right)
    return _coalesce((*left, Text(" "), *right))


def _coalesce(runs: Runs) -> Runs:
    joined: list[Run] = []
    for run in runs:
        previous = joined[-1] if joined else None
        if isinstance(run, Text) and isinstance(previous, Text):
            joined[-1] = Text(previous.text + run.text)
        else:
            joined.append(run)
    return tuple(joined)


def tidy_runs(runs: Runs) -> Runs:
    """Collapse whitespace across runs, trim the ends, join neighbours and drop what's empty."""
    tidy, _ = _collapse(runs, after_space=True)
    return _merge(_trim_end(tidy))


def _collapse(runs: Runs, after_space: bool) -> tuple[Runs, bool]:
    """Collapse whitespace, carrying over whether the text so far ended in a space."""
    result: list[Run] = []
    for run in runs:
        if isinstance(run, Text):
            text = _SPACES.sub(" ", run.text)
            if after_space:
                text = text.removeprefix(" ")
            if text:
                result.append(Text(text))
                after_space = text.endswith(" ")
        elif isinstance(run, MathInline):
            result.append(run)
            after_space = False
        else:
            inner, after_space = _collapse(run.runs, after_space)
            if inner:
                result.append(replace(run, runs=inner))
    return tuple(result), after_space


def _trim_end(runs: Runs) -> Runs:
    if not runs:
        return runs
    last = runs[-1]
    if isinstance(last, Text):
        text = last.text.rstrip(" ")
        return runs[:-1] + ((Text(text),) if text else ())
    if isinstance(last, MathInline):
        return runs
    inner = _trim_end(last.runs)
    if not inner:
        return _trim_end(runs[:-1])
    return runs[:-1] + (replace(last, runs=inner),)


def _merge(runs: Runs) -> Runs:
    merged: list[Run] = []
    for run in runs:
        if isinstance(run, Text) and merged and isinstance(merged[-1], Text):
            merged[-1] = Text(merged[-1].text + run.text)
        elif isinstance(run, Text | MathInline):
            merged.append(run)
        else:
            merged.append(replace(run, runs=_merge(run.runs)))
    return tuple(merged)
