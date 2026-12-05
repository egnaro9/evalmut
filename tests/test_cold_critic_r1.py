"""Regression tests for defects an independent offline review found in 0.1.3.

Each test here failed on 0.1.3 (main 8281ce5) and passes on the fix.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from evalmut.cli import main


def _yaml(tmp_path: Path, name: str, body: str) -> Path:
    f = tmp_path / name
    f.write_text(body, encoding="utf-8")
    return f


# ── weight 0 on a type the adapter cannot mirror ─────────────────────────────

@pytest.mark.parametrize("atype", ["rouge-n", "llm-rubric", "javascript", "not-bleu",
                                   "contains-json"])
def test_weight_zero_on_an_unmirrored_type_is_vacuous_not_skipped(tmp_path, capsys, atype):
    # promptfoo forces pass: true for weight === 0 whatever the handler returns, so the
    # assertion can never fail a test. 0.1.3 skipped it as "not ported" and reported 100%.
    f = _yaml(tmp_path, "w0.yaml",
              "prompts: ['hello there']\nproviders: [echo]\ntests:\n"
              "  - assert:\n"
              "      - type: contains\n        value: hello\n"
              f"      - type: {atype}\n        value: hi\n        weight: 0\n")
    code = main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    assert code == 1, (out, err)
    assert "forced_pass=1" in out
    assert "weight 0" in err and "can never fail" in err
    assert "deterministic type not ported yet" not in err and "model-graded (needs" not in err


def test_weight_zero_forced_pass_shows_in_json_and_witness(tmp_path, capsys):
    f = _yaml(tmp_path, "w0.yaml",
              "prompts: ['hello there']\nproviders: [echo]\ntests:\n"
              "  - assert:\n"
              "      - type: contains\n        value: hello\n"
              "      - type: llm-rubric\n        value: polite\n        weight: 0.0\n")
    assert main(["run", str(f), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["promptfoo"]["forced_pass"] == 1
    assert main(["witness", str(f)]) == 1
    assert "can never fail" in capsys.readouterr().err


def test_weight_zero_on_an_invalid_assertion_is_still_skipped(tmp_path, capsys):
    # No type at all: promptfoo rejects it, so there is nothing that is forced to pass.
    f = _yaml(tmp_path, "w0bad.yaml",
              "prompts: ['hello there']\nproviders: [echo]\ntests:\n"
              "  - assert:\n"
              "      - type: contains\n        value: hello\n"
              "      - value: hi\n        weight: 0\n")
    main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    assert "promptfoo itself would reject" in err


# ── integers past 2**53 are not what promptfoo compares ──────────────────────

def test_an_integer_past_2_53_is_skipped_not_graded_as_a_different_check(tmp_path, capsys):
    # node: String(1234567890123456789) === "1234567890123456800", so promptfoo FAILS this
    # contains on the reference output. 0.1.3 built a case from str(v) and reported 100%.
    f = _yaml(tmp_path, "big.yaml",
              "prompts: ['order 1234567890123456789 shipped']\nproviders: [echo]\ntests:\n"
              "  - assert:\n      - type: contains\n        value: 1234567890123456789\n")
    main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    assert "past 2**53" in err or "unsupported feature" in err
    assert "100%" not in out


def test_an_integer_at_2_53_still_grades(tmp_path, capsys):
    n = 2 ** 53
    f = _yaml(tmp_path, "ok.yaml",
              f"prompts: ['order {n} shipped']\nproviders: [echo]\ntests:\n"
              f"  - assert:\n      - type: contains\n        value: {n}\n")
    main(["run", str(f), "--short"])
    _, err = capsys.readouterr()
    assert "1 mirrored" in err


# ── a wrong-typed key skips one test, not the whole file ─────────────────────

GOOD_TEST = ("  - description: good\n    providerOutput: hello there\n"
             "    assert:\n      - type: contains\n        value: hello\n")


@pytest.mark.parametrize("bad", ["options: 5", "options: [1, 2]", "metadata: [1]",
                                 "metadata: x"])
def test_config_wrong_typed_key_skips_that_test_only(tmp_path, capsys, bad):
    key = bad.split(":")[0]
    f = _yaml(tmp_path, "c.yaml",
              "prompts: ['p']\nproviders: [echo]\ntests:\n"
              f"  - description: bad\n    providerOutput: hello there\n    {bad}\n"
              "    assert:\n      - type: contains\n        value: hello\n" + GOOD_TEST)
    code = main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    assert "error loading" not in err and "Error" not in err, err
    assert f"t1 bad: {key} is a" in err and "test not read" in err
    assert "1 mirrored" in err  # the good test still ran
    assert code in (0, 1) and out.startswith("evalmut ")


def test_config_wrong_typed_default_metadata_is_named(tmp_path, capsys):
    f = _yaml(tmp_path, "c.yaml",
              "prompts: ['p']\nproviders: [echo]\ndefaultTest:\n  metadata: x\ntests:\n" + GOOD_TEST)
    main(["run", str(f), "--short"])
    err = capsys.readouterr().err
    assert "defaultTest.metadata is a str" in err and "error loading" not in err


def _row(**over):
    row = {"response": {"output": "hello there"},
           "testCase": {"description": "d", "assert": [{"type": "contains", "value": "hello"}]},
           "gradingResult": {"pass": True, "componentResults": [
               {"pass": True, "assertion": {"type": "contains", "value": "hello"}}]}}
    for k, v in over.items():
        if k.startswith("tc_"):
            row["testCase"][k[3:]] = v
        elif k == "components":
            row["gradingResult"]["componentResults"] = v
        else:
            row[k] = v
    return row


@pytest.mark.parametrize("over,name", [
    ({"response": 5}, "response is a int"),
    ({"response": "hi"}, "response is a str"),
    ({"vars": [1]}, "vars is a list"),
    ({"tc_vars": [1]}, "testCase.vars is a list"),
    ({"tc_options": 5}, "testCase.options is a int"),
    ({"tc_metadata": "x"}, "testCase.metadata is a str"),
    ({"gradingResult": "x"}, "gradingResult is a str"),
    ({"components": [1]}, "componentResults is not a list of objects"),
    ({"components": "x"}, "componentResults is not a list of objects"),
])
def test_export_wrong_typed_key_skips_that_row_only(tmp_path, capsys, over, name):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": {"results": [_row(**over), _row()]}}), encoding="utf-8")
    code = main(["run", str(f), "--short"])
    out, err = capsys.readouterr()
    assert "error loading" not in err, err
    assert f"r1 d: " in err and name in err and "not read" in err
    assert "1 mirrored" in err
    assert code in (0, 1) and out.startswith("evalmut ")


# ── witness paths do not depend on where the clone or the venv lives ─────────

def test_pkg_relative_ignores_parent_directories_named_like_the_packages(tmp_path, monkeypatch):
    import types
    from evalmut import invocation_witness as iw
    # A venv inside a clone named evalmut, as `git clone .../evalmut && python -m venv .venv`.
    site = tmp_path / "evalmut" / ".venv" / "lib" / "python3.12" / "site-packages"
    gc = site / "gradecore"
    gc.mkdir(parents=True)
    (gc / "__init__.py").write_text("")
    (gc / "graders.py").write_text("")
    em = tmp_path / "gradecore" / "src" / "evalmut"   # and a clone dir named gradecore
    em.mkdir(parents=True)
    (em / "__init__.py").write_text("")
    (em / "runner.py").write_text("")
    fake = {"gradecore": types.SimpleNamespace(__file__=str(gc / "__init__.py")),
            "evalmut": types.SimpleNamespace(__file__=str(em / "__init__.py"))}
    monkeypatch.setattr(iw.sys, "modules", {**iw.sys.modules, **fake})
    assert iw._pkg_relative(str(gc / "graders.py")) == "gradecore/graders.py"
    assert iw._pkg_relative(str(em / "runner.py")) == "evalmut/runner.py"
