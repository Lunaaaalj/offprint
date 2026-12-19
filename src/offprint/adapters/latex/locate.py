"""Where in the source a block came from. Pandoc keeps no positions, so this finds the words again.

The blocks come in the source's order, so the search only moves forward. A block whose words it
can't find takes the place of the one before it: close enough to open the file at.
"""

import re
from collections.abc import Sequence

from offprint.adapters.latex.archive import Files, decode

_TOKEN = re.compile(
    r"\\(?:label|ref|eqref|cite[a-z]*)\*?(?:\[[^\]]*\])*\{[^{}]*\}|\\[A-Za-z@]+|[^\W\d_]{3,}"
)
_WORD = re.compile(r"[^\W\d_]{3,}")
_LABEL = re.compile(r"\\label\s*\{([^{}]*)\}")
_RUN = 4
_REACH = 4_000
"""How many words ahead a block may be. Further on, a match is more likely a coincidence."""


class Locator:
    def __init__(self, files: Files, names: Sequence[str]) -> None:
        self._words: list[tuple[str, str]] = []
        self._labels: dict[str, str] = {}
        self._at = 0
        self._last: str | None = names[0] if names else None
        for name in names:
            for number, line in enumerate(decode(files[name]).split("\n"), start=1):
                if line.lstrip().startswith("%"):
                    continue
                place = f"{name}:{number}"
                for found in _LABEL.finditer(line):
                    self._labels.setdefault(found.group(1).strip(), place)
                self._words += [
                    (found.group().casefold(), place)
                    for found in _TOKEN.finditer(line)
                    if not found.group().startswith("\\")
                ]

    def find(self, text: str, labels: Sequence[str] = ()) -> str | None:
        """`file:line` for a block with this text, or the last place found."""
        for label in labels:
            if label in self._labels:
                return self._labels[label]
        words = [word.casefold() for word in _WORD.findall(text)[:_RUN]]
        if words:
            limit = min(len(self._words), self._at + _REACH)
            for start in range(self._at, limit):
                if all(
                    start + offset < len(self._words) and self._words[start + offset][0] == word
                    for offset, word in enumerate(words)
                ):
                    self._at = start + 1
                    self._last = self._words[start][1]
                    break
        return self._last
