"""LaTeX source to plain words, for text that no one typesets. Pure."""

import re
import unicodedata

_SYMBOLS = {
    r"\&": "&", r"\%": "%", r"\_": "_", r"\#": "#", r"\$": "$", r"\ ": " ", r"\,": " ",
    "~": " ", "---": "\N{EM DASH}", "--": "\N{EN DASH}", "``": "\N{LEFT DOUBLE QUOTATION MARK}",
    "''": "\N{RIGHT DOUBLE QUOTATION MARK}",
}  # fmt: skip
_SYMBOL = re.compile("|".join(re.escape(symbol) for symbol in _SYMBOLS))
_ACCENT = re.compile(
    r"\\([`'^\"~=.]|[uvHcdbkrt](?![A-Za-z]))\s*(?:\{\s*(\\?[A-Za-z])\s*\}|(\\?[A-Za-z]))"
)
_MARKS = {
    "`": "\N{COMBINING GRAVE ACCENT}", "'": "\N{COMBINING ACUTE ACCENT}",
    "^": "\N{COMBINING CIRCUMFLEX ACCENT}", '"': "\N{COMBINING DIAERESIS}",
    "~": "\N{COMBINING TILDE}", "=": "\N{COMBINING MACRON}", ".": "\N{COMBINING DOT ABOVE}",
    "u": "\N{COMBINING BREVE}", "v": "\N{COMBINING CARON}",
    "H": "\N{COMBINING DOUBLE ACUTE ACCENT}", "c": "\N{COMBINING CEDILLA}",
    "d": "\N{COMBINING DOT BELOW}", "b": "\N{COMBINING MACRON BELOW}",
    "k": "\N{COMBINING OGONEK}", "r": "\N{COMBINING RING ABOVE}", "t": "",
}  # fmt: skip
_LETTERS = {
    "ss": "ß", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ", "o": "ø", "O": "Ø", "aa": "å",
    "AA": "Å", "l": "ł", "L": "Ł", "i": "i", "j": "j", "dh": "ð", "th": "þ",
}  # fmt: skip
_LETTER = re.compile(r"\\(" + "|".join(_LETTERS) + r")(?![A-Za-z])\s*(?:\{\})?")


def compose(text: str) -> str:
    """Put accents on their letters. `\\^\\i` is a dotless i with an accent, which prints as `î`."""
    text = re.sub("ı(?=[\u0300-\u036f])", "i", text)
    return unicodedata.normalize("NFC", re.sub("ȷ(?=[\u0300-\u036f])", "j", text))


def plain_tex(text: str) -> str:
    """The words of a piece of LaTeX: accents composed, commands dropped, their arguments kept."""

    def accent(found: re.Match[str]) -> str:
        letter = (found.group(2) or found.group(3)).lstrip("\\")
        return letter + _MARKS[found.group(1)]

    text = _ACCENT.sub(accent, text)
    text = _LETTER.sub(lambda found: _LETTERS[found.group(1)], text)
    text = _SYMBOL.sub(lambda found: _SYMBOLS[found.group()], text)
    text = re.sub(r"\\[A-Za-z@]+\*?|\\.", " ", text)
    text = re.sub(r"[{}]", "", text)
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()
    return re.sub(r"\s+([,.;:)])", r"\1", text)
