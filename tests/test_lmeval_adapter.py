"""The lm-eval adapter: ports graded as lm-evaluation-harness grades, and nothing faked.

The metric oracle holds exact_match scores recorded from the real lm-eval 0.4.13 function; the
samples fixtures were written by the real lm-eval evaluator (dummy model, `--log_samples`).
With lm-eval installed, the live oracle tests re-check the ports against it directly.
"""
import json
import random
from pathlib import Path

import pytest

pytest.importorskip("yaml")

from gradecore import GradeInput  # noqa: E402

from evalmut import run  # noqa: E402
from evalmut.cli import main  # noqa: E402
from evalmut.lmeval import (  # noqa: E402
    DISAGREES, FEATURE, NO_PARAMS, NOT_PORTED, REF_FAILS, apply_chain, build_chain,
    exact_match_list, exact_match_score, is_lmeval_samples, is_lmeval_task, load_lmeval,
    load_lmeval_any, read_task,
)
from evalmut.promptfoo import Unsupported  # noqa: E402

DATA = Path(__file__).parent / "data" / "lmeval"


def _s(name):
    return str(DATA / f"samples_{name}.jsonl"), str(DATA / f"{name}.yaml")


def test_metric_matches_recorded_lm_eval_scores():
    rows = json.loads((DATA / "metric_oracle_0.4.13.json").read_text(encoding="utf-8"))["rows"]
    assert len(rows) >= 2000
    wrong = [r for r in rows if exact_match_list(r[0], r[1], **r[2]) != r[3]]
    assert wrong == []


def test_numpy_quirks_are_ported():
    # `[]` (not None) for regexes_to_ignore leaves plain lists: list equality, so one miss fails all
    assert exact_match_list(["a", "a"], ["a", "b"], regexes_to_ignore=[]) == 0.0
    assert exact_match_list(["a", "a"], ["a", "b"]) == 0.5
    # trailing NUL is dropped by a numpy array, kept by a list
    assert exact_match_list(["a\x00"], ["a"]) == 1.0
    assert exact_match_list(["a\x00"], ["a"], regexes_to_ignore=[]) == 0.0
    # lower() cannot grow the array width: "İ" becomes "i" there
    assert exact_match_list(["İ"], ["i"], ignore_case=True) == 1.0


def test_gold_handling():
    p = {}
    assert exact_match_score("12", 12, p, False) == 1.0          # str() cast of a non-string target
    assert exact_match_score("b", ["a", "b"], p, True) == 1.0     # any of several targets
    assert exact_match_score("c", ["a", "b"], p, True) == 0.0
    with pytest.raises(Unsupported):
        exact_match_score("x", {"k": 1}, p, False)
    with pytest.raises(Unsupported):
        exact_match_score("x", ["a", 1], p, True)


def test_filters_match_lm_eval_semantics():
    chain = build_chain([("regex", {"regex_pattern": r"#### (\-?[0-9\.\,]+)"}), ("take_first", None)])
    assert apply_chain(chain, ["so #### 1,000. ok"]) == "1,000."
    assert apply_chain(chain, ["nothing"]) == "[invalid]"
    # group_select on a pattern with two groups: the first non-empty group of the match
    c2 = build_chain([("regex", {"regex_pattern": r"(\d+)|(\w+)", "group_select": -1}), ("take_first", None)])
    assert apply_chain(c2, ["a 12 zz"]) == "zz"
    # take_first then remove_whitespace iterates the characters of the string, as lm-eval does
    c3 = build_chain([("take_first", None), ("remove_whitespace", None)])
    assert apply_chain(c3, [" ab "]) == ["", "a", "b", ""]


def test_unported_filters_and_settings_refuse():
    for name in ("majority_vote", "take_first_k", "multi_choice_regex", "custom", "format_span"):
        with pytest.raises(Unsupported):
            build_chain([(name, None)])
    with pytest.raises(Unsupported):
        build_chain([("regex", {"regex_pattern": "x", "surprise": 1})])
    with pytest.raises(Unsupported):
        build_chain([("regex", {"regex_pattern": "("})])


@pytest.mark.parametrize("name,ported,skipped", [
    ("gsm_like", 3, 3), ("shortans", 4, 2), ("mixed_filters", 2, 1), ("lower_strip", 2, 1)])
def test_real_samples_every_recorded_verdict_reproduced(name, ported, skipped):
    sp, yp = _s(name)
    r = load_lmeval(sp, yp)
    assert r.assertions_ported == ported and len(r.cases) == ported
    assert r.skip_counts() == ({REF_FAILS: skipped})   # the only skips are recorded failures
    assert r.skip_counts().get(DISAGREES, 0) == 0
    for c in r.cases:
        assert c.grader(c.good).passed


def test_raw_response_mode_vs_filtered_mode():
    r = load_lmeval(*_s("gsm_like"))
    assert dict(r.references) == {"raw response through the task's filters": 3}
    assert r.cases[0].good.text == "She sells 9 eggs. #### 18"   # the raw response, not "18"
    m = load_lmeval(*_s("mixed_filters"))
    assert dict(m.references) == {"filtered response": 2}         # majority_vote is not ported
    assert m.cases[0].good.text == "yes"
    assert any("not reproduced" in n for n in m.notes)


def test_grader_applies_filters_then_metric():
    r = load_lmeval(*_s("gsm_like"))
    c = r.cases[1]                                     # target "1,000", response "so #### 1000"
    g = c.grader
    assert g(GradeInput(text="#### 1,000")).passed     # "," is in regexes_to_ignore
    assert not g(GradeInput(text="#### 999")).passed
    assert not g(GradeInput(text="no marker")).passed  # filter fallback "[invalid]"


def test_multiple_target_and_ignore_options():
    r = load_lmeval(*_s("shortans"))
    g = r.cases[0].grader                              # targets Paris / paris, france
    assert g(GradeInput(text="PARIS!")).passed         # ignore_case + ignore_punctuation
    assert not g(GradeInput(text="Lyon")).passed
    assert r.cases[0].good.expected is None            # several valid answers: none claimed as expected


def test_metrics_not_ported_are_counted():
    sp, yp = _s("mc_acc")
    r = load_lmeval(sp, yp)
    assert r.cases == [] and r.skip_counts()[NOT_PORTED] == 4   # acc, acc_norm on 2 samples


def test_no_task_yaml_means_no_guessing():
    sp, _ = _s("gsm_like")
    r = load_lmeval(sp, None)
    assert r.cases == [] and r.skip_counts() == {NO_PARAMS: 6}


def test_wrong_task_yaml_is_caught_by_recorded_verdicts(tmp_path):
    # the samples were graded with ignore_case: true; a YAML saying false must not be trusted blindly
    sp, _ = _s("shortans")
    y = tmp_path / "t.yaml"
    y.write_text("task: shortans\ndoc_to_target: a\nmetric_list:\n- metric: exact_match\n", encoding="utf-8")
    r = load_lmeval(sp, str(y))
    assert r.skip_counts().get(DISAGREES, 0) >= 1
    assert all(c.grader(c.good).passed for c in r.cases)


def test_process_results_and_unported_settings_skip_everything(tmp_path):
    sp, _ = _s("shortans")
    for body, frag in [("process_results: !function utils.pr\n", "process_results"),
                       ("doc_to_choice: [a, b]\n", "doc_to_choice"),
                       ("metric_list:\n- metric: exact_match\n  hf_evaluate: true\n", "hf_evaluate"),
                       ("metric_list:\n- metric: exact_match\n  weird: 1\n", "not ported"),
                       ("metric_list:\n- metric: bleu\n", "not in this task")]:
        y = tmp_path / "t.yaml"
        y.write_text("task: t\ndoc_to_target: a\n" + body, encoding="utf-8")
        r = load_lmeval(sp, str(y))
        assert r.cases == [], body
        assert r.skip_counts()[FEATURE] == 6 and frag in r.skipped[0].reason


def test_include_is_resolved(tmp_path):
    (tmp_path / "base.yaml").write_text(
        "output_type: generate_until\nmetric_list:\n- metric: exact_match\n  ignore_case: true\n"
        "  ignore_punctuation: true\n", encoding="utf-8")
    (tmp_path / "t.yaml").write_text("include: base.yaml\ntask: shortans\ndoc_to_target: a\n", encoding="utf-8")
    ts = read_task(str(tmp_path / "t.yaml"))
    assert ts.exact_match_params["ignore_case"] is True and ts.exact_match_params["ignore_punctuation"] is True


def test_detection():
    sp, yp = _s("gsm_like")
    assert is_lmeval_samples(sp) and not is_lmeval_samples(yp)
    assert is_lmeval_task(yp)
    pf = Path(__file__).parent.parent / "examples" / "promptfoo" / "promptfooconfig.yaml"
    assert not is_lmeval_task(str(pf)) and load_lmeval_any(str(pf)) is None
    r = load_lmeval_any(yp)                              # a task YAML alone holds no outputs
    assert r.cases == [] and any("--lmeval-samples" in n for n in r.notes)


def test_cli_both_directions_and_json(tmp_path, capsys):
    sp, yp = _s("shortans")
    out = tmp_path / "o.json"
    assert main(["run", sp, "--lmeval-task", yp, "--json"]) == 0
    a = json.loads(capsys.readouterr().out)
    assert main(["run", yp, "--lmeval-samples", sp, "--json"]) == 0
    b = json.loads(capsys.readouterr().out)
    assert a["score"] == b["score"] == 1.0
    assert a["lmeval"]["cases"] == 4 and a["lmeval"]["mirrored"] == 4
    assert a["lmeval"]["lmeval_version"] == "0.4.13" and "promptfoo" not in a


def test_end_to_end_runs_and_catches_mutations():
    r = load_lmeval(*_s("gsm_like"))
    rep = run(r.cases)
    assert rep.total.scored and rep.total.applied > 0
    assert rep.score == 1.0


# ── live oracle: needs `pip install lm-eval` ───────────────────────────────────

def test_live_metric_oracle():
    real = pytest.importorskip("lm_eval.api.metrics").exact_match_hf_evaluate
    rnd = random.Random(7)
    alpha = list("abXY 09.,!-'") + ["\x00", "İ", "ß", "Σ", "😀", "\u00a0", "٣", "e\u0301"]
    rs = lambda: "".join(rnd.choice(alpha) for _ in range(rnd.randint(0, 5)))
    for _ in range(1500):
        g = rs()
        golds = [g] + [rs() for _ in range(rnd.choice([0, 0, 2]))]
        preds = [rnd.choice([g, g.swapcase(), g + ".", g + "\x00", rs()])] * len(golds)
        kw = dict(regexes_to_ignore=rnd.choice([None, [], [r"\."], [r"\d", r"\s+"]]),
                  ignore_case=rnd.random() < .5, ignore_punctuation=rnd.random() < .5,
                  ignore_numbers=rnd.random() < .5)
        assert exact_match_list(preds, golds, **kw) == float(real(predictions=preds, references=golds, **kw)["exact_match"])


def test_live_filter_oracle():
    pytest.importorskip("lm_eval")
    from lm_eval.api.filter import FilterEnsemble  # noqa: F401
    from lm_eval.filters import build_filter_ensemble
    rnd = random.Random(3)
    pipes = [
        [("regex", {}), ("take_first", {})],
        [("regex", {"regex_pattern": r"(\d+)|(\w+)", "group_select": -1, "fallback": "none"}), ("take_first", {})],
        [("lowercase", {}), ("remove_whitespace", {}), ("take_first", {})],
        [("uppercase", {}), ("take_first", {})],
        [("map", {"mapping_dict": {"a": "b"}, "default_value": "?"}), ("take_first", {})],
        [("take_first", {}), ("remove_whitespace", {})],
        [("regex", {"regex_pattern": r"answer is (.*)"})],
    ]
    texts = ["a", "The answer is 5", "#### 1,000.\nx", " Ab  ", "", "12 zz", "answer is é\n", "😀 3"]
    n = 0
    for steps in pipes:
        chain = build_chain(steps)
        for t in texts:
            class Inst:
                resps = [t]
                doc = {}
                filtered_resps = {}
            inst = Inst()
            build_filter_ensemble("f", steps).apply([inst])
            assert apply_chain(chain, [t]) == inst.filtered_resps["f"], (steps, t)
            n += 1
    assert n == len(pipes) * len(texts)
