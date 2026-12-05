"""The promptfoo adapter: ports graded exactly as promptfoo grades, and nothing faked.

The oracle file holds verdicts recorded from `promptfoo eval` 0.127.0 itself (46 assertion forms
by 59 outputs, including Unicode, astral, trailing-newline and JS-versus-Python regex edges, plus
`weight: 0`, `weight: 0.0` and a `weight: 1` control). Every port must reproduce every one of them.
"""
import json
from pathlib import Path

import pytest

pytest.importorskip("yaml")

from gradecore import GradeInput  # noqa: E402

from evalmut import run  # noqa: E402
from evalmut.cli import main  # noqa: E402
from evalmut.promptfoo import (  # noqa: E402
    DISAGREES, FEATURE, INVALID, MODEL_GRADED, NO_REFERENCE, NOT_PORTED, SCRIPT, Unsupported,
    load_promptfoo, load_promptfoo_results, load_yaml, parse_comma_separated_values,
    port_assertion, translate_js_regex,
)

HERE = Path(__file__).parent
FIXTURE = HERE.parent / "examples" / "promptfoo" / "promptfooconfig.yaml"


def _oracle():
    d = json.loads((HERE / "data" / "promptfoo_oracle_0.127.0.json").read_text(encoding="utf-8"))
    return d["assertions"], d["outputs"], d["verdicts"]


def test_every_port_matches_recorded_promptfoo_verdicts():
    asserts, outputs, verdicts = _oracle()
    wrong = []
    for a, row in zip(asserts, verdicts):
        g = port_assertion(a, {}).grader
        for o, v in zip(outputs, row):
            if g(GradeInput(text=o)).passed != (v == "1"):
                wrong.append((a, o, v))
    assert wrong == []
    assert len(asserts) * len(outputs) == 2714


@pytest.mark.parametrize("atype,category", [
    ("llm-rubric", MODEL_GRADED), ("not-llm-rubric", MODEL_GRADED), ("factuality", MODEL_GRADED),
    ("similar", MODEL_GRADED), ("javascript", SCRIPT), ("python", SCRIPT), ("webhook", SCRIPT),
    ("rouge-n", NOT_PORTED), ("bleu", NOT_PORTED), ("contains-json", NOT_PORTED),
    ("latency", NOT_PORTED),
])
def test_unsupported_types_are_skipped_by_category(atype, category):
    with pytest.raises(Unsupported) as e:
        port_assertion({"type": atype, "value": "x"}, {})
    assert e.value.category == category


@pytest.mark.parametrize("assertion", [
    {"type": "contains", "value": "x", "transform": "output.trim()"},
    {"type": "is-json", "value": {"type": "object"}},
    {"type": "contains", "value": "file://needle.txt"},
    {"type": "regex", "value": "\\p{L}"},
    {"type": "regex", "value": "(?i)abc"},
    {"type": "contains", "value": "{{ name | upper }}"},
    {"type": "contains", "value": "{{ missing }}"},
    {"type": "assert-set", "assert": []},
    "contains: x",
])
def test_features_not_mirrored_are_skipped(assertion):
    with pytest.raises(Unsupported) as e:
        port_assertion(assertion, {"name": "a"})
    assert e.value.category == FEATURE


@pytest.mark.parametrize("assertion", [
    {"type": "contains", "value": ""}, {"type": "contains", "value": True},
    {"type": "starts-with", "value": ""}, {"type": "contains-any", "value": ""},
    {"type": "word-count", "value": {"min": 5, "max": 1}}, {"type": "levenshtein", "value": 3},
])
def test_assertions_promptfoo_rejects_are_not_graded(assertion):
    with pytest.raises(Unsupported) as e:
        port_assertion(assertion, {})
    assert e.value.category == INVALID


def test_js_regex_semantics_not_python_defaults():
    assert translate_js_regex("end$").search("the end\n") is None   # JS $ is end of input
    assert translate_js_regex("a.c").search("a\u2028c") is None     # JS . excludes U+2028
    assert translate_js_regex("\\s").search("\x1c") is None         # \x1c is not JS whitespace
    assert translate_js_regex("\\s").search("\ufeff")               # \ufeff is
    assert translate_js_regex("\\d").search("\u0661") is None       # JS \d is ASCII only
    assert translate_js_regex("(?<y>a)\\k<y>").search("aa")


def test_template_values_render_from_vars():
    pa = port_assertion({"type": "icontains", "value": "{{city}}"}, {"city": "Paris"})
    assert pa.grader(GradeInput(text="PARIS is the capital")).passed


def test_comma_separated_values_like_promptfoo():
    assert parse_comma_separated_values(' red, green ,"a,b",, "say ""hi"""') == \
        ["red", "green", "a,b", 'say "hi"']


def test_yaml_scalars_follow_the_core_schema_like_js_yaml():
    d = load_yaml("a: yes\nb: on\nc: 0o10\nd: 012\ne: 1:20\nf: True\ng: \"\\ud83d\\ude00\"\n")
    assert d == {"a": "yes", "b": "on", "c": 8, "d": 12, "e": "1:20", "f": True, "g": "\U0001F600"}


def test_raw_line_separator_in_config_is_refused(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("tests:\n  - providerOutput: \"a\u2028b\"\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        load_promptfoo(str(p))


def test_fixture_accounting():
    res = load_promptfoo(str(FIXTURE))
    assert (res.tests_total, res.assertions_total, res.assertions_ported, len(res.cases)) == (6, 9, 8, 10)
    assert res.skip_counts() == {MODEL_GRADED: 1}
    assert res.references == {"providerOutput": 5, "echo provider (rendered prompt)": 1}


def test_fixture_run_finds_the_known_holes():
    rep = run(load_promptfoo(str(FIXTURE)).cases)
    assert not getattr(rep, "baseline_failures", ())
    assert {h.case_name for h in rep.vacuous} == {"t4 a regex that accepts any word #1 regex"}
    assert {h.operator_id for h in rep.blind_spots} == {"keyword_present_but_negated",
                                                       "spurious_cue_token_insert"}
    assert {h.operator_id for h in rep.coverage_gaps} == {"json_value_type_flip",
                                                         "json_value_corruption"}


def _cfg(tmp_path, text):
    p = tmp_path / "promptfooconfig.yaml"
    p.write_text(text, encoding="utf-8")
    return load_promptfoo(str(p))


def test_empty_provider_output_is_not_a_reference(tmp_path):
    # runEval.ts: `if (test.providerOutput)`, so "" falls through to the provider.
    res = _cfg(tmp_path, "prompts: ['Say {{x}}']\nproviders: [echo]\ntests:\n"
                         "  - vars: {x: hi}\n    providerOutput: ''\n"
                         "    assert: [{type: contains, value: hi}]\n")
    assert [c.good.text for c in res.cases] == ["Say hi"]


def test_var_trailing_newline_is_dropped_like_promptfoo(tmp_path):
    res = _cfg(tmp_path, "prompts: ['{{x}}']\nproviders: [echo]\ntests:\n"
                         "  - vars: {x: \"y\\n\"}\n    assert: [{type: equals, value: '{{x}}'}]\n")
    assert [c.good.text for c in res.cases] == ["y"]
    assert all(c.baseline().passed for c in res.cases)


def test_default_test_merge_and_disable(tmp_path):
    res = _cfg(tmp_path, "prompts: ['p {{x}}']\nproviders: [echo]\n"
                         "defaultTest:\n  vars: {x: one}\n  assert: [{type: contains, value: p}]\n"
                         "tests:\n  - assert: [{type: contains, value: one}]\n"
                         "  - options: {disableDefaultAsserts: true}\n"
                         "    assert: [{type: starts-with, value: p}]\n")
    assert res.assertions_total == 3
    assert sorted(c.name for c in res.cases) == ["t1 #1 contains", "t1 #2 contains",
                                                 "t1 all 2 asserts", "t2 #1 starts-with"]


def test_prompt_filter_selects_prompts(tmp_path):
    res = _cfg(tmp_path, "prompts:\n  - {id: a, label: A, raw: 'A {{q}}'}\n"
                         "  - {id: b, label: B, raw: 'B {{q}}'}\nproviders: [echo]\n"
                         "tests:\n  - vars: {q: z}\n    prompts: [B]\n"
                         "    assert: [{type: contains, value: z}]\n")
    assert [c.good.text for c in res.cases] == ["B z"]


def test_no_reference_skips_except_equals(tmp_path):
    res = _cfg(tmp_path, "prompts: ['q']\nproviders: [openai:gpt-4.1-mini]\ntests:\n"
                         "  - assert: [{type: equals, value: PONG}, {type: contains, value: P}]\n")
    assert [c.good.text for c in res.cases] == ["PONG"]
    assert res.skip_counts() == {NO_REFERENCE: 1}


def _export(tmp_path, rows):
    p = tmp_path / "results.json"
    p.write_text(json.dumps({"results": {"version": 3, "results": rows}}), encoding="utf-8")
    return str(p)


def _row(output, asserts, recorded, failure=0):
    return {"testCase": {"description": "d", "assert": asserts}, "vars": {},
            "response": {"output": output}, "failureReason": failure,
            "gradingResult": {"componentResults": [
                {"pass": p, "assertion": a} for a, p in zip(asserts, recorded)]}}


def test_results_export_checks_each_port_against_recorded_verdict(tmp_path):
    a = {"type": "contains", "value": "ok"}
    path = _export(tmp_path, [
        _row("all ok", [a], [True]),
        _row("all ok", [a], [False]),            # recorded verdict disagrees: never used
        _row("nope", [a], [False], failure=1),   # a failing row is not a reference
        _row(None, [a], [False], failure=2),     # provider error
    ])
    res = load_promptfoo_results(path)
    assert len(res.cases) == 1
    assert res.skip_counts()[DISAGREES] == 1
    assert res.skip_counts()[NO_REFERENCE] == 1


def test_cli_run_accepts_a_promptfoo_config(capsys):
    code = main(["run", str(FIXTURE), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 1  # the fixture has holes on purpose
    assert out["promptfoo"]["mirrored"] == 8 and out["promptfoo"]["cases"] == 10
    assert out["tally"]["caught"] == 22 and out["tally"]["missed"] == 5


def test_weight_zero_is_vacuous_instead_of_a_perfect_score(tmp_path, capsys):
    # The 0.1.2 bug: a contains check with weight 0 reported 100% / holes none, while
    # promptfoo 0.127.0 passes any output (including garbage) on that assertion.
    f = tmp_path / "weight0.yaml"
    f.write_text(
        "prompts: ['{{q}}']\nproviders: [echo]\n"
        "tests:\n"
        "  - vars: {q: 'call the tool'}\n"
        "    providerOutput: 'MCP Tool Result: 3 items'\n"
        "    assert:\n"
        "      - type: contains\n"
        "        value: 'MCP Tool Result'\n"
        "        weight: 0\n",
        encoding="utf-8",
    )
    assert main(["run", str(f), "--short"]) == 1
    out, err = capsys.readouterr()
    assert "vacuous=2" in out and "evalmut 0%" in out
    assert "100%" not in out
    assert "1 mirrored" in err


def test_weight_one_still_catches_mutants(tmp_path, capsys):
    f = tmp_path / "weight1.yaml"
    f.write_text(
        "prompts: ['{{q}}']\nproviders: [echo]\n"
        "tests:\n"
        "  - vars: {q: 'call the tool'}\n"
        "    providerOutput: 'MCP Tool Result: 3 items'\n"
        "    assert:\n"
        "      - type: contains\n"
        "        value: 'MCP Tool Result'\n"
        "        weight: 1\n",
        encoding="utf-8",
    )
    assert main(["run", str(f), "--short"]) == 0
    out, _ = capsys.readouterr()
    assert "vacuous=0" in out and "evalmut 100%" in out


def test_js_zero_weight_is_numeric_zero_only():
    from evalmut.promptfoo import _is_js_zero
    assert _is_js_zero(0) and _is_js_zero(0.0) and _is_js_zero(-0.0)
    for v in (1, -1, 2, "0", "0.0", False, True, None, [], {}, "0", 1e-20):
        assert not _is_js_zero(v), v


def test_weight_zero_on_a_results_export_is_vacuous(tmp_path, capsys):
    # promptfoo records pass: true (and score 0) when the contains check failed but weight is 0.
    assertion = {"type": "contains", "value": "MCP Tool Result", "weight": 0}
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"results": {"results": [{
        "response": {"output": "zxqfp wgbrtl mnkvd frljpz qptxw"},
        "testCase": {"description": "weight 0 garbage", "assert": [assertion]},
        "gradingResult": {"pass": True, "score": 0, "componentResults": [{
            "pass": True, "score": 0,
            "reason": 'Expected output to contain "MCP Tool Result"',
            "assertion": assertion,
        }]},
    }]}}), encoding="utf-8")
    assert main(["run", str(f), "--short"]) == 1
    out, err = capsys.readouterr()
    assert "vacuous=" in out and "0%" in out
    assert "disagrees" not in err.lower()


def test_mixed_weight_zero_and_real_assertion(tmp_path, capsys):
    f = tmp_path / "mixed.yaml"
    f.write_text(
        "prompts: ['{{q}}']\nproviders: [echo]\n"
        "tests:\n"
        "  - vars: {q: 'x'}\n"
        "    providerOutput: 'MCP Tool Result: 3 items'\n"
        "    assert:\n"
        "      - type: contains\n"
        "        value: 'MCP Tool Result'\n"
        "        weight: 0\n"
        "      - type: equals\n"
        "        value: 'MCP Tool Result: 3 items'\n",
        encoding="utf-8",
    )
    code = main(["run", str(f), "--json"])
    err = capsys.readouterr().err
    assert "3 evalmut cases" in err  # two singles + one composite
    assert code == 1  # the weight-0 case is vacuous


def test_u0000_surrogate_escapes_grade_like_0_1_2(tmp_path, capsys):
    """A YAML 8-digit surrogate pair must still be rejoined, as in 0.1.2.

    In the config, vars q is the emoji (written as an 8-digit U-escape for U+1F600)
    and the contains value is that same code point written as a UTF-16 surrogate
    pair (8-digit U-escapes for U+D83D and U+DE00). 0.1.2 always walked the tree
    and scored this config 100% (3 caught / 3 applied). The 0.1.3 shortcut only
    looked for 4-digit u-escapes, skipped the walk, and reported a baseline failure.
    """
    f = tmp_path / "u-escape.yaml"
    f.write_text(
        "prompts: [\"{{q}}\"]\n"
        "providers: [echo]\n"
        "tests:\n"
        "  - vars: {q: \"smile \\U0001F600 ok\"}\n"
        "    assert:\n"
        "      - type: contains\n"
        "        value: \"\\U0000D83D\\U0000DE00\"\n",
        encoding="utf-8",
    )
    raw = f.read_text(encoding="utf-8")
    assert r"\U0001F600" in raw and r"\U0000D83D" in raw and r"\U0000DE00" in raw
    assert main(["run", str(f), "--short"]) == 0
    out, err = capsys.readouterr()
    assert "evalmut 100%" in out and "vacuous=0" in out
    assert "BASELINE" not in out and "1 mirrored" in err


def test_surrogate_shortcut_matches_u_and_U0000_high_surrogates():
    from evalmut.promptfoo import _SURROGATE_ESCAPE
    assert _SURROGATE_ESCAPE.pattern == r"\\(?:u|U0000)[dD][89aAbB][0-9a-fA-F]{2}"
    assert _SURROGATE_ESCAPE.search(r'value: "\\uD83D\\uDE00"')
    assert _SURROGATE_ESCAPE.search(r'value: "\\U0000D83D\\U0000DE00"')
    assert not _SURROGATE_ESCAPE.search(r'q: "smile \\U0001F600 ok"')
    # A low surrogate alone is not a high-surrogate escape; one high escape is enough to start the walk.
    assert not _SURROGATE_ESCAPE.search(r'value: "\\ude00"')
    assert not _SURROGATE_ESCAPE.search(r'value: "\\U0000DE00"')

