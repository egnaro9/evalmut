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
    ({"response": 5}, "response is an int"),
    ({"response": "hi"}, "response is a str"),
    ({"vars": [1]}, "vars is a list"),
    ({"tc_vars": [1]}, "testCase.vars is a list"),
    ({"tc_options": 5}, "testCase.options is an int"),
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


# ── CLI input and output handling ────────────────────────────────────────────

TEMPLATE = str(Path(__file__).resolve().parent.parent / "demos" / "template.py")


def _export(tmp_path: Path, capsys, name="old.json") -> Path:
    main(["run", TEMPLATE, "--json", "--all"])
    out = capsys.readouterr().out
    f = tmp_path / name
    f.write_text(out, encoding="utf-8")
    return f


@pytest.mark.parametrize("body,why", [(None, "no such run export"),
                                      ("[1]", "not an object"),
                                      ("not json", "cannot read run export")])
def test_diff_bad_input_is_a_one_line_error_with_exit_2(tmp_path, capsys, body, why):
    f = tmp_path / "x.json"
    if body is not None:
        f.write_text(body, encoding="utf-8")
    with pytest.raises(SystemExit) as ex:
        main(["diff", str(f), str(f)])
    assert ex.value.code == 2
    err = capsys.readouterr().err
    assert why in err and "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_manifest_check_missing_file_is_a_one_line_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as ex:
        main(["manifest", TEMPLATE, "--check", str(tmp_path / "nope.json")])
    assert ex.value.code == 2
    assert "no such manifest" in capsys.readouterr().err


def test_diff_exits_1_when_a_missed_case_disappears(tmp_path, capsys):
    old = _export(tmp_path, capsys)
    data = json.loads(old.read_text(encoding="utf-8"))
    missed = [r for r in data["results"] if r["outcome"] == "missed"]
    assert missed, "the template is expected to have MISSED rows"
    gone = {r["case_name"] for r in missed}
    data["results"] = [r for r in data["results"] if r["case_name"] not in gone]
    data["results"] = data["results"] or [dict(missed[0], case_name="other", outcome="caught")]
    new = tmp_path / "new.json"
    new.write_text(json.dumps(data), encoding="utf-8")
    assert main(["diff", str(old), str(new)]) == 1
    assert main(["diff", str(old), str(old)]) == 0


def test_html_output_refuses_a_symlink_and_keeps_its_target(tmp_path, capsys):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious", encoding="utf-8")
    link = tmp_path / "link.html"
    link.symlink_to(victim)
    for flag in ("--html", "--replay"):
        with pytest.raises(SystemExit) as ex:
            main(["run", TEMPLATE, flag, str(link), "--all"])
        assert "symlink" in str(ex.value)
    assert victim.read_text(encoding="utf-8") == "precious"
    dangling = tmp_path / "dangling.html"
    dangling.symlink_to(tmp_path / "victim2.txt")
    with pytest.raises(SystemExit):
        main(["run", TEMPLATE, "--html", str(dangling)])
    assert not (tmp_path / "victim2.txt").exists()


def test_html_output_replaces_a_regular_file_and_says_so(tmp_path, capsys):
    f = tmp_path / "r.html"
    f.write_text("old", encoding="utf-8")
    main(["run", TEMPLATE, "--html", str(f)])
    assert f.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert "replaced the existing" in capsys.readouterr().err
    assert [p.name for p in tmp_path.iterdir()] == ["r.html"]  # no temp file left behind


def test_json_still_prints_when_html_is_also_requested(tmp_path, capsys):
    f = tmp_path / "r.html"
    main(["run", TEMPLATE, "--json", "--html", str(f)])
    out, err = capsys.readouterr()
    assert json.loads(out)["tally"]
    assert f.exists()


def test_short_with_json_says_it_was_ignored(capsys):
    main(["run", TEMPLATE, "--json", "--short"])
    out, err = capsys.readouterr()
    json.loads(out)
    assert "--short ignored" in err


def test_a_fifo_is_refused_instead_of_hanging(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("no fifos on this platform")
    f = tmp_path / "fifo.yaml"
    os.mkfifo(f)
    with pytest.raises(SystemExit) as ex:
        main(["run", str(f)])
    assert "not a regular file" in str(ex.value)


def test_a_symlink_loop_is_a_one_line_error(tmp_path):
    a, b = tmp_path / "a.yaml", tmp_path / "b.yaml"
    a.symlink_to(b)
    b.symlink_to(a)
    with pytest.raises(SystemExit) as ex:
        main(["run", str(a)])
    assert str(ex.value).startswith("evalmut: ")


def test_a_json_that_is_not_an_export_says_why(tmp_path):
    f = tmp_path / "r.json"
    f.write_text('{"hello": 1}', encoding="utf-8")
    with pytest.raises(SystemExit) as ex:
        main(["run", str(f)])
    assert "not a promptfoo config" in str(ex.value) and "results.results" in str(ex.value)


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as ex:
        main(["--version"])
    assert ex.value.code == 0
    assert capsys.readouterr().out.startswith("evalmut 0.")


def test_lmeval_non_numeric_exact_match_is_skipped_not_a_leaked_error(tmp_path, capsys):
    task = tmp_path / "t.yaml"
    task.write_text("task: t\noutput_type: generate_until\nmetric_list:\n"
                    "  - metric: exact_match\n", encoding="utf-8")
    s = tmp_path / "samples_t.jsonl"
    row = {"doc_id": 0, "target": "Paris", "resps": [["Paris"]], "filtered_resps": ["Paris"],
           "filter": "none", "metrics": ["exact_match"], "exact_match": "yes",
           "arguments": [["q", {"until": ["\n"]}]]}
    s.write_text(json.dumps(row) + "\n", encoding="utf-8")
    main(["run", str(s), "--lmeval-task", str(task), "--short"])
    err = capsys.readouterr().err
    assert "error loading" not in err and "could not convert" not in err
    assert "skipped, unsupported feature: 1" in err
