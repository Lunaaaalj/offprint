"""Save review evidence without making a missing browser destroy a queue entry."""

import math
import shutil
from pathlib import Path
from urllib.parse import unquote, urlsplit

from lxml import etree

from offprint.preview import PreviewOptions, preview_epub
from offprint.qa import QaReport

# Bound external resource capture; never copy an entire source directory or cache.
_MAX_RESOURCE_BYTES = 100 * 1024 * 1024
_FIGURES = frozenset({"graphic", "inline-graphic"})
_RESOURCES = frozenset({"graphic", "inline-graphic", "media", "supplementary-material"})


def copy_source(source: Path, destination: Path) -> list[str]:
    """Copy a source, with the images a JATS file refers to. Returns what couldn't be copied."""
    destination.mkdir(parents=True)
    shutil.copy2(source, destination / source.name)
    notes: list[str] = []
    if source.suffix.lower() != ".xml":
        return notes
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        tree = etree.parse(str(source), parser)
    except (etree.XMLSyntaxError, OSError) as error:
        return [f"The images weren't copied: {type(error).__name__}"]
    copied: set[str] = set()
    size = 0
    nodes = [node for node in tree.iter() if isinstance(node.tag, str)]
    nodes = [node for node in nodes if etree.QName(node).localname in _RESOURCES]
    # The figures first: a conversion needs them, and a video must not take their place.
    nodes.sort(key=lambda node: etree.QName(node).localname not in _FIGURES)
    for node in nodes:
        href = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")
        if not href or href in copied:
            continue
        copied.add(href)
        # The paper wrote this, so it's only ever shown quoted.
        shown = repr(shorten(href))
        try:
            relative = _local_resource(source.parent, href)
            if relative is None:
                notes.append(f"Not copied, since it isn't a file beside the source: {shown}")
                continue
            candidate = source.parent / relative
            own_size = candidate.stat().st_size
            if size + own_size > _MAX_RESOURCE_BYTES:
                notes.append(f"Not copied, since it would go over the limit: {shown}")
                continue
            size += own_size
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, target)
        except (OSError, ValueError) as error:
            # Such as a name no disk can hold. One image mustn't lose the paper.
            notes.append(f"Not copied: {shown} ({type(error).__name__})")
    return notes


def shorten(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else f"{text[:limit]}..."


def _local_resource(folder: Path, href: str) -> Path | None:
    """The path of a resource inside the source's folder, if it's there."""
    uri = urlsplit(href)
    relative = Path(unquote(uri.path))
    if uri.scheme or uri.netloc or relative.is_absolute() or ".." in relative.parts:
        return None
    # The adapter looks in `graphics/` first, where the resolver puts them.
    places = [Path("graphics") / relative, relative] if len(relative.parts) == 1 else [relative]
    for place in places:
        found = folder / place
        if found.is_file() and found.resolve().is_relative_to(folder.resolve()):
            return place
    return None


def save_evidence(directory: Path, source: Path, report: QaReport) -> list[str]:
    """Render the flagged pages and crop the flagged places. Returns what couldn't be done.

    These help, and the paper matters more, so nothing that goes wrong here gets any further.
    """
    notes: list[str] = []
    for what, save in (("Renders of the book", _save_previews), ("Crops", _save_crops)):
        try:
            notes += save(directory, source, report)
        except Exception as error:  # Browsers and PDF libraries fail in many ways.
            reason = shorten(" ".join(str(error).split()))
            notes.append(f"{what} unavailable: {type(error).__name__}: {reason}")
    return notes


def _save_previews(directory: Path, _: Path, report: QaReport) -> list[str]:
    if not any(finding.location is not None for finding in report.findings):
        return ["Renders of the book unavailable: no finding has a place in it."]
    options = PreviewOptions(report=directory / "qa.json")
    result = preview_epub(directory / "book.epub", directory / "previews", options)
    if result.unplaced:
        return [f"{result.unplaced} findings have no page in the book to render."]
    return []


def _save_crops(directory: Path, source: Path, report: QaReport) -> list[str]:
    if source.suffix.lower() != ".pdf":
        return ["Crops unavailable: this source has no pages."]
    import pymupdf

    notes: list[str] = []
    with pymupdf.open(source) as pdf:
        for index, finding in enumerate(report.findings, 1):
            label = f"Finding {index} ({finding.check})"
            if finding.page is None or finding.bbox is None:
                notes.append(f"{label} has no crop: it has no place in the source.")
                continue
            if not 1 <= finding.page <= len(pdf) or not all(map(math.isfinite, finding.bbox)):
                notes.append(f"{label} has no crop: its place isn't valid.")
                continue
            page = pdf[finding.page - 1]
            box = pymupdf.Rect(finding.bbox) & page.rect
            if box.is_empty or box.is_infinite:
                notes.append(f"{label} has no crop: its place is off the page.")
                continue
            crops = directory / "crops"
            crops.mkdir(exist_ok=True)
            page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=box).save(
                str(crops / f"finding-{index:03}-p{finding.page}.png")
            )
    return notes
