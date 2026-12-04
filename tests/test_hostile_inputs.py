"""Malformed adapter input must end in a one-line `evalmut:` error or a counted skip, never a
raw traceback, and never a graded case built from a guess."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("yaml")

from evalmut.cli import main  # noqa: E402

GOOD = {"doc_id": 0, "target": "Paris", "resps": [["Paris"]], "filtered_resps": ["Paris"],
        "filter": "none", "metrics": ["exact_match"], "exact_match": 1.0,
        "arguments": [["q", {"until": ["\n"]}]]}
TASK = "task: t\noutput_type: generate_until\nmetric_list:\n  - metric: exact_match\n"


def _exit_message(argv, capsys):
    with pytest.raises(SystemExit) as ei:
        main(argv)
    msg = ei.value.code
    assert isinstance(msg, str) and msg.startswith("evalmut: "), msg
    assert "Traceback" not in capsys.readouterr().err
    return msg


@pytest.mark.parametrize("name,body,needle", [
    ("bad.yaml", "tests: [\n  - foo: : :\n", "not valid YAML"),
    ("pyobj.yaml", "tests: !!python/object/apply:os.system ['echo hi']\n", "not valid YAML"),
    ("alias.yaml", "a: &a [*a]\n", "self-referencing YAML alias"),
])
def test_malformed_promptfoo_yaml_is_a_clean_error(tmp_path, capsys, name, body, needle):
    f = tmp_path / name
    f.write_text(body, encoding="utf-8")
    assert needle in _exit_message(["run", str(f)], capsys)


def test_non_utf8_promptfoo_file_is_a_clean_error(tmp_path, capsys):
    f = tmp_path / "binary.yaml"
    f.write_bytes(b"\xff\xfe\x00garbage\x80")
    assert "UTF-8" in _exit_message(["run", str(f)], capsys)


def test_tests_that_is_not_a_list_reads_no_tests(tmp_path, capsys):
    f = tmp_path / "p.yaml"
    f.write_text("prompts: ['x']\nproviders: [echo]\ntests: 5\n", encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1          # nothing measured, not a pass
    err = capsys.readouterr().err
    assert "tests is a int, not a list" in err and "Traceback" not in err


def test_results_export_rows_that_are_not_objects_are_skipped(tmp_path, capsys):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": {"results": [None, 1, "x"]}}), encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1
    err = capsys.readouterr().err
    assert "result row 1 is not a promptfoo result object" in err


@pytest.mark.parametrize("second_line,needle", [
    ("{oops", "line 2 is not JSON"),
    ("[1, 2]", "line 2 is not a JSON object"),
])
def test_malformed_lmeval_samples_line_is_a_clean_error(tmp_path, capsys, second_line, needle):
    s = tmp_path / "samples_t.jsonl"
    s.write_text(json.dumps(GOOD) + "\n" + second_line + "\n", encoding="utf-8")
    t = tmp_path / "t.yaml"
    t.write_text(TASK, encoding="utf-8")
    assert needle in _exit_message(["run", str(s), "--lmeval-task", str(t)], capsys)


def test_missing_lmeval_samples_is_a_clean_error(tmp_path, capsys):
    t = tmp_path / "t.yaml"
    t.write_text(TASK, encoding="utf-8")
    msg = _exit_message(["run", str(t), "--lmeval-samples", str(tmp_path / "nope.jsonl")], capsys)
    assert "cannot read lm-eval samples" in msg


@pytest.mark.parametrize("task_body", ["metric_list: [\n  - : :\n", "task: t\nfoo: !weird x\n"])
def test_unreadable_task_yaml_mirrors_nothing(tmp_path, capsys, task_body):
    s = tmp_path / "samples_t.jsonl"
    s.write_text(json.dumps(GOOD) + "\n", encoding="utf-8")
    t = tmp_path / "t.yaml"
    t.write_text(task_body, encoding="utf-8")
    assert main(["run", str(s), "--lmeval-task", str(t), "--short"]) == 1
    err = capsys.readouterr().err
    assert "task YAML could not be read" in err and "Traceback" not in err


def test_metrics_field_that_is_a_string_is_not_split_into_letters(tmp_path, capsys):
    s = tmp_path / "samples_t.jsonl"
    s.write_text(json.dumps({**GOOD, "metrics": "exact_match"}) + "\n", encoding="utf-8")
    t = tmp_path / "t.yaml"
    t.write_text(TASK, encoding="utf-8")
    assert main(["run", str(s), "--lmeval-task", str(t), "--short"]) == 1
    err = capsys.readouterr().err
    assert "`metrics` is not a list" in err and "metric 'e'" not in err


def test_paths_with_spaces_and_unicode(tmp_path, capsys):
    d = tmp_path / "dir with spaces" / "ünï 文"
    d.mkdir(parents=True)
    s = d / "samples ü.jsonl"
    s.write_text(json.dumps({**GOOD, "target": "café 文", "resps": [["CAFÉ 文"]],
                             "filtered_resps": ["CAFÉ 文"]}) + "\n", encoding="utf-8")
    t = d / "task ü.yaml"
    t.write_text(TASK + "    ignore_case: true\n", encoding="utf-8")
    assert main(["run", str(s), "--lmeval-task", str(t), "--short"]) == 0
    assert "1 mirrored" in capsys.readouterr().err


def test_demo_copy_into_missing_directory_is_a_clean_error(tmp_path, capsys):
    msg = _exit_message(["demo", "--copy", str(tmp_path / "nodir" / "x.py")], capsys)
    assert "cannot write" in msg


def test_yaml_without_pyyaml_names_both_adapters(tmp_path, monkeypatch, capsys):
    f = tmp_path / "promptfooconfig.yaml"
    f.write_text("prompts: ['x']\nproviders: [echo]\ntests: []\n", encoding="utf-8")
    monkeypatch.setitem(__import__("sys").modules, "yaml", None)   # import yaml -> ImportError
    msg = _exit_message(["run", str(f)], capsys)
    assert "needs PyYAML" in msg and "promptfoo config" in msg and "lm-eval task" in msg
