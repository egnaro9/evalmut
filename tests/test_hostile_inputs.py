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
])
def test_malformed_promptfoo_yaml_is_a_clean_error(tmp_path, capsys, name, body, needle):
    f = tmp_path / name
    f.write_text(body, encoding="utf-8")
    assert needle in _exit_message(["run", str(f)], capsys)


def test_self_referencing_yaml_alias_does_not_crash(tmp_path, capsys):
    """A cyclic alias used to recurse in _join_surrogates. The walk is skipped when
    there are no surrogate escapes, and memoized by id() when there are."""
    f = tmp_path / "alias.yaml"
    f.write_text("a: &a [*a]\nprompts: ['x']\nproviders: [echo]\n", encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1
    assert "Traceback" not in capsys.readouterr().err
    f2 = tmp_path / "alias_emoji.yaml"
    emoji = '"' + "\\ud83d\\ude00" + '"'
    f2.write_text("a: &a [*a]\nemoji: " + emoji + "\nprompts: ['x']\nproviders: [echo]\n",
                  encoding="utf-8")
    assert main(["run", str(f2), "--short"]) == 1
    assert "Traceback" not in capsys.readouterr().err

def test_non_utf8_promptfoo_file_is_a_clean_error(tmp_path, capsys):
    f = tmp_path / "binary.yaml"
    f.write_bytes(b"\xff\xfe\x00garbage\x80")
    assert "UTF-8" in _exit_message(["run", str(f)], capsys)


def test_tests_that_is_not_a_list_reads_no_tests(tmp_path, capsys):
    f = tmp_path / "p.yaml"
    f.write_text("prompts: ['x']\nproviders: [echo]\ntests: 5\n", encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1          # nothing measured, not a pass
    err = capsys.readouterr().err
    assert "tests is an int, not a list" in err and "Traceback" not in err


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



@pytest.mark.parametrize("escape", [
    r"\ud83d\ude00",
    r"\U0000D83D\U0000DE00",
])
def test_nested_yaml_aliases_finish_quickly(escape):
    """A ~1.5 KB YAML alias forest must not explode the surrogate-joining walk.

    The raw text includes a UTF-16 surrogate escape so the walk actually runs (the
    common path skips it). Memoization by id() is what keeps this fast. Both the
    4-digit and the 8-digit (U0000) spellings are covered.
    """
    import time
    from evalmut.promptfoo import load_yaml

    width, depth = 8, 8
    parts = ["a: &a [" + ", ".join(f"x{i}" for i in range(width)) + "]"]
    names = "abcdefghijklmnopqrstuvwxyz"
    for i in range(1, depth):
        prev, name = names[i - 1], names[i]
        parts.append(f"{name}: &{name} [" + ", ".join([f"*{prev}"] * width) + "]")
    parts.append('emoji: "' + escape + '"')
    text = "\n".join(parts) + "\n"
    # Pad with comments to the size the review asked for, without adding more aliases.
    pad = 1500 - len(text.encode("utf-8"))
    if pad > 0:
        text += "# " + ("pad " * (pad // 4)) + "\n"
    assert 1400 <= len(text.encode("utf-8")) <= 2000, len(text.encode("utf-8"))
    t0 = time.perf_counter()
    parsed = load_yaml(text)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"alias walk took {elapsed:.2f}s; expected well under 1s"
    # The escape was rejoined into a real emoji, so the walk ran.
    assert parsed["emoji"] == "😀"


def test_assert_or_vars_of_the_wrong_type_are_noted(tmp_path, capsys):
    def run(name, body, needle):
        f = tmp_path / name
        f.write_text("prompts: ['x']\nproviders: [echo]\ntests:\n" + body, encoding="utf-8")
        assert main(["run", str(f), "--short"]) == 1
        err = capsys.readouterr().err
        assert needle in err and "Traceback" not in err

    run("assert7.yaml",
        "  - providerOutput: hi\n    assert: 7\n",
        "assert is an int, not a list; test not read")
    run("vars5.yaml",
        "  - providerOutput: hi\n    vars: 5\n    assert:\n      - type: contains\n        value: hi\n",
        "vars is an int, not a mapping; test not read")


def test_results_export_assert_that_is_not_a_list_is_noted(tmp_path, capsys):
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": {"results": [
        {"testCase": {"description": "x", "assert": 7}, "response": {"output": "hi"}}
    ]}}), encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1
    err = capsys.readouterr().err
    assert "testCase.assert is an int, not a list" in err and "Traceback" not in err


def test_adapter_state_is_not_kept_across_main_calls(tmp_path, capsys):
    cfg = tmp_path / "p.yaml"
    cfg.write_text("prompts: ['x']\nproviders: [echo]\ntests:\n"
                   "  - providerOutput: hi\n    assert:\n      - type: contains\n        value: hi\n",
                   encoding="utf-8")
    assert main(["run", str(cfg), "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert "promptfoo" in first
    dest = tmp_path / "suite.py"
    assert main(["demo", "--copy", str(dest)]) == 0
    capsys.readouterr()
    assert main(["run", str(dest), "--json"]) == 1  # sample has holes
    second = json.loads(capsys.readouterr().out)
    assert "promptfoo" not in second and "lmeval" not in second


def test_lmeval_flags_on_a_promptfoo_file_are_warned(tmp_path, capsys):
    cfg = tmp_path / "p.yaml"
    cfg.write_text("prompts: ['x']\nproviders: [echo]\ntests: []\n", encoding="utf-8")
    assert main(["run", str(cfg), "--lmeval-task", str(cfg), "--short"]) == 1
    err = capsys.readouterr().err
    assert "--lmeval-task ignored" in err
    assert "is not an lm-eval samples file or task YAML" in err


def test_demo_copy_warns_about_ignored_flags(tmp_path, capsys):
    dest = tmp_path / "s.py"
    assert main(["demo", "--copy", str(dest), "--json", "-v", "--html", str(tmp_path / "x.html")]) == 0
    err = capsys.readouterr().err
    assert "--json" in err and "-v" in err and "--html" in err and "ignored with --copy" in err
    assert dest.is_file()
    assert not (tmp_path / "x.html").exists()


def test_demo_copy_rejects_an_empty_path(capsys):
    msg = _exit_message(["demo", "--copy", ""], capsys)
    assert "needs a file path" in msg


def test_demo_copy_does_not_follow_a_dangling_symlink(tmp_path, capsys):
    target = tmp_path / "missing.py"
    dest = tmp_path / "link.py"
    dest.symlink_to(target)
    assert not target.exists()
    msg = _exit_message(["demo", "--copy", str(dest)], capsys)
    assert "already exists" in msg
    assert not target.exists()
    assert dest.is_symlink()


def test_html_into_a_missing_directory_is_a_clean_error(tmp_path, capsys):
    dest = tmp_path / "s.py"
    assert main(["demo", "--copy", str(dest)]) == 0
    capsys.readouterr()
    msg = _exit_message(["run", str(dest), "--html", str(tmp_path / "nodir" / "r.html")], capsys)
    assert "cannot write" in msg


def test_odd_weight_values_do_not_crash_or_count_as_zero(tmp_path, capsys):
    """weight is only zero when JS would say `=== 0`. Other values must not traceback,
    and must not wrap the grader into an always-pass."""
    header = "prompts: ['x']\nproviders: [echo]\n"
    # A real contains check with a matching reference: weight 0 would be vacuous
    # (exit 1). These should behave like a normal contains (100%, exit 0).
    not_zero = {
        "str0.yaml": "weight: '0'",
        "str0p0.yaml": "weight: '0.0'",
        "false.yaml": "weight: false",
        "true.yaml": "weight: true",
        "null.yaml": "weight: null",
        "list.yaml": "weight: []",
        "map.yaml": "weight: {}",
        "missing.yaml": "",
        "one.yaml": "weight: 1",
        "neg.yaml": "weight: -1",
        "two.yaml": "weight: 2",
    }
    body = (
        "tests:\n"
        "  - providerOutput: 'MCP Tool Result: 3'\n"
        "    assert:\n"
        "      - type: contains\n"
        "        value: 'MCP Tool Result'\n"
    )
    for name, extra in not_zero.items():
        f = tmp_path / name
        text = header + body
        if extra:
            text += "        " + extra + "\n"
        f.write_text(text, encoding="utf-8")
        code = main(["run", str(f), "--short"])
        out, err = capsys.readouterr()
        assert "Traceback" not in err, (name, err)
        assert code == 0, (name, code, out, err)
        assert "vacuous=0" in out and "evalmut 100%" in out, (name, out)

    # A number that is zero must still be vacuous, including 0.0 from YAML.
    for name, extra in (("zero.yaml", "weight: 0"), ("zerodot.yaml", "weight: 0.0")):
        f = tmp_path / name
        f.write_text(header + body + "        " + extra + "\n", encoding="utf-8")
        code = main(["run", str(f), "--short"])
        out, err = capsys.readouterr()
        assert "Traceback" not in err, (name, err)
        assert code == 1 and "vacuous=" in out, (name, code, out)

