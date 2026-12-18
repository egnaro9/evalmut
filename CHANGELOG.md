# Changelog

## 0.1.4 (date set on release)

Fixes from independent offline reviews of 0.1.3.

Forced passes are never reported as clean.

- An assertion with `weight: 0` is counted as `forced_pass` (in `--short`, `--json` and the HTML report) whenever evalmut does not grade it: a model-graded, script or not-yet-ported type, and also every assertion in a test evalmut skips whole (array vars, `transform` or `postprocess`, an object `providerOutput`, a wildcard prompt filter, no reference output) and in an export row with no string output, a provider error or a transform. `run` and `witness` exit 1 when it is not zero. promptfoo always passes such an assertion, and 0.1.3 skipped it and could report 100%.
- The text report prints a `forced pass` line and never says `holes none` next to one. The HTML report leads with the forced-pass count instead of "No holes found".

promptfoo adapter.

- JS regex backreferences translate as JS runs them: a backreference to a group that did not take part matches the empty string (`(a)?b\1` matches `b`). A backreference past the group count is a legacy octal escape (`(a)\2` is U+0002, `\01` is U+0001), `\8` and `\9` are the digits, and `\k` with no named group in the pattern is the letter `k`. Shapes Python cannot match the JS way (a backreference before its group closes, or to a group inside a repeated group or a lookbehind) are skipped as unsupported. `tests/data/js_regex_table.json` holds 105 patterns recorded from node 24.
- YAML scalars were checked against js-yaml 5.5.0, the version promptfoo pins, with promptfoo's own load schema: 96 spellings are in `tests/data/jsyaml_scalars.json`. `0b0`, `-0x0`, `0_0` and `1_0` were already strings, as in js-yaml. Changed: `!!int 0b0` and a signed `!!int -0x1F` now read as numbers, `1e400` stays the string it was written as, and an explicit `!!int` or `!!float` that js-yaml refuses is a YAML error.
- An integer assertion value past 2**53 is skipped as an unsupported feature, because promptfoo compares the rounded JS Number, not the digits in the file. A float at or above 1e16 prints as JS `String()` prints it (`12345678901234567000`, not `12345678901234567168`).
- `is-json` output nested deeper than Python's parser can follow is skipped as unsupported, in a config and in an export, instead of reading as a grader that fails its own reference or ending the whole export. An integer of more than 4300 digits is valid JSON, as in JS.
- A wrong-typed key in a config test or `defaultTest` (`options`, `metadata`, `assert`, `vars`, a `prompts` or `providers` filter that is not a list of strings) skips that test and counts each of its assertions under "the test has a key of the wrong type", with a note naming the key. A wrong-typed export row (`response`, `vars`, `testCase.vars`, `testCase.options`, `testCase.metadata`, `gradingResult`, or a `componentResults` that is not a list of objects) is skipped and counted the same way. A top-level `prompts` that is not a list or string, or a provider `config` that is not a mapping, is noted and the echo provider is not modelled. None of these end the file with a leaked exception.

lm-eval adapter.

- A task YAML and every `include:` target must be a regular file of at most 1 MiB; an include chain deeper than 16 files or a tree of more than 64 files is refused. Before, an include of a fifo hung and an include of `/dev/zero` filled memory. Two includes of the same base file are no longer called a cycle.
- A sample whose `filter` is not a string, whose `arguments`, `resps` or `filtered_resps` is not a list, whose `target` is not a string, number or list of strings, or whose recorded `exact_match` is NaN or infinite is skipped and counted with a note. A metric name that is not a string is counted, and an `exact_match` that is not a number is skipped.

Commands and output files.

- `evalmut diff` checks both inputs are `evalmut run --json --all` exports (rows with string `case_name` and `operator_id` and a known `outcome`, a numeric or null `score`). A promptfoo results export, a manifest, or any other shape is a one-line error with exit 2. An export with no rows says that run applied nothing.
- `evalmut manifest --check` checks the file is a manifest (version 1, sha256 digests, a `case_count` that matches, a `corpus_sha256` that matches its own case digests). A run export passed as a manifest is a one-line error with exit 2.
- A missing, unparseable or non-object file given to `diff` or `manifest --check` is a one-line error with exit 2.
- A Python suite whose item is not an `EvalCase`, whose case name is not a non-empty string, whose grader is not callable, or with two cases of the same name is a one-line error. A grader that returns something without `.passed` is a baseline failure naming the type, not a traceback.
- `--replay` always writes every row, so it works without `--all`.
- `--html`, `--replay` and `diff --html` refuse a symlink (dangling or not) and anything that is not a regular file, write atomically, and say on stderr when they replace an existing file. Only the last path component is checked (see the README).
- An empty `--html`, `--replay`, `--check`, `--lmeval-task` or `--lmeval-samples` is an error, as is giving `--html` and `--replay` the same file. `--lmeval-samples` with a samples file, or `--lmeval-task` with a task YAML, warns that it was ignored.
- `--json` is printed when `--html` is also given. `--short` with `--json`, `--html` or `--replay` warns that it was ignored.
- A fifo or other non-regular path is refused instead of hanging, and a symlink loop is a one-line error.
- A `.json` that is not a results export says what evalmut accepts. An lm-eval sample whose `exact_match` is not a number is skipped instead of ending the file.
- The replay page builds every card with `textContent`; its embedded JSON escapes `<`, `>`, `&`, U+2028 and U+2029. Before, a promptfoo test `description` holding `</script>` could run script in the replay page.
- Witness artifacts name package files from the imported package's own directory, so they no longer change when the clone or the venv lives under a directory named `evalmut` or `gradecore`. Run from an installed package rather than a git checkout, the stamp records `issuer_commit: null`, `dirty: null` and says why, instead of a blank commit and a dirty tree.
- New `evalmut --version`.
- The sdist no longer ships `tests/`, which could not run outside a clone.

CI.

- Every action in every workflow is pinned by commit SHA, and the two download-artifact uses name the same release. Build tooling (`build`, `packaging`) and `pytest` are pinned. A `wheel-smoke` job installs the built wheel and checks the demo exit codes. `ci.yml` runs with `contents: read` and does not persist the checkout token. `notes.yml` runs its third-party installs with a read-only token and no persisted credentials, and pushes findings from a separate job that installs nothing.
- A test runs the freshness gate script from `ci.yml` and `publish.yml` in a scratch repository and requires it to fail on an untracked or changed artifact.

## 0.1.3

Hardening from the 0.1.2 review, plus a fix for `weight: 0` in the promptfoo adapter.

- A promptfoo assertion with `weight: 0` is now treated as promptfoo treats it (`src/assertions/index.ts` `applyAssertionWeight`: `weight === 0` forces `pass: true`). In JavaScript that is numeric 0 and 0.0, not the string `"0"` and not `false`; those semantics come from the promptfoo source and are covered by tests. evalmut flags a zero-weight assertion as vacuous instead of reporting a perfect catch rate. The 0.1.2 bug: a `contains` check with `weight: 0` reported 100% / holes none while promptfoo 0.127.0 passed garbage. The oracle fixture gained weight values 0, 0.0 and 1 across 5 assertion types (contains at 0, 0.0 and 1, plus not-contains, equals, regex, and is-json at weight 0; 413 verdicts recorded from promptfoo 0.127.0). The fixture is now 46 assertions by 59 outputs, 2,714 verdicts.
- YAML alias trees no longer explode `_join_surrogates`: the walk is skipped when the file has no UTF-16 surrogate escapes, and is memoized by `id()` when it does. A ~1.5 KB nested-alias file finishes quickly. The escape detector now also matches 8-digit `\U0000D83D`-style escapes, so a contains check against a surrogate-pair spelling of an emoji grades as it did in 0.1.2.
- Module-level adapter state is cleared at the start of each `main()` / suite load, so a second `evalmut` call in the same process cannot inherit a previous promptfoo or lm-eval payload.
- A promptfoo `assert:` or `vars:` (or a results-export `testCase.assert`) that is not a list or mapping is noted and that test is not read, instead of a `TypeError`.
- `evalmut demo --copy` uses exclusive create (`open(..., "x")`), refuses an empty path, and will not follow a dangling symlink and write through it.
- `--lmeval-task` / `--lmeval-samples` on a file that is not an lm-eval input, and `--json` / `--html` / `-v` with `demo --copy`, now warn that they were ignored. `witness` and `manifest` help text names the same inputs as `run`, and both accept the lm-eval flags.
- `--html` (and `--replay`) into a missing directory is a one-line `evalmut:` error.
- CI and publish workflows pin `actions/checkout` and `actions/setup-python` by commit SHA. The publish build job runs `evalmut demo --strict` from the built wheel.


## 0.1.2

A 30 second first run, and two adapters so evalmut runs on checks you already have.

`evalmut demo` runs a bundled sample suite.

- `evalmut demo` runs a sample suite shipped inside the package, so a fresh `pip install evalmut` can show a real report with no suite of your own. `demos/` is not in the wheel, so before this the first run needed a clone.
- `evalmut demo --copy FILE` writes the sample to start from. It refuses to overwrite an existing file.
- The demo exits 0, since its holes are intentional. `--strict` keeps the run exit code. `evalmut run` is unchanged.

`evalmut run` reads promptfoo configs and results exports.

- `evalmut run promptfooconfig.yaml` turns each deterministic promptfoo assertion into a case whose grader mirrors promptfoo's handler (`equals`, `contains`, `icontains`, `contains-any`, `contains-all`, `icontains-any`, `icontains-all`, `starts-with`, `regex`, `levenshtein`, `is-json` without a schema, `word-count`, and their `not-` forms). A test whose assertions are all mirrored also gets one whole-test case.
- Reference outputs come only from what promptfoo would grade: `providerOutput`, the rendered prompt under the `echo` provider, an `equals` value, or `evalmut run results.json` on a `promptfoo eval -o` export. With an export, each port is checked against promptfoo's recorded verdict first; a disagreement is left out and counted.
- Model-graded, script and not-yet-ported assertions, and unsupported features (`transform`, `file://` values, schemas, Nunjucks beyond `{{ var }}`), are skipped and counted by reason. Nothing calls a model or the network.
- The ports match 2,301 verdicts recorded from promptfoo 0.127.0, including JS regex edges (`$` before a trailing newline, `.` and U+2028, `\s` and `\d` ranges) and astral characters.
- New optional extra `evalmut[promptfoo]` (PyYAML). YAML scalars are read with the YAML 1.2 core schema, as promptfoo's js-yaml does (`yes` stays a string).

`evalmut run` also reads lm-evaluation-harness runs.

- `evalmut run samples_<task>.jsonl --lmeval-task task.yaml` (or `evalmut run task.yaml --lmeval-samples samples.jsonl`) turns each `exact_match` verdict from an `lm_eval --log_samples` run into a case whose grader mirrors lm-eval: `exact_match` with `ignore_case`, `ignore_punctuation`, `ignore_numbers`, `regexes_to_ignore`, the `generate_until` gold handling, and the `regex`, `take_first`, `remove_whitespace`, `lowercase`, `uppercase` and `map` filters.
- References are responses lm-eval itself scored as passing. Every port is checked against the recorded verdict and the recorded filter result first; a disagreement is left out and counted.
- Every other metric, other filters, `process_results`, `doc_to_choice`, `hf_evaluate` and repeats are skipped and counted by reason. Nothing calls a model or the network.

Fixed: malformed adapter input no longer ends in a Python traceback.

- Invalid YAML, a tag PyYAML will not construct (such as `!!python/object`), a self-referencing alias, or a file that is not UTF-8 now ends with a one-line `evalmut:` error. PyYAML's safe loader was already in use, so no tag was ever executed.
- A promptfoo `tests:` that is not a list, and results-export rows that are not objects, are noted and not read.
- An lm-eval samples line that is not JSON, or not a JSON object, is an error naming the line. A missing `--lmeval-samples` file is an error. A task YAML that cannot be parsed mirrors nothing and says why, like any other unreadable task YAML.
- `evalmut demo --copy` into a directory that does not exist is an error instead of a traceback.
- The README's first-screen sample is now byte-exact `evalmut demo` output, and a test keeps it that way.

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
