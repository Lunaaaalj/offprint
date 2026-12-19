"""A resolver cache seeded from recorded arXiv responses, for converting the arXiv fixtures.

They are CC BY 4.0 on arXiv, but neither a PDF (#60) nor a LaTeX source says so. These helpers
build the cache entry `offprint resolve` would leave, without the network.
"""

import json
from dataclasses import replace
from pathlib import Path

from offprint.ir import Meta
from offprint.sources import ArxivId, Resolution, arxiv, cache

RECORDINGS = Path(__file__).parent / "recordings"
NEURIPS = ArxivId("2611.09197")


def recorded_meta(target: ArxivId = NEURIPS, recording: str = "arxiv-neurips-metadata") -> Meta:
    """arXiv's real record of a fixture, with the licence from its OAI-PMH response."""
    directory = RECORDINGS / recording
    exchanges = json.loads((directory / "exchanges.json").read_text(encoding="utf-8"))["exchanges"]
    bodies = {item["url"]: directory / item["body"] for item in exchanges}
    [record] = arxiv.parse_feed(bodies[arxiv.query_url(target)].read_bytes())
    license_ = arxiv.parse_oai_license(bodies[arxiv.oai_url(target)].read_bytes())
    return replace(record.meta, license=license_, source_tier="latex")


def store(cache_dir: Path, meta: Meta | None, target: ArxivId = NEURIPS) -> None:
    """A cache entry as `resolve` leaves it. Its source file doesn't matter to a local convert."""
    resolution = Resolution(input=str(target), attempts=(), meta=meta, tier="pdf")
    cache.store(cache_dir, target, resolution, "source.pdf", b"%PDF-1.7 placeholder")


def store_source(cache_dir: Path, meta: Meta, target: ArxivId, source: Path) -> None:
    """A cache entry that holds a paper's LaTeX, as `resolve` leaves it."""
    resolution = Resolution(input=str(target), attempts=(), meta=meta, tier="latex")
    cache.store(cache_dir, target, resolution, "source.tar.gz", source.read_bytes())
