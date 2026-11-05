"""The conversion pipeline: from an INPUT to a finished EPUB, without touching the network.

input → `cached_source` → adapter → cached registry metadata → `typeset_math` → `validate`
→ `generate_cover` → `render_epub` → `run_gate`

Every failure the user can act on becomes a `ConvertError`, with a message for the terminal, and
writes nothing. A book that reaches the gate is written with its report, whatever the verdict.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from offprint.adapters.jats import JatsError, convert_jats
from offprint.adapters.jats import read_evidence as read_jats_evidence
from offprint.adapters.latex import LatexError, convert_latex
from offprint.adapters.latex.evidence import read_evidence as read_latex_evidence
from offprint.adapters.pdf import (
    LayoutError,
    NoProfileMatch,
    UnreadablePdfError,
    read_evidence,
    read_pdf,
)
from offprint.browser import BrowserUnavailableError
from offprint.cover import CoverLayoutError, generate_cover
from offprint.delivery import Delivery, deliver, load_delivery_config
from offprint.equations import typeset_math
from offprint.extraction import SourceEvidence
from offprint.ir import Author, Document, Meta, Problem, SourceTier, validate
from offprint.profiles import Profile, ProfileError, load_profile_file, packaged_profile_path
from offprint.qa import QaReport, run_gate, write_report
from offprint.render.epub import EpubRenderError, render_epub
from offprint.sources import (
    ArxivId,
    InputError,
    LocalFile,
    Resolution,
    SourceError,
    SourceInput,
    cached_source,
    detect_input,
    identifier_slug,
)
from offprint.sources import cache as source_cache
from offprint.sources.config import cache_dir_from_env

_MISSING_ADAPTERS: dict[SourceTier, str] = {
    "ml": "the best source for {input} needs the ML adapter, which doesn't exist yet (#16)",
}


class ConvertError(Exception):
    """The paper can't be converted, and no EPUB was written."""


@dataclass(frozen=True, slots=True)
class Conversion:
    path: Path
    problems: tuple[Problem, ...]
    report: QaReport
    report_path: Path
    """The readable report. The JSON one is next to it."""
    document: Document
    """What reached the renderer."""
    source_path: Path
    source_input: str
    """What the user asked for: a path, a DOI or an arXiv id."""
    registry: Meta | None = None
    """What the resolver knew about the paper, before it was combined with `document.meta`."""
    profile_path: Path | None = None
    """The publisher profile of a PDF, packaged or the user's own."""
    own_profile: bool = False
    """Whether the user chose the profile, with `--profile`."""
    cover: bool = True


def convert_to_epub(
    source: str,
    outdir: Path,
    *,
    cover: bool = True,
    profile: Path | None = None,
    cache_dir: Path | None = None,
    registry: Meta | None = None,
    copy_of: str | None = None,
) -> Conversion:
    """Convert `source`, a local file or a cached identifier, to `outdir/<name>.epub`.

    `cache_dir` is the resolver's cache, by default the configured one. It is only read.

    The review queue converts its copy of a source again. `copy_of` is what the user asked for
    then, and `registry` what the resolver knew. What the cache has now wins over `registry`.
    """
    try:
        target = detect_input(source)
        resolution = cached_source(source, cache_dir=_cache_root(cache_dir))
    except SourceError as error:
        raise ConvertError(str(error)) from error

    if profile is not None and resolution.tier != "pdf":
        raise ConvertError("--profile applies only to PDF sources")
    try:
        selected_profile = load_profile_file(profile) if profile is not None else None
    except ProfileError as error:
        raise ConvertError(str(error)) from error

    doc, adapter_problems, profile_name = _read_document(resolution, selected_profile)
    resolved = resolution.meta
    if resolved is None and isinstance(target, LocalFile):
        try:
            root = _cache_root(cache_dir)
            if copy_of is not None:
                resolved = _current_record(copy_of, (registry, doc.meta), root) or registry
            else:
                resolved = cached_arxiv_meta(doc.meta.arxiv_id, root) or registry
        except SourceError as error:
            raise ConvertError(str(error)) from error
    doc = replace(doc, meta=combine_meta(doc.meta, resolved))
    typeset = typeset_math(doc)
    doc = typeset.doc
    if problems := validate(doc):
        listed = "; ".join(f"{problem.code}: {problem.message}" for problem in problems)
        raise ConvertError(f"the IR is invalid: {listed}")

    cover_png = _render_cover(doc) if cover else None
    stem = output_stem(target)
    try:
        epub = render_epub(doc, outdir / f"{stem}.epub", cover=cover_png)
        epub = replace(epub, problems=(*adapter_problems, *typeset.problems, *epub.problems))
        report = run_gate(
            doc,
            epub=epub,
            evidence=_read_evidence(resolution, selected_profile),
            cover=cover_png is not None,
        )
        _, report_path = write_report(report, outdir, stem)
    except (EpubRenderError, OSError) as error:
        raise ConvertError(str(error)) from error
    packaged = packaged_profile_path(profile_name) if profile_name is not None else None
    return Conversion(
        epub.path,
        epub.problems,
        report,
        report_path,
        document=doc,
        source_path=Path(resolution.path),
        source_input=source,
        registry=resolved,
        profile_path=profile or packaged,
        own_profile=profile is not None,
        cover=cover,
    )


def send_book(
    epub: Path,
    *,
    verdict: str | None,
    force: bool = False,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
) -> Delivery:
    """Send a finished book to the Kindle. A separate stage: `convert` never calls it.

    Raises `DeliveryError` (`VerdictBlocked` for a book that isn't `pass`) and sends nothing.
    """
    env = os.environ if env is None else env
    config = load_delivery_config(env)
    return deliver(epub, config, verdict=verdict, force=force, dry_run=dry_run, env=env)


def combine_meta(extracted: Meta, resolved: Meta | None) -> Meta:
    """Combine what the adapter read with what the resolver looked up. Pure.

    The resolver wins on the fields a registry curates: title, journal, year, volume, article id,
    DOI and arXiv id. The adapter wins on what it reads from the paper itself, which is richer:
    authors (affiliations, corresponding author), abstract (inline markup), license (the holder),
    keywords and source tier. On every field, the other side fills a gap.

    LaTeX is the exception for authors. Every class marks them up in its own way, so if the names
    differ from the registry's, the registry is right.
    """
    if resolved is None:
        return extracted
    # Crossref uses the DOI as the title of a work that has none.
    placeholder = resolved.title.casefold() == (resolved.doi or "").casefold()
    title = (extracted.title or resolved.title) if placeholder else resolved.title
    return replace(
        extracted,
        title=title or extracted.title,
        journal=resolved.journal or extracted.journal,
        year=resolved.year or extracted.year,
        volume=resolved.volume or extracted.volume,
        article_id=resolved.article_id or extracted.article_id,
        doi=resolved.doi or extracted.doi,
        arxiv_id=resolved.arxiv_id or extracted.arxiv_id,
        authors=_authors(extracted, resolved),
        abstract=extracted.abstract or resolved.abstract,
        license=extracted.license or resolved.license,
        keywords=extracted.keywords or resolved.keywords,
    )


def _authors(extracted: Meta, resolved: Meta) -> tuple[Author, ...]:
    if extracted.source_tier == "latex" and resolved.authors:
        names = [
            [author.name.casefold() for author in meta.authors] for meta in (extracted, resolved)
        ]
        if names[0] != names[1]:
            return resolved.authors
    return extracted.authors or resolved.authors


def cached_arxiv_meta(arxiv_id: str | None, cache_dir: Path) -> Meta | None:
    """What `offprint resolve` recorded for the arXiv id a local file prints. Never the network.

    A PDF of an arXiv paper often prints no licence, but arXiv's record has one. `None` if the
    paper has no arXiv id or it hasn't been resolved. Raises `CacheError` for a damaged entry.
    """
    if not arxiv_id:
        return None
    try:
        target = detect_input(f"arxiv:{arxiv_id}")
    except InputError:
        return None
    if not isinstance(target, ArxivId):
        return None
    entry = source_cache.load(cache_dir, target)
    return entry.meta if entry is not None else None


def _current_record(asked_for: str, known: Sequence[Meta | None], cache_dir: Path) -> Meta | None:
    """What the cache has now for a paper, under any of its identifiers. Never the network.

    The identifier the user asked for comes first, because that's the one a report tells them to
    resolve again. `resolve` keeps a record under each one, so another may have the license.
    """
    names = [asked_for]
    for meta in known:
        if meta is not None:
            names += [f"arxiv:{meta.arxiv_id}"] if meta.arxiv_id else []
            names += [f"doi:{meta.doi}"] if meta.doi else []
    records: list[Meta] = []
    for name in dict.fromkeys(names):
        try:
            target = detect_input(name)
        except InputError:
            continue
        if isinstance(target, LocalFile):
            continue
        entry = source_cache.load(cache_dir, target)
        if entry is not None and entry.meta is not None:
            records.append(entry.meta)
    if not records:
        return None
    license_ = next((record.license for record in records if record.license), None)
    return replace(records[0], license=license_)


def output_stem(target: SourceInput) -> str:
    """The EPUB's file name, without the extension. Pure."""
    if isinstance(target, LocalFile):
        # `paper.tar.gz` is one extension.
        return target.path.name.removesuffix(".gz").rpartition(".")[0]
    return identifier_slug(target)


def _cache_root(cache_dir: Path | None) -> Path:
    return cache_dir if cache_dir is not None else cache_dir_from_env()


def _read_document(
    resolution: Resolution, profile: Profile | None = None
) -> tuple[Document, tuple[Problem, ...], str | None]:
    """Run the source's adapter.

    Returns the document, what the adapter couldn't map, and the name of a PDF's profile.
    """
    if resolution.tier not in ("latex", "jats", "pdf") or resolution.path is None:
        template = _MISSING_ADAPTERS.get(resolution.tier or "ml", "no source for {input}")
        raise ConvertError(template.format(input=resolution.input))
    try:
        if resolution.tier == "latex":
            result = convert_latex(resolution.path)
            return result.document, result.problems, None
        if resolution.tier == "jats":
            result = convert_jats(resolution.path)
            return result.document, result.problems, None
        result = read_pdf(resolution.path, profile=profile)
        return result.document, result.problems, result.profile
    except (LatexError, JatsError, LayoutError, NoProfileMatch, UnreadablePdfError) as error:
        raise ConvertError(str(error)) from error


def _read_evidence(resolution: Resolution, profile: Profile | None = None) -> SourceEvidence | None:
    """Read what the gate compares with. A source without any has its checks skipped, not failed."""
    if resolution.path is None:
        return None
    try:
        if resolution.tier == "latex":
            return read_latex_evidence(resolution.path)
        if resolution.tier == "jats":
            return read_jats_evidence(resolution.path)
        return read_evidence(resolution.path, profile=profile) if resolution.tier == "pdf" else None
    except (LatexError, JatsError, NoProfileMatch, UnreadablePdfError):
        return None


def _render_cover(doc: Document) -> bytes:
    try:
        return generate_cover(doc)
    except (BrowserUnavailableError, CoverLayoutError) as error:
        raise ConvertError(f"can't make the cover: {error}. Use --no-cover to skip it.") from error
