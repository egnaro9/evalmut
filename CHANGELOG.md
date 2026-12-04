# Changelog

## Unreleased

- `evalmut demo` runs a sample suite shipped inside the package, so a fresh `pip install evalmut` can show a real report with no suite of your own. `demos/` is not in the wheel, so before this the first run needed a clone.
- `evalmut demo --copy FILE` writes the sample to start from. It refuses to overwrite an existing file.
- The demo exits 0, since its holes are intentional. `--strict` keeps the run exit code. `evalmut run` is unchanged.

## 0.1.1

An empty suite, and any run where no mutation applied, no longer reports a perfect score.

`Tally.score` is still 1.0 when the denominator is zero. That value is arithmetic, not a result. A renderer has to ask `Tally.scored` before publishing it.

- Plain text already said the mutation score was UNAVAILABLE. It also said the holes were none and that every applied mutation was handled correctly. It now says the holes were not measured, because nothing was applied.
- `--short` was already `NO-SCORE`. A measured run is unchanged.
- `--json` published `"score": 1.0`. It now publishes `null` when there is no denominator. A measured run still publishes a float. This matches `evalmut witness --json`, which already withheld the score.
- `--html` said "No holes found" and showed 100.0%. It now says "Nothing was measured" and shows the score as unavailable.
- `--replay` still refuses an export with no rows. When the reason is that nothing was measured, it says so and writes no page.
- `evalmut diff --html` renders a null score as unavailable. A numeric score still renders as a percentage.
- `evalmut witness` on a suite with no witnessed denominator now exits 1. Text and JSON already refused to print a percentage. The exit code was still 0, which a CI job reads as a pass.

A run with at least one applied mutation renders the same numbers as 0.1.0.
