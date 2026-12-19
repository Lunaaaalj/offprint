"""What `classes.yaml` says about a document class, and which commands are only layout."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

import yaml


@dataclass(frozen=True, slots=True)
class DocumentClass:
    counters: Mapping[str, str]
    within: Mapping[str, str]
    appendix: str
    """The heading that `\\appendix` switches to letters."""
    theorems: tuple[str, ...]

    @property
    def has_chapters(self) -> bool:
        return self.appendix == "chapter"


@cache
def _data() -> dict:
    return yaml.safe_load((files(__package__) / "classes.yaml").read_text(encoding="utf-8"))


@cache
def layout_commands() -> frozenset[str]:
    return frozenset(name for line in _data()["layout_commands"] for name in line.split())


@cache
def text_commands() -> frozenset[str]:
    return frozenset(name for line in _data()["text_commands"] for name in line.split())


@cache
def usual_theorems() -> frozenset[str]:
    return frozenset(_data()["usual_theorems"].split())


def renamed_commands() -> Mapping[str, str]:
    return _data()["renamed_commands"]


def document_class(preamble: str) -> DocumentClass:
    """The rules of the class a preamble names. Pure, apart from reading the packaged file."""
    found = re.search(r"\\document(?:class|style)\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}", preamble)
    name = found.group(1).strip().rpartition("/")[2] if found else ""
    base = _data()["default"]
    own = next((item for item in _data()["classes"] if name in item["names"]), {})
    return DocumentClass(
        counters={**base["counters"], **own.get("counters", {})},
        within={**base["within"], **own.get("within", {})},
        appendix=own.get("appendix", base["appendix"]),
        theorems=tuple(own.get("theorems", base["theorems"])),
    )
