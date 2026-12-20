from pathlib import Path

import pytest
from zotero_support import Library


@pytest.fixture
def library(tmp_path: Path) -> Library:
    made = Library(tmp_path / "Zotero")
    made.collection("KINDLE00", "→ Kindle")
    return made
