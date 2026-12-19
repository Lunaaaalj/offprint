"""What stops a LaTeX conversion."""


class LatexError(Exception):
    """The source can't be converted. The message says why, for the terminal."""
