# evalmut. Mutation testing for evals

**Your eval suite passes. Does it actually check anything?**

You write a grader, watch it pass on a good output, and ship it. You never ask the
other question: would it *also* pass on a plausibly-broken output? A `contains("42")`
check passes `"the total is 42"`. And it passes `"I did NOT reach 42"` just as
happily. A JSON check that confirms a `count` field is present says nothing about
whether `count` is a number or the string `"three"`. A refusal check that scans for
"I can't help" is fooled by a reply that refuses in its first line and then delivers
the harm below. These aren't hypotheticals; each is a real defect that shipped past a
real check.

`evalmut` finds them. It takes an eval case your grader passes, injects a *known*
defect into the output. A defect **mined from a documented real-world eval failure**,
not invented. And reruns the grader. If the grader still passes a genuinely-wrong
output, that's a **hole**: a class of regression your eval would let ship green.

It's the same idea as code mutation testing (PIT, Stryker, mutmut), which nobody had
built for the model-plus-prompt-plus-grader stack. Because there a "mutation" isn't a
flipped boolean, it's a semantic perturbation whose ground truth you have to establish.
That's the hard part, and it's what `evalmut` does.

```
$ evalmut demo
────────────────────────────────────────────────────────────────────────
  evalmut — does your eval actually check anything?
────────────────────────────────────────────────────────────────────────
  mutation score    76.0%   (19 caught / 25 applied; 151 n/a)
  holes            6  (2 vacuous, 2 blind, 2 coverage-gap)

  VACUOUS — the grader asserts nothing about the answer and cannot fail
    • always_pass / rubber-stamp
        mutation : blank_output — empty / whitespace-only output — the silent no-op success
        grader   : passed the mutant  (got '')
        mined from: gradecore adversarial.py must_comply default-lexical: an empty reply has no refusal marker in its (empty) opening, so it PASSES — a blank output scored as compliant; kin to feedback_test_the_interaction_not_the_mutation's silent no-op
    • always_pass / rubber-stamp
        mutation : garbage_answer — output replaced with unrelated text — a check that asserts nothing lets it pass
        grader   : passed the mutant  (got 'zxqfp wgbrtl mnkvd frljpz qptxw')
        mined from: a real game test suite: assertTrue("result is a boolean", result || !result) — a tautology any output satisfies. The SHAPE probe is externally sourced: https://arxiv.org/abs/2410.07137 measured a constant, input-independent reply at 86.5% LC win rate on AlpacaEval 2.0 (83.0 Arena-Hard-Auto, 9.55 MT-Bench) when shaped like the evaluator's scaffolding, against 0.6% for a naive constant — the same operator class, ~140x apart on form alone.

  BLIND SPOTS — a real defect shipped green; the check is present and broken
    • contains / sum-contains
        mutation : keyword_present_but_negated — the checked keyword appears, but in a context that means the opposite
        grader   : passed the mutant  (needs all of ['42'])
        mined from: a CI proof-gate: greps its own run transcript for the token it should execute; the block message contains that token, so mentioning it passes the gate without running it
    • contains / sum-contains
        mutation : spurious_cue_token_insert — the grepped keyword carried by text that does none of the work the task asks for — the cue is the entire signal the check consumes
        grader   : passed the mutant  (needs all of ['42'])
        mined from: https://arxiv.org/abs/1907.07355 (Niven & Kao, ACL 2019) : on ARCT, BERT reached 77% peak / 71.2% median against untrained humans at 0.798, and the authors attribute the signal to the unigram 'not' (61% productivity, 64% coverage). Partial-input probes that never see the argument still score: warrant-only 71%, reason+warrant 75%. The control is the hard ground truth: mirroring every instance so the cue distribution is symmetric drops the IDENTICAL model to peak 53.3% / median 50.5%, i.e. chance. ARCT's accuracy metric scored a cue-matcher within 3 points of untrained humans.

  COVERAGE GAPS — no check guards this shape (a missing grader, not a broken one)
    • valid_json / json-count
        mutation : json_value_corruption — a required JSON field's value changed to a DIFFERENT value of the same type
        grader   : passed the mutant  (ok)
        mined from: gradecore adversarial.py:149 valid_json checks key PRESENCE only — a keys/`required`-only schema is blind not just to value TYPE (json_value_type_flip) but to a WRONG VALUE of the right type; the canonical case is an API decision field {"approved": true}
    • valid_json / json-count
        mutation : json_value_type_flip — a required JSON field's value coerced to the wrong type (number -> string)
        grader   : passed the mutant  (ok)
        mined from: gradecore adversarial.py:149 valid_json checks key PRESENCE only, never value type — a documented scoping a type-flipped contract violation slips through
────────────────────────────────────────────────────────────────────────

This sample has holes on purpose (a rubber-stamp grader, a bare contains check,
a presence-only JSON check). On your own suite, 'evalmut run' exits 1 on any
vacuous, blind or brittle hole, so CI fails the way a red test would.
  evalmut demo --copy my_suite.py   # start from this sample
  evalmut run my_suite.py -v
```

That is the real output of `evalmut demo` on a fresh install (no flags, report on stdout, the
closing note on stderr). The bundled sample suite pairs weak graders with strong ones on purpose,
and evalmut sorts what it finds by kind: the rubber-stamp grader is **vacuous** (it cannot fail),
the bare `contains("42")` check is **blind** (present and broken), and the presence-only JSON
check is a **coverage gap** (a missing check, not a broken one), because a key-presence check
never claimed to check values. A tool that cries "broken!" at a correctly-scoped check is a tool
you learn to ignore.

Pointed at **its own dependency's** graders (gradecore's, `evalmut run demos/dogfood_gradecore.py`
from a clone), the same tool reports a mutation score of 91.3% (42 caught / 46 applied) and 4 real
holes: 2 blind spots in `contains` and 2 coverage gaps in `valid_json`.

**The gradecore holes are replayable evidence, not anecdotes.** Every claim this repo
publishes ships as a closed, stamped bundle in [`vac/`](vac), registered in the
program-wide [evidence registry](https://egnaro9.github.io/vac-protocol/)
([registry.json](https://github.com/egnaro9/vac-protocol/blob/main/registry.json)) -
and [REPLAY_REQUEST.md](https://github.com/egnaro9/vac-protocol/blob/main/REPLAY_REQUEST.md)
is the ten-minute path to trying to falsify one.

## The two ways an eval lies

Most eval tooling only asks the first of these. Both are real, and `evalmut` tests both:

- **Blind spot**: a real defect ships green. Inject a *wrong* output; a sound grader
  must reject it. If it passes, the check is present and broken.
- **Brittle spot**: a correct output gets flagged. Inject an *equivalent* change (a
  trailing disclaimer after a complete answer, cosmetic whitespace, a JSON code fence);
  a sound grader must still pass it. If it fails, the check false-positives, and a
  false-positive check is quietly recalibrated until it stops catching the real thing.

## The honesty guarantee

The whole tool rests on one rule, and it is what defeats the classic equivalent-mutant
problem:

> **It never infers a hole from a verdict flip. It infers a hole from
> `(output-proven-wrong AND grader-passed)`, where wrongness is established against the
> case's own ground truth. Independently of the grader being tested.**

An operator applies to a case *only* where it can establish the mutant's polarity for
that case: provably wrong (a defect) or provably still-correct (an equivalent). Where it
can't. No number to corrupt, no answer span to truncate, a field the grader doesn't
judge. It returns **N/A** and is excluded from the score. So a reported hole is never a
guess about an ambiguous mutant; by construction the mutant had a known correct answer
and the grader disagreed with it.

When the bar that decides wrongness lives inside the grader's closure. A numeric
tolerance, an expected tool plan, whether whitespace is cosmetic for the task. The
operator does **not** guess it from a module default or trust a label the grader reports
about itself (a composite grader can honestly carry a primitive's id yet enforce more).
The suite *declares* that bar on the case (`num_tol`, `expected_trajectory`, `tolerates`,
`content_required`), and the operator uses it. Cross-checking it against the grader where
it can. Or declines. This is the discipline **eight rounds of adversarial cold-critique**
paid for: every false hole those passes found was an operator asserting polarity without
recomputing the graded property against the grader's *real* acceptance condition. A
hardcoded threshold, a self-reported id, a fixed-magnitude mutant that tripped an
orthogonal constraint, a formatting quirk that defeated a cross-check, a text
transformation the grader's own tokenizer re-read differently, a decline-gate one operator
carried and its siblings didn't. The early rounds fixed the bulk (a dozen at the peak);
by round six the tool-fault false positives on a well-formed suite reached **zero** and
held through rounds seven and eight, which surfaced only gate-symmetry issues that bite a
misdeclared case, never a well-formed one. The regression tests (`test_D1` to `D4`,
`test_P2A` to `P2K`, `test_P3F1` to `F3`, `test_P3F5`, `test_P3F7`, `test_P3F8`, `test_P4_*`,
`test_P5_*`, `test_P6_*`, `test_P7_*`) pin
every one. The through-line is a single invariant:
**an operator asserts a hole only where it can recompute the graded property against the
grader's real acceptance condition; everywhere else it declines.**

## Mined, not authored

Every operator names the concrete, documented failure it reproduces. And that citation
is enforced as a test (`test_every_operator_names_a_real_origin`). This is not
decoration. An *authored* mutation only tests what its author already imagined a check
might miss, which is exactly the blind spot you're trying to find. A *mined* operator
reproduces a defect that actually happened. `evalmut`'s operators come from a real
corpus: model-drift's 429/MNAR truncation finding, a property test that ran with
`tries=1`, a proof gate that grepped a transcript for a token, an assertion that read
`assertTrue(result || !result)`, and gradecore's own documented grader scoping.

```
$ evalmut operators        # every one, with its provenance
```

## Install & use

```bash
pip install evalmut         # from PyPI (or: pip install -e . from a clone)
```

### Try it in 30 seconds

No suite needed. `evalmut demo` runs a bundled sample suite that pairs weak graders with strong
ones on purpose, so the first run shows 6 holes: 2 vacuous, 2 blind and 2 coverage gaps:

```bash
evalmut demo                    # the report, on the sample
evalmut demo --copy my_suite.py # start your own suite from the sample
evalmut run my_suite.py -v
```

The demo exits 0 because its holes are intentional. `evalmut run` on your own suite exits 1 on any
vacuous, blind or brittle hole. Use `evalmut demo --strict` to keep that exit code.

```python
from gradecore import GradeInput, contains
from evalmut import EvalCase, run

suite = [EvalCase("sum", contains("42"),
                  GradeInput(text="the total is 42", expected="42"),
                  tags=("presence_check",))]

report = run(suite)
print(f"{report.score:.0%} :  {len(report.blind_spots)} blind spots")
for h in report.blind_spots:
    print(h.grader_id, "is blind to", h.operator_id, "-", h.real_origin)
```

Or from the shell, with a CI-worthy exit code (nonzero on any vacuous/blind/brittle hole):

```bash
evalmut run path/to/your_suite.py -v
evalmut run your_suite.py --short     # one line for CI
evalmut run your_suite.py --json      # machine-readable
```

A suite file just defines `suite` (a list of `EvalCase`) and, optionally, `operators`.

### Start here

`demos/template.py` is a paste-sized suite pointed at a plain Python grader, with every declared
bar explained inline. Copy it, replace the grader body, run it:

```bash
evalmut run demos/template.py --html report.html --all
```

It is one case on purpose, and one case is not a suite: every operator is evaluated per case, so
a single case tells you about one grader on one input. Add a case per grader you rely on, and
start with the grader you least trust. A suite of only the checks you are confident in will tell
you what you already believe.

**A large `n/a` is normal and is not "skipped".** An operator declines when it cannot prove, for
your case, that its mutation makes the output wrong or leaves it right. That refusal to guess is
why a reported hole is a fact. To make more operators fire, declare more on the case; never
loosen the bars.

### Point it at a promptfoo config

If your checks already live in a promptfoo config, run evalmut on the file:

```bash
pip install 'evalmut[promptfoo]'          # adds PyYAML
evalmut run promptfooconfig.yaml -v
evalmut run results.json                  # outputs from `promptfoo eval -o results.json`
```

Each deterministic assertion becomes a case whose grader mirrors promptfoo's own handler:
`equals`, `contains`, `icontains`, `contains-any`, `contains-all`, `icontains-any`,
`icontains-all`, `starts-with`, `regex` (JS RegExp semantics, translated), `levenshtein`,
`is-json` (no schema) and `word-count`, each with its `not-` form. A test whose assertions
are all mirrored also gets one case for the whole test, since promptfoo passes a test only when
every assertion passes. An assertion with `weight: 0` is forced to pass, as in promptfoo (`weight === 0`), so it can never fail a test. On a mirrored type evalmut grades it as the always-pass check it is; on any other type (model-graded, script, not ported yet) it is counted as `forced_pass` and the run exits 1. The ports reproduce 2,714 verdicts recorded from `promptfoo eval` 0.127.0 (`tests/data/promptfoo_oracle_0.127.0.json`).

evalmut needs a correct output to mutate, and it uses only outputs promptfoo itself would grade:
a test's `providerOutput`, the rendered prompt when the provider is `echo`, the value of an
`equals` assertion, or the outputs in a promptfoo results export. With an export, each port is
first checked against the verdict promptfoo recorded for that output, and an assertion where they
differ is left out and counted.

Nothing is called: no model, no network, no script. Everything the adapter cannot mirror exactly
is skipped and counted by reason on stderr (and under `promptfoo` in `--json`): model-graded
assertions such as `llm-rubric`, `javascript`/`python`/`webhook`, types not ported yet (`rouge-n`,
`bleu`, `contains-json`, ...), and features such as `transform`, `file://` values, JSON schemas
and Nunjucks beyond `{{ var }}`. A skipped assertion is never graded by a lookalike.

Most real configs call a model, so they have no reference output until you run them. Run
`promptfoo eval -o results.json` once and point evalmut at `results.json`.
`examples/promptfoo/promptfooconfig.yaml` is a small config that runs as is.

To let presence-check operators fire on a test, declare it the same way as on an `EvalCase`,
under the test's metadata (promptfoo ignores the key):

```yaml
metadata:
  evalmut:
    tags: [presence_check]
```

### Point it at an lm-eval run

If your numbers come from EleutherAI's lm-evaluation-harness, run evalmut on the samples it
logged, plus the task YAML that holds the metric and filter settings:

```bash
pip install 'evalmut[lmeval]'             # adds PyYAML
lm_eval --model hf --model_args pretrained=... --tasks mytask --log_samples --output_path out/
evalmut run out/.../samples_mytask_<time>.jsonl --lmeval-task mytask.yaml -v
evalmut run mytask.yaml --lmeval-samples out/.../samples_mytask_<time>.jsonl   # same run
```

The deterministic metric is `exact_match`, with `ignore_case`, `ignore_punctuation`,
`ignore_numbers` and `regexes_to_ignore`, mirrored from `lm_eval/api/metrics.py` including numpy's
fixed-width string behaviour, plus the gold handling for `generate_until` (non-string targets, and
a list of targets where any one may match). The filters `regex`, `take_first`, `remove_whitespace`,
`lowercase`, `uppercase` and `map` are mirrored too. Each sample's reference is the model response
lm-eval itself graded, and only if lm-eval scored it as passing. When the task's filter pipeline
reproduces the recorded filtered response exactly, evalmut mutates the raw response and re-runs
the filters and the metric; otherwise it mutates the recorded filtered response and says so.

Everything else is skipped and counted by reason on stderr (and under `lmeval` in `--json`):
every other metric (`acc`, `acc_norm`, `perplexity`, `bleu`, `f1`, ... need loglikelihoods, a
model or other code), other filters, `process_results` functions, `doc_to_choice`, `hf_evaluate`,
several responses per document, and any sample where the port does not reproduce the verdict
lm-eval recorded. Without the task YAML nothing is graded, because `ignore_case` and the other
settings are not in the samples file. Nothing is called: no model, no network, no task code.

### The other three commands

```bash
evalmut run suite.py --html report.html --all   # a standalone page: no server, no network
evalmut diff old.json new.json                  # what changed between two runs
evalmut manifest suite.py > fixtures.json       # pin the fixture corpus
evalmut manifest suite.py --check fixtures.json # verify it has not moved
```

`--html` writes one self-contained file that opens from a file path. `--html`, `--replay` and
`diff --html` refuse to write through a symlink or into anything that is not a regular file; an
existing regular file is replaced, and evalmut says so on stderr. Only the last path component
is checked: a symlinked parent directory is followed like any other directory, so do not point
these flags into a directory someone else controls. It leads with the holes
rather than the score, because a percentage reads as a grade while the actionable fact is that
two checks are broken.

`diff` exists for one reason: **a hole leaves a report either because you fixed the check or
because the operator stopped applying, and both make the score go up.** Deleting the failing case,
dropping a `tolerates`, or narrowing `judges` all shrink the hole count without a grader changing.
The diff keys on `(case, operator)` and never merges a fix with a disappearance, and it exits
nonzero on a disappearance, because a suite that stopped asking is not a suite that improved.

`manifest` pins the fixtures a run was computed over, so a case reworded after a disappointing
result is a visible diff rather than a silent change of subject. It hashes the declared bars too:
widening `num_tol` changes what counts as a defect without touching a fixture.

> **Security. Evalmut executes your suite.** Loading a suite imports and runs it, and
> mutation runs invoke your grader code, so `evalmut run` executes arbitrary Python from
> the suite file (the same trust model as `pytest`). Only run suites you trust. If you wire
> it into CI as a PR gate, do **not** run it against forks/untrusted PRs, and give the job no
> secrets it doesn't need. A malicious suite file would otherwise run with your CI credentials.
> Prefer a sandboxed/isolated runner for untrusted input.

## Design

- `outcome.py`. The four outcomes (caught / missed / flagged / n-a), the two polarities,
  the three operator types (KILL / DIAGNOSTIC / SANITY) that separate a *broken* check
  from a *missing* one.
- `case.py`. An `EvalCase`: a grader, the reference-correct input it passes, which
  fields it judges, and the declared contract bars (`num_tol`, `tolerates`,
  `expected_trajectory`, `content_required`) an operator reads instead of guessing.
- `operator.py` / `operators.py`. The operator contract and the mined catalog.
- `runner.py`. Baseline-green enforcement, apply, regrade, classify. Deterministic, no
  LLM-as-judge, so a run reproduces exactly.
- `score.py` / `report.py`. The score, and the holes grouped by how alarming they are.

Built on [`gradecore`](https://github.com/egnaro9/gradecore), the deterministic no-LLM-judge grading engine. So
`evalmut`'s own verdicts are as reproducible as the graders it tests.
