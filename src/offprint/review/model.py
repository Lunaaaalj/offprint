"""The review queue's public records, independent of the CLI."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


class ReviewError(Exception):
    """A queue operation couldn't finish. The entry it was about is as it was."""


@dataclass(frozen=True, slots=True)
class ReviewEntry:
    id: str
    directory: Path
    metadata: dict[str, Any]

    @property
    def status(self) -> str:
        return self.metadata["status"]

    @property
    def title(self) -> str:
        return self.metadata["title"]

    @property
    def source(self) -> Path:
        return self.directory / "source" / self.metadata["source_name"]

    @property
    def report(self) -> Path:
        return self.directory / "qa.json"

    @property
    def failed_checks(self) -> tuple[str, ...]:
        return tuple(self.metadata["failed_checks"])

    def read_report(self) -> dict[str, Any]:
        try:
            return json.loads(self.report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ReviewError(f"can't read the report of {self.id}: {error}") from error


@dataclass(frozen=True, slots=True)
class RetryResult:
    id: str
    status: Literal["resolved", "pending", "failed", "closed"]
    """`closed`: somebody dismissed or resolved it while this ran."""
    message: str
    epub: Path | None = None
    """The book, if it passed."""
