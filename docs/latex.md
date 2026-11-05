# The LaTeX adapter

Most maths and quant-finance papers are on arXiv, with their source. It's the only source that keeps equations exact, so `offprint resolve` prefers it. `offprint.adapters.latex` turns it into the IR.

```sh
offprint resolve arXiv:2611.07303   # downloads and caches the source, and arXiv's metadata
offprint convert arXiv:2611.07303   # no network from here on
offprint convert paper.tar.gz       # a local source works too, but says nothing about its license
                                    # (also .tar, and a single .tex.gz)
```

## The stages

```
archive ─► one text ─► LaTeX pandoc reads ─► pandoc's tree ─► IR
         flatten.py      normalize.py         pandoc.py      blocks.py
```

Everything but `pandoc.py`, `snippets.py` and the PostScript figures is pure, so each rule has a test of a few lines of TeX.

- **Archive.** A tarball, or one gzipped `.tex`. It's read into memory and never extracted, so a member's name can't write anywhere. The main file is the one arXiv's `00README.json` names, or the likeliest whole document. A PDF-only submission never gets here: `resolve` moves on to the next tier.
- **Flatten.** Comments and hidden branches (`\iffalse`, `\newif` switches) out, `\input`, `\include`, `\subfile` and `\import` in.
- **Normalize.** Each step removes one reason why pandoc would hand back raw source or read something wrong: macros that open environments (`\be`), `\DeclarePairedDelimiter`, `\resizebox` around a table, `\subfloat`, `wrapfigure`, two-level table headers, etoolbox switches. Where pandoc would lose something, the step leaves a mark for the mapper.
- **Pandoc** parses it and expands the macros. If it gives up on a paper, the paper is read in parts, so that one odd construct costs only its paragraph, which `latex.unreadable_part` reports.
- **Blocks** maps the tree, counting as LaTeX does.

## Why pandoc

The issue (#11) asked for a comparison. All of it was done on nine recent arXiv papers, CC BY, in `article`, `amsart`, `amsproc` and IEEE's class.

| | pandoc 3.9 (chosen) | LaTeXML | A parser of our own |
|---|---|---|---|
| Install | A wheel of 25 to 36 MB, pinned in `uv.lock` | Perl and its libraries, no wheel | Nothing |
| Speed | 0.1 to 0.4 s a paper | Not measured here | |
| Structure | Sections, lists, theorems, tables, figures, citations | The same | All of it to write |
| Paper's own macros | Expanded, in maths too | Expanded | To write |
| What it doesn't know | Comes back as a raw node, so it can be reported | Marked as an error in its output | |
| Numbers | None | All of them | |
| File access | `--sandbox` allows none | No such switch | |

LaTeXML wasn't installed. It was judged by arXiv's own HTML pages, which it makes. It's the more complete tool, and the one to turn to if pandoc's reader becomes the limit.

The gap that matters is **numbers**, so `numbering.py` replays LaTeX's counters: `\numberwithin`, shared and aliased theorem counters, `\appendix`, `\tag`, `subequations`, renewed `\the...` formats. Compared with LaTeXML on six of those papers, every number of every equation, theorem, section, figure and table is the same.

The rules were then tried on 14 more CC BY papers from arXiv's maths listing, picked at random. All convert. What the first try got wrong there is now in the tests.

What a document class changes (IEEE's `II-A`, equations by chapter in a book) is data, in `classes.yaml`, like a publisher profile.

Pandoc is GPL-2.0-or-later and runs as a separate program. The wheel that carries it, `pypandoc-binary`, is MIT.

## What becomes what

| LaTeX | IR |
|---|---|
| `equation`, `multline` | One `Equation`, with its LaTeX. |
| `align`, `gather`, `eqnarray` | One `Equation` per number. Rows without one stay with the next that has it. `\intertext` becomes a paragraph. |
| Theorems, and anything from `\newtheorem` | Paragraphs with the role `statement`. The whole-theorem italics go, and emphasis inside stays. |
| `\paragraph` | Bold, at the start of its text. |
| `figure` | One `Figure` per image: `2`, `2.2`. A reference to a part still reads `2b`. PDF images are drawn as PNG. A float with several captions is several figures, as LaTeX counts them. |
| `table`, `longtable` | `Table`. The rows of a header with several levels join, column by column. One that pandoc can't read is drawn, and keeps its caption. |
| `\item[(H1)]`, `label=(\alph*)` | The label is in the item's text, where references to it can be matched. |
| `\part` | A heading without a number. |
| `algorithm`, `tikzpicture` and other drawings | A `Figure`, drawn by TeX if it's installed. |
| `\ref`, `\cref`, `\autoref`, `\eqref` | What LaTeX prints, with `\crefname` respected, as a `Cite`. |
| `\footnote`, `\thanks` | A numbered note at the end, until the IR has footnotes (#44). |
| A command nobody knows | Its arguments, read as usual, and a `latex.unknown_command` finding. |
| An environment nobody knows | Its content, read as usual. If that's a formula, it's drawn and `latex.unknown_formula` sends the paper to review, since a number in it isn't counted. |

### References

A `.bbl` is used if it's there: the entries and their labels are the paper's. Most new submissions only have a `.bib`, because arXiv runs BibTeX itself. Then pandoc formats the entries, in its default author-date style. So a paper that prints `[12]` may read `(Smith 2020)` in the book.

## Fragments drawn with TeX

`snippets.py` is the only code that runs TeX, and only for a fragment with no mapping, if `pdflatex` is installed. [`docs/equations.md`](equations.md) explains why equations don't use it.

The paper's preamble runs, so this is guarded: no shell escape, `openin_any=p` so that TeX can't open a file above its folder, a temporary folder with only the paper's files, and 60 seconds. Without TeX, the fragment is missing from the book and `latex.fragment_failed` sends it to review.

EPS figures need Ghostscript (`gs`), and the conversion stops without it.

## The QA evidence

`evidence.py` reads the source text on its own, without pandoc: what pandoc drops must show up as missing words or a missing number. On the nine papers and the two in `tests/recordings`, `coverage.words` is 0.997 or more.

It isn't fully independent:

- It shares `numbering.py` with the mapper. A number that both get wrong in the same way is only caught by the fixtures, whose numbers were read off the papers' PDFs.
- It starts from the flattened and normalized text. What those two steps lose, it can't miss. They are pure functions with a test for each rule for that reason.

## Known limits

- Plain TeX and LaTeX 2.09 papers aren't supported.
- Conditions whose value isn't in the source, such as `\ifx` and `\ifdefined`, are pandoc's to decide.
- A theorem that only a missing class declares is numbered 1, 2, 3, and reported.
- Two floats that print the same number are told apart as `1` and `1 [2]`.
- Authors are kept only if every one reads like a name. Otherwise the registry's are used, so a local source may end up with none.
- `trim` and `clip` on `\includegraphics` are ignored: the whole image is shown.
- An inline image becomes `[image]`, since the IR has none.
