"""What stops a pass over a Zotero collection, or one part of it."""


class ZoteroError(Exception):
    """Zotero can't be read or written. The message is for the terminal."""


class ZoteroApiError(ZoteroError):
    """Zotero's Web API refused something, or couldn't be reached."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
