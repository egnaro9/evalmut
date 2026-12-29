"""Regression tests for defects found by an independent offline review of the 0.1.4 branch.

Most of these failed on the reviewed commit (0bcbbe4) and pass on the fix. The rest are guards:
they passed there too, and pin behaviour nothing else held. Two of them exist because a planted
regression went unnoticed by every other test: `textContent` swapped for `innerHTML` in the
replay page, and the manifest dropping its declared bars.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from evalmut.cli import main

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = str(ROOT / "demos" / "template.py")


def _code(argv) -> int:
    """main()'s exit code, whether it returns it or raises SystemExit with it."""
    try:
        return main(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1


def _w(tmp_path: Path, name: str, body: str) -> Path:
    f = tmp_path / name
    f.write_text(body, encoding="utf-8")
    return f


# ── weight 0 is a forced pass on every skip route ────────────────────────────

FP1 = """prompts: ['p {{x}}']
providers: [echo]
tests:
  - providerOutput: 'hello world'
    assert:
      - type: contains
        value: hello
  - vars: {x: [a, b]}
    providerOutput: 'hello world'
    assert:
      - type: llm-rubric
        value: polite
        weight: 0
  - providerOutput: 'hello world'
    options: {transform: 'output.toUpperCase()'}
    assert:
      - type: javascript
        value: 'true'
        weight: 0
  - assert:
      - type: contains
        value: hello
        weight: 0
  - providerOutput: {a: 1}
    assert:
      - type: equals
        value: x
        weight: 0.0
"""

FP2 = {"results": {"results": [
    {"testCase": {"assert": [{"type": "contains", "value": "hello"}]},
     "response": {"output": "hello world"},
     "gradingResult": {"componentResults": [
         {"assertion": {"type": "contains", "value": "hello"}, "pass": True}]}},
    {"testCase": {"assert": [{"type": "llm-rubric", "value": "polite", "weight": 0}]},
     "response": {"output": "x"}, "failureReason": 2},
    {"testCase": {"assert": [{"type": "llm-rubric", "value": "polite", "weight": 0}],
                  "options": {"transform": "output"}}, "response": {"output": "x"}},
    {"testCase": {"assert": [{"type": "contains", "value": "x", "weight": 0}]},
     "response": {"output": 7}},
]}}


def test_config_skip_routes_still_count_weight_zero_as_forced_pass(tmp_path, capsys):
    f = _w(tmp_path, "fp1.yaml", FP1)
    assert main(["run", str(f), "--short"]) == 1
    out, err = capsys.readouterr()
    assert "forced_pass=4" in out, (out, err)
    assert main(["run", str(f), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["promptfoo"]["forced_pass"] == 4


def test_export_skip_routes_still_count_weight_zero_as_forced_pass(tmp_path, capsys):
    f = tmp_path / "fp2.json"
    f.write_text(json.dumps(FP2), encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1
    out, _ = capsys.readouterr()
    assert "forced_pass=3" in out


def test_wildcard_prompt_filter_skip_counts_weight_zero(tmp_path, capsys):
    f = _w(tmp_path, "wc.yaml",
           "prompts: [{id: a, raw: 'hello a'}, {id: b, raw: 'hello b'}]\nproviders: [echo]\n"
           "tests:\n  - assert:\n      - type: contains\n        value: hello\n"
           "  - prompts: ['a*']\n    assert:\n      - type: llm-rubric\n        value: x\n"
           "        weight: 0\n")
    code = main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    if "forced_pass=" not in out:
        pytest.fail(f"wildcard route lost the forced pass: {out!r} {err!r}")
    assert code == 1


def test_forced_pass_reports_never_say_no_holes(tmp_path, capsys):
    f = _w(tmp_path, "w0.yaml",
           "prompts: ['hello there']\nproviders: [echo]\ntests:\n  - assert:\n"
           "      - type: contains\n        value: hello\n"
           "      - type: llm-rubric\n        value: polite\n        weight: 0\n")
    assert main(["run", str(f)]) == 1
    out = capsys.readouterr().out
    assert "holes none" not in out and "handled correctly" not in out
    assert "forced pass" in out.lower()
    h = tmp_path / "r.html"
    assert main(["run", str(f), "--html", str(h)]) == 1
    page = h.read_text(encoding="utf-8")
    assert "No holes found" not in page
    assert "forced pass" in page.lower()


# ── lm-eval include: only bounded regular files ──────────────────────────────

LM_ROW = {"doc_id": 0, "target": "ok", "arguments": [["l1", {"until": ["\n\n"]}]],
          "resps": [["  OK \n"]], "filtered_resps": ["ok"], "filter": "none",
          "metrics": ["exact_match"], "exact_match": 1.0}


def _lm_run(tmp_path, task_body: str, rows=None, timeout=20):
    task = _w(tmp_path, "t.yaml", task_body)
    samples = tmp_path / "s.jsonl"
    samples.write_text("".join(json.dumps(r) + "\n" for r in (rows or [LM_ROW])), encoding="utf-8")
    return subprocess.run([sys.executable, "-m", "evalmut.cli", "run", str(samples),
                           "--lmeval-task", str(task), "--json"],
                          capture_output=True, text=True, timeout=timeout, cwd=str(tmp_path))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_lmeval_include_of_a_fifo_is_refused_not_a_hang(tmp_path):
    os.mkfifo(tmp_path / "inc.fifo")
    p = _lm_run(tmp_path, "include: inc.fifo\ntask: x\noutput_type: generate_until\n")
    assert "not a regular file" in p.stdout + p.stderr


@pytest.mark.skipif(not os.path.exists("/dev/zero"), reason="needs /dev/zero")
def test_lmeval_include_of_dev_zero_is_refused(tmp_path):
    p = _lm_run(tmp_path, "include: /dev/zero\ntask: x\noutput_type: generate_until\n")
    assert "not a regular file" in p.stdout + p.stderr


def test_lmeval_include_size_and_depth_are_capped(tmp_path):
    from evalmut import lmeval
    big = tmp_path / "big.yaml"
    big.write_text("a: '" + "x" * (lmeval.MAX_TASK_BYTES + 10) + "'\n", encoding="utf-8")
    p = _lm_run(tmp_path, "include: big.yaml\ntask: x\noutput_type: generate_until\n")
    assert "larger than" in p.stdout + p.stderr
    for k in range(lmeval.MAX_INCLUDE_DEPTH + 2):
        _w(tmp_path, f"c{k}.yaml", f"include: c{k + 1}.yaml\nk{k}: 1\n")
    _w(tmp_path, f"c{lmeval.MAX_INCLUDE_DEPTH + 2}.yaml", "end: 1\n")
    p = _lm_run(tmp_path, "include: c0.yaml\ntask: x\noutput_type: generate_until\n")
    assert "deeper than" in p.stdout + p.stderr


def test_lmeval_diamond_include_is_not_a_cycle(tmp_path):
    """Guard: the include chain, not every file ever read, is what makes a cycle."""
    from evalmut.lmeval import _yaml_load_file
    _w(tmp_path, "base.yaml", "output_type: generate_until\n")
    _w(tmp_path, "l.yaml", "include: base.yaml\nl: 1\n")
    _w(tmp_path, "r.yaml", "include: base.yaml\nr: 1\n")
    top = _w(tmp_path, "top.yaml", "include: [l.yaml, r.yaml]\ntask: x\n")
    cfg = _yaml_load_file(top)
    assert cfg["l"] == 1 and cfg["r"] == 1 and cfg["task"] == "x"


@pytest.mark.parametrize("field,value", [
    ("arguments", 5), ("resps", 5), ("filtered_resps", {"a": 1}), ("filter", ["x"]),
    ("target", {"a": 1}),
])
def test_lmeval_wrong_typed_sample_field_is_a_counted_skip(tmp_path, field, value):
    bad = {**LM_ROW, "doc_id": 1, field: value}
    p = _lm_run(tmp_path, "task: x\noutput_type: generate_until\n", rows=[LM_ROW, bad])
    assert "Traceback" not in p.stderr, p.stderr
    d = json.loads(p.stdout)["lmeval"]
    assert any("wrong type" in k for k in d["skipped"]), d
    assert any(field in n for n in d["notes"]), d["notes"]


def test_lmeval_non_string_metric_name_is_counted(tmp_path):
    bad = {**LM_ROW, "doc_id": 1, "metrics": [{"a": 1}, "exact_match"]}
    p = _lm_run(tmp_path, "task: x\noutput_type: generate_until\n", rows=[LM_ROW, bad])
    assert "Traceback" not in p.stderr, p.stderr
    d = json.loads(p.stdout)["lmeval"]
    assert any("wrong type" in k for k in d["skipped"]), d


# ── JS regex backreferences and legacy octal escapes ─────────────────────────

_TABLE = json.loads((ROOT / "tests" / "data" / "js_regex_table.json").read_text(encoding="utf-8"))


def test_js_regex_table_agrees_with_node_or_is_skipped():
    """Every row was recorded from a real node (see `recorded_with`). A translation may decline
    (Unsupported), but when it translates it must agree with JS."""
    from evalmut.promptfoo import Unsupported, _utf16_units, translate_js_regex
    wrong = []
    for row in _TABLE["rows"]:
        try:
            rx = translate_js_regex(row["pattern"])
        except Unsupported:
            continue
        got = "T" if rx.search(_utf16_units(row["input"])) else "F"
        if got != row["js"]:
            wrong.append((row["pattern"], row["input"], row["js"], got))
    assert not wrong, wrong


@pytest.mark.parametrize("pattern,text,want", [
    ("(a)?b\\1", "b", True),       # group did not take part: JS matches the empty string
    ("(a)|b\\1", "b", True),
    ("^(a)?\\1$", "", True),
    ("(a)\\01", "a\u0001", True),  # \01 is a legacy octal, not a backreference
    ("(a)\\01", "aa", False),
    ("(a)\\2", "a\u0002", True),   # more than the group count: octal
    ("\\8", "8", True),
    ("(a)\\10", "a\u0008", True),
    ("(?<n>a)?b\\k<n>", "b", True),
    ("\\k<n>", "k<n>", True),      # no named group anywhere: \k is a literal k
])
def test_js_backreference_and_octal_translate(pattern, text, want):
    from evalmut.promptfoo import translate_js_regex
    assert bool(translate_js_regex(pattern).search(text)) is want


@pytest.mark.parametrize("pattern", ["\\1(a)", "(a\\1)", "(?:(a)|b)+\\1"])
def test_js_backreference_shapes_python_cannot_match_are_declined(pattern):
    from evalmut.promptfoo import Unsupported, translate_js_regex
    with pytest.raises(Unsupported):
        translate_js_regex(pattern)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_js_regex_table_matches_live_node():
    script = ("const t=JSON.parse(require('fs').readFileSync(0,'utf8'));"
              "console.log(JSON.stringify(t.map(r=>{try{return new RegExp(r.pattern).test(r.input)"
              "?'T':'F'}catch(e){return 'ERR'}})))")
    p = subprocess.run(["node", "-e", script], input=json.dumps(_TABLE["rows"]),
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [r["js"] for r in _TABLE["rows"]]


# ── wrong-typed promptfoo keys: counted skips with a note ────────────────────

@pytest.mark.parametrize("body,needle", [
    ("defaultTest: {options: [1,2]}\ntests: [{providerOutput: hi, assert: "
     "[{type: contains, value: hi}, {type: icontains, value: HI}]}]\n", "defaultTest.options"),
    ("providers: [echo]\nprompts: [p]\ntests: [{providers: 5, assert: "
     "[{type: contains, value: p}]}]\n", "providers"),
    ("providers: [echo]\nprompts: [p]\ntests: [{prompts: {a: 1}, assert: "
     "[{type: contains, value: p}]}]\n", "prompts"),
])
def test_wrong_typed_test_key_is_a_counted_skip(tmp_path, capsys, body, needle):
    f = _w(tmp_path, "c.yaml", body)
    main(["run", str(f), "--json"])
    d = json.loads(capsys.readouterr().out)["promptfoo"]
    assert d["assertions"] >= 1
    assert any("wrong type" in k for k in d["skipped"]), d
    assert any(needle in n for n in d["notes"]), d["notes"]


@pytest.mark.parametrize("body,needle", [
    ("providers: [echo]\nprompts: 5\ntests: [{assert: [{type: contains, value: p}]}]\n", "prompts is an int"),
    ("providers: [{id: echo, config: 5}]\nprompts: [p]\ntests: [{assert: [{type: contains, value: p}]}]\n",
     "config is not a mapping"),
])
def test_wrong_typed_top_level_key_is_noted_not_a_traceback(tmp_path, capsys, body, needle):
    f = _w(tmp_path, "c.yaml", body)
    main(["run", str(f), "--json"])
    d = json.loads(capsys.readouterr().out)["promptfoo"]
    assert any(needle in n for n in d["notes"]), d["notes"]


# ── YAML scalars resolve as promptfoo's js-yaml resolves them ────────────────

_YAML = json.loads((ROOT / "tests" / "data" / "jsyaml_scalars.json").read_text(encoding="utf-8"))


def _norm(v):
    import math
    if v is None:
        return ("null", None)
    if isinstance(v, bool):
        return ("boolean", str(v).lower())
    if isinstance(v, (int, float)):
        f = float(v)
        return ("number", "NaN" if math.isnan(f) else f)
    if isinstance(v, str):
        return ("string", v)
    return ("object", "date")


def test_yaml_scalars_match_recorded_js_yaml():
    """Recorded from js-yaml 5.5.0 with promptfoo's own load schema (tests/data/jsyaml_probe.cjs).
    `0b0`, `-0x0`, `0_0` and `1_0` are strings there, `!!int 0b0` is the number 0, and `1e400`
    is the string "1e400"."""
    from evalmut.promptfoo import load_yaml
    wrong = []
    for row in _YAML["rows"]:
        try:
            t, v = _norm(load_yaml("v: " + row["scalar"])["v"])
        except Exception:
            t, v = "ERR", None
        if row["t"] == "ERR":
            ok = t == "ERR"
        elif row["t"] == "number":
            want = {"NaN": "NaN", "Infinity": float("inf"), "-Infinity": float("-inf"),
                    "-0": 0.0}.get(row["v"])
            ok = t == "number" and v == (want if want is not None else float(row["v"]))
        elif row["t"] == "object":
            ok = t == "object"
        else:
            ok = (t, v) == (row["t"], None if row["t"] == "null" else row["v"])
        if not ok:
            wrong.append((row["scalar"][:40], row["t"], row["v"][:40], t, str(v)[:40]))
    assert not wrong, wrong


@pytest.mark.parametrize("weight,forced", [("!!int 0b0", True), ("0b0", False), ("-0x0", False),
                                            ("0_0", False), ("-.0", True), ("0", True)])
def test_weight_spellings_follow_js_yaml(tmp_path, capsys, weight, forced):
    f = _w(tmp_path, "w.yaml",
           "prompts: ['p']\nproviders: [echo]\ntests:\n  - providerOutput: 'hello world'\n"
           "    assert:\n      - type: contains\n        value: hello\n"
           f"      - type: llm-rubric\n        value: polite\n        weight: {weight}\n")
    main(["run", str(f), "--short"])
    assert ("forced_pass=1" in capsys.readouterr().out) is forced


@pytest.mark.skipif(not os.environ.get("EVALMUT_JSYAML_DIR") or shutil.which("node") is None,
                    reason="set EVALMUT_JSYAML_DIR to a directory with node_modules/js-yaml 5.5.0")
def test_yaml_scalar_table_matches_live_js_yaml():
    d = os.environ["EVALMUT_JSYAML_DIR"]
    p = subprocess.run(["node", str(ROOT / "tests" / "data" / "jsyaml_probe.cjs")],
                       input=json.dumps([r["scalar"] for r in _YAML["rows"]]),
                       capture_output=True, text=True, timeout=60, cwd=d,
                       env={**os.environ, "NODE_PATH": os.path.join(d, "node_modules")})
    assert p.returncode == 0, p.stderr
    got = json.loads(p.stdout)
    assert [(g["t"], g["v"]) for g in got] == [(r["t"], r["v"]) for r in _YAML["rows"]]


# ── replay page: run strings never reach innerHTML ───────────────────────────

_REPLAY_RUN = {"score": 0.5, "tally": {"caught": 1, "missed": 1}, "results": [
    {"case_name": "c <img src=x onerror=alert(1)>", "operator_id": "op <b>ZQX</b>",
     "family": "<i>f</i>", "polarity": "defect", "outcome": "missed",
     "detail": "<svg onload=alert(2)>", "mutant_preview": "<img src=y onerror=alert(3)>"},
    {"case_name": "plain", "operator_id": "garbage_answer", "family": "answer",
     "polarity": "defect", "outcome": "caught", "detail": "ok", "mutant_preview": "zxqfp"},
]}


def _replay_script() -> str:
    from evalmut.replay_html import render_replay_html
    page = render_replay_html(_REPLAY_RUN)
    m = re.search(r"<script>\n(.*?)</script>", page, re.S)
    assert m, "no inline script in the replay page"
    return page, m.group(1)


def _rhs(src: str, start: int) -> str:
    """The right-hand side of an assignment, up to the `;` or `}` that ends it, quote-aware."""
    out, q, i = [], None, start
    while i < len(src):
        c = src[i]
        if q:
            out.append(c)
            if c == "\\":
                out.append(src[i + 1]); i += 2; continue
            if c == q:
                q = None
        elif c in "'\"`":
            q = c; out.append(c)
        elif c in ";}":
            break
        else:
            out.append(c)
        i += 1
    return "".join(out)



def test_replay_innerhtml_only_ever_gets_string_literals():
    """Static: every innerHTML assignment in the page script is built from string literals only,
    and no other HTML sink appears. Swapping `textContent` for `innerHTML` in `el()` fails here."""
    _, js = _replay_script()
    for sink in ("outerHTML", "insertAdjacentHTML", "document.write", "createContextualFragment",
                 "DOMParser", "eval(", "new Function", "setHTML"):
        assert sink not in js, sink
    hits = [m.end() for m in re.finditer(r"\.innerHTML\s*=(?!=)", js)]
    assert hits, "expected the reset handler's literal innerHTML"
    literal = re.compile(r"^\s*'(?:[^'\\\n]|\\.)*'(?:\s*\+\s*'(?:[^'\\\n]|\\.)*')*\s*$")
    for h in hits:
        rhs = _rhs(js, h)
        assert literal.match(rhs), f"innerHTML gets a non-literal value: {rhs!r}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_replay_page_steps_never_put_run_text_into_html(tmp_path):
    """Behavioural: run the page's own script in node against a recording fake DOM, step every
    row, and fail if any run string is ever assigned to innerHTML."""
    page, js = _replay_script()
    data = re.search(r'<script id="d" type="application/json">(.*?)</script>', page, re.S).group(1)
    harness = r"""
const sinks=[];
function mk(tag){const e={tag,style:{setProperty(){},removeProperty(){}},children:[],className:'',
  _t:'',set textContent(v){this._t=String(v)},get textContent(){return this._t},
  set innerHTML(v){sinks.push(String(v))},get innerHTML(){return ''},
  replaceChildren(...k){this.children=k},append(...k){this.children.push(...k)},
  prepend(...k){this.children.unshift(...k)},onclick:null};return e;}
const els={};
const document={getElementById(id){if(id==='d')return{textContent:DATA};return els[id]||(els[id]=mk(id))},
  createElement:mk};
globalThis.document=document;
globalThis.setInterval=()=>1;globalThis.clearInterval=()=>{};
""" + "const DATA=" + json.dumps(data) + ";\n" + js + r"""
for(let k=0;k<5;k++)els['step'].onclick();
els['rst'].onclick();
for(let k=0;k<5;k++)els['step'].onclick();
process.stdout.write(JSON.stringify(sinks));
"""
    f = tmp_path / "h.js"
    f.write_text(harness, encoding="utf-8")
    p = subprocess.run(["node", str(f)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    sinks = json.loads(p.stdout)
    for s in sinks:
        for needle in ("onerror", "onload", "ZQX", "zxqfp", "plain", "garbage_answer"):
            assert needle not in s, (needle, s)


# ── manifest: every declared bar is part of the corpus identity ──────────────

_BAR_SUITE = """from gradecore import GradeInput, contains
from evalmut import EvalCase
suite = [EvalCase("n", contains("42"), GradeInput(text="the total is 42", expected="42"),
                  num_tol={tol}, tags=("presence_check",))]
"""


def test_manifest_check_fails_when_a_declared_bar_is_widened(tmp_path, capsys):
    """Behavioural: widening num_tol from 0.01 to 5.0 must fail `manifest --check`."""
    a = _w(tmp_path, "a.py", _BAR_SUITE.format(tol=0.01))
    assert main(["manifest", str(a)]) == 0
    m = tmp_path / "m.json"
    m.write_text(capsys.readouterr().out, encoding="utf-8")
    assert main(["manifest", str(a), "--check", str(m)]) == 0
    capsys.readouterr()
    b = _w(tmp_path, "b.py", _BAR_SUITE.format(tol=5.0))
    assert main(["manifest", str(b), "--check", str(m)]) == 1
    assert "CHANGED case 'n'" in capsys.readouterr().err


@pytest.mark.parametrize("bar,value", [
    ("judges", ("text", "expected")), ("num_tol", 0.5), ("content_required", True),
    ("tolerates", ("case",)), ("expected_trajectory", ("a",)), ("trajectory_threshold", 0.5),
    ("grader_family", "x"), ("verdict_channel", ("text",)), ("tags", ("t",)),
])
def test_every_declared_bar_moves_the_case_digest(bar, value):
    import dataclasses
    from gradecore import GradeInput, contains
    from evalmut import EvalCase
    from evalmut.manifest import DECLARED_BARS, case_digest
    assert bar in DECLARED_BARS
    base = EvalCase("n", contains("42"), GradeInput(text="42", expected="42"))
    assert case_digest(dataclasses.replace(base, **{bar: value})) != case_digest(base)


# ── diff and manifest --check refuse inputs of the wrong shape ───────────────

def _run_export(tmp_path, capsys, name="r.json"):
    suite = _w(tmp_path, "s.py", _BAR_SUITE.format(tol=0.01))
    main(["run", str(suite), "--json", "--all"])
    f = tmp_path / name
    f.write_text(capsys.readouterr().out, encoding="utf-8")
    return f


@pytest.mark.parametrize("payload,needle", [
    ({"results": {"results": []}}, "promptfoo results export"),
    ({"results": 5}, "not a list"),
    ({"results": [{}]}, "case_name"),
    ({"results": [{"case_name": "a", "operator_id": "o", "outcome": "won"}]}, "outcome"),
    ({"cases": [1], "corpus_sha256": "x"}, "manifest"),
    ([1, 2], "not an object"),
    ({"score": 1}, "no per-row results"),
    ({"results": [{"case_name": "a", "operator_id": "o", "outcome": "caught"}], "score": "1"},
     "score"),
])
def test_diff_refuses_a_wrong_shaped_export(tmp_path, capsys, payload, needle):
    good = _run_export(tmp_path, capsys)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(payload), encoding="utf-8")
    for args in ([str(good), str(bad)], [str(bad), str(good)]):
        assert _code(["diff", *args]) == 2
        err = capsys.readouterr().err
        assert needle in err and err.count("\n") == 1 and "Traceback" not in err, err


def test_diff_of_an_export_with_no_rows_says_so(tmp_path, capsys):
    good = _run_export(tmp_path, capsys)
    empty = tmp_path / "e.json"
    empty.write_text(json.dumps({"score": None, "results": []}), encoding="utf-8")
    assert main(["diff", str(good), str(empty)]) == 2
    assert "no result rows" in capsys.readouterr().err


@pytest.mark.parametrize("payload,needle", [
    ("RUN", "run export"),
    ({"manifest_version": 2}, "manifest_version"),
    ({"manifest_version": 1, "corpus_sha256": "zz", "case_count": 0, "cases": []}, "sha256"),
    ({"manifest_version": 1, "corpus_sha256": "0" * 64, "case_count": 1, "cases": [1]}, "cases entry"),
    ({"manifest_version": 1, "corpus_sha256": "0" * 64, "case_count": 3, "cases": []}, "case_count"),
    ({"manifest_version": 1, "corpus_sha256": "0" * 64, "case_count": 0, "cases": []}, "does not match"),
    ("not json at all", "cannot read manifest"),
])
def test_manifest_check_refuses_a_wrong_shaped_manifest(tmp_path, capsys, payload, needle):
    suite = _w(tmp_path, "s.py", _BAR_SUITE.format(tol=0.01))
    if payload == "RUN":
        f = _run_export(tmp_path, capsys)
    else:
        f = tmp_path / "m.json"
        f.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    capsys.readouterr()
    code = _code(["manifest", str(suite), "--check", str(f)])
    err = capsys.readouterr().err
    assert code == 2, err
    assert needle in err and "Traceback" not in err, err


# ── suite-code and grader contract errors are one line ───────────────────────

def test_grader_returning_a_float_is_a_baseline_failure_not_a_traceback(tmp_path):
    suite = _w(tmp_path, "g.py", "from gradecore import GradeInput\nfrom evalmut import EvalCase\n"
               "def f(inp): return 1.0\n"
               "suite = [EvalCase('a', f, GradeInput(text='42', expected='42'))]\n")
    p = subprocess.run([sys.executable, "-m", "evalmut.cli", "run", str(suite)],
                       capture_output=True, text=True, timeout=60)
    assert "Traceback" not in p.stderr, p.stderr
    assert "returned float, not a verdict" in p.stdout + p.stderr
    assert p.returncode == 1


@pytest.mark.parametrize("body,needle", [
    ("suite = [EvalCase(7, contains('42'), GradeInput(text='42', expected='42'))]", "case name"),
    ("suite = [5]", "not an EvalCase"),
    ("suite = [EvalCase('a', contains('42'), GradeInput(text='42', expected='42'))]*2",
     "two cases are named"),
])
@pytest.mark.parametrize("cmd", ["run", "witness", "manifest"])
def test_malformed_suite_items_are_one_line_errors(tmp_path, body, needle, cmd):
    suite = _w(tmp_path, "m.py", "from gradecore import GradeInput, contains\n"
               "from evalmut import EvalCase\n" + body + "\n")
    p = subprocess.run([sys.executable, "-m", "evalmut.cli", cmd, str(suite)],
                       capture_output=True, text=True, timeout=60)
    assert "Traceback" not in p.stderr, p.stderr
    assert needle in p.stderr and p.returncode != 0


# ── deeply nested JSON: Unsupported, not a broken grader or a lost file ──────

DEEP = "[" * 50000 + "]" * 50000


def test_deep_json_in_a_config_is_skipped_not_blamed_on_the_grader(tmp_path, capsys):
    f = _w(tmp_path, "d.yaml", "tests:\n  - providerOutput: '" + DEEP + "'\n    assert:\n"
           "      - type: is-json\n      - type: contains\n        value: '['\n")
    main(["run", str(f), "--json"])
    out = capsys.readouterr()
    d = json.loads(out.out)
    assert not d["baseline_failures"], d["baseline_failures"]
    assert any("nested deeper" in s["reason"] for s in d["promptfoo"]["skipped_detail"])


def test_deep_json_in_an_export_skips_that_assertion_only(tmp_path, capsys):
    row = {"testCase": {"assert": [{"type": "is-json"}, {"type": "contains", "value": "["}]},
           "response": {"output": DEEP},
           "gradingResult": {"componentResults": [
               {"assertion": {"type": "is-json"}, "pass": True},
               {"assertion": {"type": "contains", "value": "["}, "pass": True}]}}
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": {"results": [row]}}), encoding="utf-8")
    main(["run", str(f), "--json"])
    d = json.loads(capsys.readouterr().out)["promptfoo"]
    assert d["mirrored"] == 1
    assert any("nested deeper" in s["reason"] for s in d["skipped_detail"])


def test_is_json_accepts_an_integer_past_python_digit_limit():
    from evalmut.promptfoo import port_assertion
    from gradecore import GradeInput
    pa = port_assertion({"type": "is-json"}, {})
    assert pa.grader(GradeInput(text="1" * 5000)).passed


def test_float_values_stringify_like_js():
    from evalmut.promptfoo import _js_string
    assert _js_string(12345678901234567000.0) == "12345678901234567000"
    assert _js_string(1.5e17) == "150000000000000000"
    assert _js_string(-1e20) == "-100000000000000000000"


# ── CLI flags ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [
    ["run", TEMPLATE, "--html", ""], ["run", TEMPLATE, "--replay", " "],
    ["demo", "--html", ""], ["diff", "a.json", "b.json", "--html", ""],
])
def test_empty_output_path_is_an_error(argv, capsys):
    assert main(argv) == 2
    assert "needs a file path" in capsys.readouterr().err


def test_html_and_replay_on_the_same_file_is_an_error(tmp_path, capsys):
    f = str(tmp_path / "x.html")
    assert main(["run", TEMPLATE, "--html", f, "--replay", f]) == 2
    assert not os.path.exists(f)


def test_replay_without_all_writes_every_row(tmp_path, capsys):
    f = tmp_path / "r.html"
    main(["run", TEMPLATE, "--replay", str(f)])
    err = capsys.readouterr().err
    assert f.exists(), err
    page = f.read_text(encoding="utf-8")
    m = re.search(r'<script id="d" type="application/json">(.*?)</script>', page, re.S)
    assert m and json.loads(m.group(1))["steps"], "replay page has no steps"


def test_lmeval_flag_naming_the_same_kind_of_file_warns(tmp_path, capsys):
    s = tmp_path / "s.jsonl"
    s.write_text(json.dumps(LM_ROW) + "\n", encoding="utf-8")
    main(["run", str(s), "--lmeval-samples", str(s), "--short"])
    assert "--lmeval-samples ignored" in capsys.readouterr().err
    t = _w(tmp_path, "t.yaml", "task: x\noutput_type: generate_until\n")
    main(["run", str(t), "--lmeval-task", str(t), "--lmeval-samples", str(s), "--short"])
    assert "--lmeval-task ignored" in capsys.readouterr().err


def test_stamp_outside_a_checkout_says_so_instead_of_blank_and_dirty(tmp_path):
    from evalmut import stamp
    ev = stamp.evidence(tmp_path)
    assert ev["issuer_commit"] is None and ev["dirty"] is None
    assert "not a git checkout" in ev["source"]
    sub = tmp_path / "inner"
    sub.mkdir()
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    # Somewhere INSIDE an unrelated work tree is still not this package's checkout.
    assert stamp.evidence(sub)["issuer_commit"] is None


# ── the CI freshness gate can fail ───────────────────────────────────────────

def _freshness_script(workflow: str) -> str:
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
    for step in wf["jobs"]["bundle-freshness"]["steps"]:
        if "emit_vac.py" in (step.get("run") or ""):
            return step["run"]
    raise AssertionError(f"{workflow}: no bundle-freshness step runs emit_vac.py")


@pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None,
                    reason="needs git and bash")
@pytest.mark.parametrize("workflow", ["ci.yml", "publish.yml"])
def test_freshness_gate_fails_on_new_or_changed_artifacts(tmp_path, workflow):
    """Run the workflow's own gate script, as the runner's `shell: bash` does, in a scratch repo.
    The emitter line is replaced with a no-op; the test then plants what an emitter could leave."""
    script = _freshness_script(workflow)
    assert script.splitlines()[0].strip() == "python emit_vac.py"
    gate = script.replace("python emit_vac.py", ":", 1)
    repo = tmp_path / "r"
    for d in ("docs", "external", "vac", "evalmut"):
        (repo / d).mkdir(parents=True)
        (repo / d / "a.txt").write_text("a\n", encoding="utf-8")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, env=env,  # noqa: E731
                                    capture_output=True)
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "x")

    def gate_code() -> int:
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", gate],
                              cwd=repo, capture_output=True, env=env, timeout=60).returncode

    assert gate_code() == 0, "the gate fails a clean tree"
    (repo / "evalmut" / "a.txt").write_text("code edit\n", encoding="utf-8")
    assert gate_code() == 0, "the gate is scoped to docs, external and vac"
    for planted in ("vac/new.json", "docs/new.json", "external/new.json"):
        (repo / planted).write_text("{}\n", encoding="utf-8")
        assert gate_code() == 1, f"an untracked {planted} passed the gate"
        (repo / planted).unlink()
    (repo / "docs" / "a.txt").write_text("changed\n", encoding="utf-8")
    assert gate_code() == 1, "a changed committed artifact passed the gate"


def test_both_workflows_run_the_same_freshness_gate():
    assert _freshness_script("ci.yml") == _freshness_script("publish.yml")
