"""`evalmut` — point it at an eval suite and see what its checks don't check.

    evalmut run path/to/suite.py        # run mutations, print the report
    evalmut run suite.py --json         # machine-readable results
    evalmut run suite.py --short        # one line, for CI
    evalmut run promptfooconfig.yaml    # a promptfoo config's deterministic assertions
    evalmut run results.json            # ...graded on a `promptfoo eval -o` export's outputs
    evalmut run samples.jsonl --lmeval-task t.yaml  # an lm-eval run's exact_match verdicts
    evalmut demo                        # 30 second try: a bundled sample suite, no setup
    evalmut operators                   # list the mined catalog, each with its provenance
    evalmut witness suite.py --json     # same rows, plus per-row proof the grader ran

A suite module exposes `suite` (a list of EvalCase) and optionally `operators`
(a list of MutationOperator; defaults to the full mined catalog).

Exit code: 0 if clean or only coverage-gaps; 1 if any vacuous / blind / brittle hole —
so a suite that stopped checking things fails CI the way a red test would.
"""
from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

from . import catalog, run
from .report import render, render_short
from .manifest import diff_against as manifest_diff, manifest_problem, suite_manifest
from .diff import diff_runs, export_problem, headline, score_delta, summarize
from .invocation_witness import render_witness_short, witness_payload
from .replay_html import render_replay_html
from .report_html import render_diff_html, render_html
from .runner import MutationResult


_ADAPTER = {}


def _write_output(path: str, text: str) -> None:
    """Write a report file, or exit with a one-line error.

    Never writes through a symlink (dangling or not) and never into a fifo, device or
    directory: a committed `report.html -> ../somewhere` must not let a CI run overwrite the
    link's target. An existing regular file is replaced, atomically, and that is said on
    stderr. The bytes go to a temp file in the same directory and `os.replace` swaps the
    directory entry, which replaces a link rather than following it even if one appears late.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    except OSError as e:
        sys.exit(f"evalmut: cannot write {path}: {e.strerror or e}")
    if st is not None and stat.S_ISLNK(st.st_mode):
        sys.exit(f"evalmut: {path} is a symlink; not writing through it")
    if st is not None and not stat.S_ISREG(st.st_mode):
        sys.exit(f"evalmut: {path} exists and is not a regular file; not writing it")
    d = os.path.dirname(path) or "."
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".evalmut-", suffix=".tmp", dir=d)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(tmp, 0o666 & ~mask)
        os.replace(tmp, path)
        tmp = None
    except OSError as e:
        sys.exit(f"evalmut: cannot write {path}: {e.strerror or e}")
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    if st is not None:
        print(f"evalmut: replaced the existing {path}", file=sys.stderr)


def _regular_file(path: str, what: str = "input") -> None:
    """Exit with a one-line error unless `path` is a readable regular file. A fifo would block
    the read forever, and a symlink loop raises from Path.resolve with a traceback."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        sys.exit(f"evalmut: no such {what} file: {path}")
    except (OSError, RuntimeError) as e:
        sys.exit(f"evalmut: cannot read {path}: {getattr(e, 'strerror', None) or e}")
    if not stat.S_ISREG(st.st_mode):
        sys.exit(f"evalmut: {path} is not a regular file")


def _read_json(path: str, what: str) -> dict:
    """A JSON object from `path`, or a one-line error with exit code 2 (an input error, so CI can
    tell it apart from the exit 1 that means a finding)."""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("not a regular file")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        print(f"evalmut: no such {what}: {path}", file=sys.stderr)
        raise SystemExit(2)
    except (OSError, RuntimeError, ValueError) as e:
        why = getattr(e, "strerror", None) or " ".join(str(e).split())
        print(f"evalmut: cannot read {what} {path}: {why}", file=sys.stderr)
        raise SystemExit(2)
    if not isinstance(data, dict):
        print(f"evalmut: {what} {path} is a JSON {type(data).__name__}, not an object",
              file=sys.stderr)
        raise SystemExit(2)
    return data


def _load_suite(path: str, lmeval_task=None, lmeval_samples=None):
    _ADAPTER.clear()
    _regular_file(path, "suite")
    for extra, what in ((lmeval_task, "--lmeval-task"), (lmeval_samples, "--lmeval-samples")):
        if extra and os.path.exists(extra):  # a missing one keeps the adapter's own message
            _regular_file(extra, what)
    p = Path(path).resolve()
    from .lmeval import is_lmeval_samples, is_lmeval_task, load_lmeval_any
    from .promptfoo import load_any
    if lmeval_samples and is_lmeval_samples(path):
        print(f"evalmut: --lmeval-samples ignored; {path} is itself the samples file "
              "(pass the task YAML with --lmeval-task)", file=sys.stderr)
    elif lmeval_task and is_lmeval_task(path):
        print(f"evalmut: --lmeval-task ignored; {path} is itself the task YAML "
              "(pass the samples file with --lmeval-samples)", file=sys.stderr)
    if (lmeval_task or lmeval_samples) and not (is_lmeval_samples(path) or is_lmeval_task(path)):
        flags = []
        if lmeval_task:
            flags.append("--lmeval-task")
        if lmeval_samples:
            flags.append("--lmeval-samples")
        print(f"evalmut: {' and '.join(flags)} ignored; {path} is not an lm-eval samples file "
              "or task YAML", file=sys.stderr)
    try:
        res = load_lmeval_any(path, lmeval_task, lmeval_samples)
        if res is None:
            res = load_any(path)
    except Exception as e:  # malformed adapter input should not dump a raw traceback either
        sys.exit(f"evalmut: error loading {path}: {type(e).__name__}: {' '.join(str(e).split())}")
    if res is not None:
        # A promptfoo config or results export: deterministic assertions become cases, the
        # rest are counted by reason on stderr.
        _ADAPTER["result"] = res
        for line in res.summary_lines():
            print(line, file=sys.stderr)
        return res.cases, None
    if p.suffix.lower() != ".py":
        sys.exit(f"evalmut: cannot load suite from {path}: it is not a promptfoo config (.yaml), a "
                 "promptfoo results export (.json with a results.results list), an lm-eval "
                 "samples file or task YAML, or a Python suite (.py)")
    spec = importlib.util.spec_from_file_location("_evalmut_suite", p)
    if spec is None or spec.loader is None:
        sys.exit(f"evalmut: cannot load suite from {path}")
    mod = importlib.util.module_from_spec(spec)
    # Let a suite import sibling modules (a suite.py next to a my_graders.py) and let it self-import:
    # register the module before exec so dataclasses / pickling resolve to this same object.
    sys.path.insert(0, str(p.parent))
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
        if not hasattr(mod, "suite"):
            sys.exit(f"evalmut: {path} must define `suite` (a list of EvalCase)")
        suite = list(mod.suite)
        operators = list(mod.operators) if hasattr(mod, "operators") else None
    except Exception as e:  # a raising import or a non-iterable `suite` shouldn't dump a raw traceback
        sys.exit(f"evalmut: error loading {path}: {type(e).__name__}: {e}")
    from .case import EvalCase
    for i, c in enumerate(suite, 1):
        if not isinstance(c, EvalCase):
            sys.exit(f"evalmut: {path}: suite item {i} is {type(c).__name__}, not an EvalCase")
        if not isinstance(c.name, str) or not c.name:
            sys.exit(f"evalmut: {path}: suite item {i} has name {c.name!r}; a case name must be a "
                     "non-empty string")
        if not callable(c.grader):
            sys.exit(f"evalmut: {path}: case {c.name!r} has a grader that is not callable")
    names = [c.name for c in suite]
    dup = next((n for n in names if names.count(n) > 1), None)
    if dup is not None:
        sys.exit(f"evalmut: {path}: two cases are named {dup!r}; names identify cases in diffs "
                 "and manifests, so they must be unique")
    return suite, operators


def _forced_pass() -> int:
    """weight-0 assertions in the adapter input that evalmut did not grade. Each one can
    never fail a promptfoo test, so each one is a vacuous check the run must not call clean."""
    return getattr(_ADAPTER.get("result"), "forced_pass", 0)


def _say_forced_pass(n: int) -> None:
    print(f"evalmut: {n} assertion(s) have weight 0 and were not graded by evalmut. promptfoo "
          "always passes them, so they can never fail a test: vacuous checks. Failing the gate.",
          file=sys.stderr)


def _result_dict(r: MutationResult) -> dict:
    d = dataclasses.asdict(r)
    d["polarity"] = r.polarity.value
    d["op_type"] = r.op_type.value
    d["outcome"] = r.outcome.value
    return d


def _cmd_run(args) -> int:
    suite, operators = _load_suite(args.suite, getattr(args, "lmeval_task", None),
                                   getattr(args, "lmeval_samples", None))
    report = run(suite, operators)
    replay_refused = False
    forced = _forced_pass()

    if args.json or args.html is not None or args.replay is not None:
        payload = {
            # None, not 1.0, when nothing was applied: Tally.score is arithmetic, Tally.scored
            # is the permission to publish it (see tests/test_zero_denominator.py).
            "score": report.score if report.total.scored else None,
            "tally": dataclasses.asdict(report.total),
            "holes": {
                "vacuous": [_result_dict(h) for h in report.vacuous],
                "blind": [_result_dict(h) for h in report.blind_spots],
                "error": [_result_dict(h) for h in report.errors],
                "brittle": [_result_dict(h) for h in report.brittle_spots],
                "coverage_gap": [_result_dict(h) for h in report.coverage_gaps],
            },
            "baseline_failures": [str(b) for b in getattr(report, "baseline_failures", ())],
            "results": [_result_dict(r) for r in report.results] if args.all else None,
            "forced_pass": forced,
        }
        if "result" in _ADAPTER:
            key = "lmeval" if type(_ADAPTER["result"]).__name__ == "LmevalResult" else "promptfoo"
            payload[key] = _ADAPTER["result"].to_dict()
        if args.replay:
            try:
                # The replay page steps through every row, so it always gets them, with or
                # without --all (which only controls whether --json prints them).
                rows = [_result_dict(r) for r in report.results]
                _write_output(args.replay, render_replay_html({**payload, "results": rows}))
            except ValueError as exc:
                # No rows to step through. Say why, and do not write a page that could be
                # read as a finished run. HTML and JSON, if also requested, still emit.
                print(f"evalmut: {exc}", file=sys.stderr)
                replay_refused = True
            else:
                print(f"wrote {args.replay}", file=sys.stderr)
                replay_refused = False
        if args.html is not None:
            _write_output(args.html, render_html(payload))
            print(f"wrote {args.html}", file=sys.stderr)
        if args.json:
            print(json.dumps(payload, indent=2))
        if args.short:
            print("evalmut: --short ignored with --json, --html or --replay", file=sys.stderr)
    elif args.short:
        line = render_short(report)
        if _forced_pass():
            line += f" forced_pass={_forced_pass()}"
        print(line)
    else:
        print(render(report, verbose=args.verbose, forced_pass=forced))

    if forced:
        _say_forced_pass(forced)

    # An empty suite, or one where no operator could apply, measured nothing. The report
    # above withholds the score. Fail the gate: a green exit would call that a pass.
    if report.total.applied == 0:
        if not args.json:
            print("evalmut: no mutations applied — the suite is empty or no case has a "
                  "mutable, gradeable field. Nothing was checked; this is not a pass.",
                  file=sys.stderr)
        return 1

    # CI gate: coverage-gaps alone do not fail (they name missing graders, not broken
    # ones); vacuous / blind / error / brittle do.
    serious = (report.vacuous or report.blind_spots or report.errors
               or report.brittle_spots)
    return 1 if (replay_refused or serious or forced
                 or getattr(report, "baseline_failures", ())) else 0


def _cmd_witness(args) -> int:
    """Run the suite with a per-row invocation witness on the grader.

    Same rows as `run`, with one extra requirement: a row is counted as an outcome only when the
    clean control and the defective form were both seen entering the grader the suite handed
    evalmut, and both behaved as the contract they ran under declares. Rows that cannot show that
    leave the headline denominator and are listed as INCOMPLETE with the reason.

    Exit code: 1 if any row is INCOMPLETE (evidence is missing and the number moved because of
    it), or on the same serious holes / baseline failures that fail `run`, or when no witnessed
    row supplied a denominator. Missing evidence is a failure, never a default, and a run that
    measured nothing is not a pass.
    """
    suite, operators = _load_suite(args.suite, getattr(args, "lmeval_task", None),
                                   getattr(args, "lmeval_samples", None))
    ops = tuple(operators) if operators is not None else catalog()
    payload = witness_payload(suite, ops)
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(render_witness_short(payload))
    holes = payload["holes"]
    serious = holes["vacuous"] or holes["blind"] or holes["error"] or holes["brittle"]
    # score is None when the witnessed population has no denominator. `run` already fails
    # that case. Witness must not exit 0 and let CI treat an empty suite as clean.
    unmeasured = payload["score"] is None
    forced = _forced_pass()
    if forced:
        _say_forced_pass(forced)
    return 1 if (unmeasured or payload["incomplete"] or serious or forced
                 or payload["baseline_failures"]) else 0


def _cmd_diff(args) -> int:
    """Compare two `evalmut run --json --all` exports."""
    old = _read_json(args.old, "run export")
    new = _read_json(args.new, "run export")
    for path, d in ((args.old, old), (args.new, new)):
        why = export_problem(d)
        if why:
            print(f"evalmut: {path} is not an evalmut run export: {why}", file=sys.stderr)
            return 2
    if not old["results"] or not new["results"]:
        empty = args.old if not old["results"] else args.new
        print(f"evalmut: {empty} has no result rows: that run applied no mutation, so there is "
              "nothing to compare (it is not a pass)", file=sys.stderr)
        return 2
    changes = diff_runs(old, new)
    counts = summarize(changes)
    line = headline(counts)
    scores = score_delta(old, new)
    if args.html:
        _write_output(args.html, render_diff_html(changes, counts, line, scores))
        print(f"wrote {args.html}", file=sys.stderr)
    else:
        print(line)
        if scores[2]:
            print(f"  note: {scores[2]}")
        for c in changes:
            print(f"  {c.label:18} {c.case} / {c.operator}  "
                  f"{c.before or 'absent'} -> {c.after or 'absent'}")
    # A disappearance is a finding, so it fails the gate: a suite that stopped asking is not a
    # suite that improved, and a green exit there would be the laundering this tool exists to stop.
    dodged = counts["no_longer_tested"] + counts["case_removed"]
    return 1 if (dodged or counts["regressed"] or counts["coverage_lost"]) else 0


def _cmd_manifest(args) -> int:
    """Emit, or verify against, the pinned fixture corpus for a suite."""
    suite, _ = _load_suite(args.suite, getattr(args, "lmeval_task", None),
                           getattr(args, "lmeval_samples", None))
    if args.check:
        committed = _read_json(args.check, "manifest")
        why = manifest_problem(committed)
        if why:
            print(f"evalmut: {args.check} is not an evalmut manifest: {why}", file=sys.stderr)
            return 2
        reasons = manifest_diff(committed, suite)
        if reasons:
            print(f"evalmut: {args.suite} is NOT the corpus pinned in {args.check}",
                  file=sys.stderr)
            for r in reasons:
                print(f"  {r}", file=sys.stderr)
            print("\n  A fixture edited after a run is a change of subject, not a change of "
                  "code. Re-pin deliberately if the edit is intended.", file=sys.stderr)
            return 1
        print(f"corpus matches {args.check} ({len(suite)} cases)")
        return 0
    print(json.dumps(suite_manifest(suite), indent=2))
    return 0


def _cmd_operators(args) -> int:
    ops = catalog()
    if args.json:
        print(json.dumps([
            {"id": o.id, "family": o.family, "polarity": o.polarity.value,
             "op_type": o.op_type.value, "field": o.field,
             "defect_shape": o.defect_shape, "real_origin": o.real_origin}
            for o in ops], indent=2))
        return 0
    print(f"evalmut — {len(ops)} mined operators (every one names the real defect it reproduces)\n")
    for o in sorted(ops, key=lambda x: (x.family, x.id)):
        print(f"  {o.id}  [{o.family} · {o.polarity.value} · {o.op_type.value} · {o.field}]")
        print(f"      shape : {o.defect_shape}")
        print(f"      mined : {o.real_origin}\n")
    return 0


def _sample_path() -> Path:
    from importlib.resources import files
    return Path(str(files("evalmut.samples").joinpath("weak_and_strong.py")))


def _cmd_demo(args) -> int:
    """Run the bundled sample suite. It pairs weak graders with strong ones on purpose, so a
    first run shows every hole class on a suite the user did not have to write."""
    sample = _sample_path()
    if args.copy is not None:
        if not str(args.copy).strip():
            sys.exit("evalmut: --copy needs a file path")
        ignored = [flag for flag, on in (("--json", args.json), ("--html", args.html),
                                         ("--short", args.short), ("--all", args.all),
                                         ("-v", args.verbose), ("--strict", args.strict)) if on]
        if ignored:
            print(f"evalmut: {', '.join(ignored)} ignored with --copy", file=sys.stderr)
        dest = Path(args.copy)
        try:
            # "x" is exclusive create: it refuses an existing file and a symlink (dangling
            # or not) without following the link and writing through it.
            with open(dest, "x", encoding="utf-8") as fh:
                fh.write(sample.read_text(encoding="utf-8"))
        except FileExistsError:
            sys.exit(f"evalmut: {args.copy} already exists; not overwriting it")
        except OSError as e:
            sys.exit(f"evalmut: cannot write {args.copy}: {e.strerror or e}")
        print(f"wrote {args.copy}. Edit it, then: evalmut run {args.copy} -v")
        return 0
    run_args = argparse.Namespace(suite=str(sample), json=args.json, short=args.short,
                                  all=args.all, verbose=args.verbose, replay=None,
                                  html=args.html)
    code = _cmd_run(run_args)
    if not (args.json or args.short):
        print("\nThis sample has holes on purpose (a rubber-stamp grader, a bare contains check,\n"
              "a presence-only JSON check). On your own suite, 'evalmut run' exits 1 on any\n"
              "vacuous, blind or brittle hole, so CI fails the way a red test would.\n"
              "  evalmut demo --copy my_suite.py   # start from this sample\n"
              "  evalmut run my_suite.py -v", file=sys.stderr)
    # The sample is meant to show holes, so a demo that ran is a success. --strict keeps the
    # run exit code for anyone wiring the demo into a smoke test.
    return code if args.strict else 0


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("evalmut")
    except Exception:  # running from a source tree that was never installed
        from . import __version__
        return __version__


def main(argv=None) -> int:
    _ADAPTER.clear()
    ap = argparse.ArgumentParser(prog="evalmut", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"evalmut {_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run mutations against a suite file")
    r.add_argument("suite", help="path to a Python file defining `suite`, a promptfoo "
                                 "config (.yaml/.yml), a promptfoo results export (.json), or an "
                                 "lm-eval samples file (.jsonl) or task YAML")
    r.add_argument("--lmeval-task", metavar="YAML",
                   help="(with an lm-eval samples .jsonl) the task YAML holding the metric and filter settings")
    r.add_argument("--lmeval-samples", metavar="JSONL",
                   help="(with an lm-eval task YAML) the `lm_eval --log_samples` output to read")
    r.add_argument("--json", action="store_true", help="machine-readable output")
    r.add_argument("--short", action="store_true", help="one line, for CI")
    r.add_argument("--all", action="store_true", help="(with --json) include every result, not just holes")
    r.add_argument("-v", "--verbose", action="store_true", help="per-grader table + mutant previews")
    r.add_argument("--replay", metavar="FILE",
                   help="write a watchable step-by-step replay of this run (carries script; "
                        "it always holds every row, so --all is not needed)")
    r.add_argument("--html", metavar="FILE",
                   help="write a standalone read-only HTML rendering of this run")
    r.set_defaults(fn=_cmd_run)

    dm = sub.add_parser("demo", help="30 second try: run a bundled sample suite, no setup")
    dm.add_argument("--copy", metavar="FILE", help="write the sample suite to FILE to start your own")
    dm.add_argument("--json", action="store_true", help="machine-readable output")
    dm.add_argument("--short", action="store_true", help="one line")
    dm.add_argument("--all", action="store_true", help="(with --json) include every result")
    dm.add_argument("-v", "--verbose", action="store_true", help="per-grader table + mutant previews")
    dm.add_argument("--html", metavar="FILE", help="write a standalone HTML rendering")
    dm.add_argument("--strict", action="store_true",
                    help="exit with the run's code (1, since the sample has holes) instead of 0")
    dm.set_defaults(fn=_cmd_demo)

    wt = sub.add_parser("witness", help="run with a per-row proof the grader was actually entered")
    wt.add_argument("suite", help="path to a Python suite, a promptfoo config or results export, "
                                 "or an lm-eval samples file (with --lmeval-task) or task YAML "
                                 "(with --lmeval-samples)")
    wt.add_argument("--lmeval-task", metavar="YAML",
                   help="(with an lm-eval samples .jsonl) the task YAML holding the metric and filter settings")
    wt.add_argument("--lmeval-samples", metavar="JSONL",
                   help="(with an lm-eval task YAML) the `lm_eval --log_samples` output to read")
    wt.add_argument("--json", action="store_true", help="machine-readable output (all rows)")
    wt.set_defaults(fn=_cmd_witness)

    o = sub.add_parser("operators", help="list the mined operator catalog")
    o.add_argument("--json", action="store_true")
    o.set_defaults(fn=_cmd_operators)

    m = sub.add_parser("manifest", help="emit or verify a suite's pinned fixture corpus")
    m.add_argument("suite", help="path to a Python suite, a promptfoo config or results export, "
                                "or an lm-eval samples file (with --lmeval-task) or task YAML "
                                "(with --lmeval-samples)")
    m.add_argument("--lmeval-task", metavar="YAML",
                   help="(with an lm-eval samples .jsonl) the task YAML holding the metric and filter settings")
    m.add_argument("--lmeval-samples", metavar="JSONL",
                   help="(with an lm-eval task YAML) the `lm_eval --log_samples` output to read")
    m.add_argument("--check", metavar="FILE",
                   help="verify the suite still matches this committed manifest (exit 1 if not)")
    m.set_defaults(fn=_cmd_manifest)

    d = sub.add_parser("diff", help="what changed between two run exports")
    d.add_argument("old"); d.add_argument("new")
    d.add_argument("--html", metavar="FILE", help="write a standalone HTML rendering")
    d.set_defaults(fn=_cmd_diff)

    # The report uses box-drawing / warning glyphs; on a non-UTF-8 stdout (Windows cp1252,
    # a redirected CI pipe) printing them would crash with UnicodeEncodeError and lose the
    # whole report. Degrade unrepresentable glyphs to a placeholder instead of dying.
    enc = (getattr(sys.stdout, "encoding", None) or "").lower()
    if enc not in ("utf-8", "utf8") and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    args = ap.parse_args(argv)
    for attr, flag in (("html", "--html"), ("replay", "--replay"), ("check", "--check"),
                       ("lmeval_task", "--lmeval-task"), ("lmeval_samples", "--lmeval-samples")):
        v = getattr(args, attr, None)
        if v is not None and not str(v).strip():
            print(f"evalmut: {flag} needs a file path", file=sys.stderr)
            return 2
    if getattr(args, "html", None) and getattr(args, "replay", None) and \
            os.path.abspath(args.html) == os.path.abspath(args.replay):
        print("evalmut: --html and --replay name the same file; one would overwrite the other",
              file=sys.stderr)
        return 2
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
