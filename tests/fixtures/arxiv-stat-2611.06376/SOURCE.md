# Fixture: arxiv-stat-2611.06376

`paper.tar.gz` is the source of arXiv:2611.06376v2, as arXiv serves it (`https://arxiv.org/e-print/2611.06376`), unmodified. Retrieved on 2026-12-19, SHA-256 `5489674c438fb948dbb74e6640a58ca1503d306b646d0daf512d6e7936276561`:

> Patricio S C (2026). An Exact Poisson Mixture Representation of Siler Remaining Life Expectancy. arXiv:2611.06376v2 [stat.AP], 7 Nov 2026.

The abstract page, <https://arxiv.org/abs/2611.06376>, lists the license as [Creative Commons Attribution 4.0 (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/). Checked on 2026-12-19. The source itself doesn't say so, so the tests take the license from the recorded arXiv metadata in `tests/recordings/arxiv-stat-metadata`.

Why it's a good fixture: an applied paper, in plain `article`, with figures as PDF files, a booktabs table in a file of its own, natbib citations, a footnote, and an appendix that starts every counter again as `S1`, `S2`, ...

Expected counts, read off the PDF, for the golden test (`tests/test_latex_fixtures.py`):

| | count |
|---|---|
| numbered display equations | 14 (1 to 9, S1 to S5) |
| figures | 4 (1 to 3, S1) |
| tables | 1 (S1) |
| numbered sections and subsections | 13 |
| references | 21 |
