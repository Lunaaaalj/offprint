# Fixture: arxiv-math-2611.07303

`paper.tar.gz` is the source of arXiv:2611.07303v2, as arXiv serves it (`https://arxiv.org/e-print/2611.07303`), unmodified. Retrieved on 2026-12-19, SHA-256 `74f491467d6944b7b4e5e0e09f9b77995d7cf0ea0283b77df50b5f55548c665e`:

> Awan S A, Miller S J, Nguyen L, Senger S and Wong E (2026). Gaps in the Most Frequent Sizes of Integer Sumsets. arXiv:2611.07303v2 [math.CO], 9 Nov 2026.

The abstract page, <https://arxiv.org/abs/2611.07303>, lists the license as [Creative Commons Attribution 4.0 (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/). Checked on 2026-12-19. The source itself doesn't say so, so the tests take the license from the recorded arXiv metadata in `tests/recordings/arxiv-math-metadata`.

Why it's a good fixture: it's all theorems and proofs. `amsart`, one file per section, equations numbered by section, 25 theorem-like blocks on shared counters, a `restatable` theorem that section 4 states again, `\DeclarePairedDelimiter`, 36 unnumbered `align*`, and a `.bib` with no `.bbl`. The archive also holds a Lean formalization in `anc/`, which the adapter must ignore.

Expected counts, read off the PDF, for the golden test (`tests/test_latex_fixtures.py`):

| | count |
|---|---|
| numbered display equations | 8 (3.1 to 5.3) |
| theorem-like blocks | 25 |
| numbered sections and subsections | 7 |
| references | 18 |
| figures, tables | 0 |
