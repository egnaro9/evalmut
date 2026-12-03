"""The JSON and HTML paths must not publish a score over an empty population either.

tests/test_zero_denominator.py pinned the terminal and CI renderers. The --json payload still
carried "score": 1.0 and the HTML page rendered it as "100.0%", so a dashboard or a diff reading
the export saw a perfect run where nothing was measured.
"""
import json
import pathlib

from evalmut.cli import main
from evalmut.outcome import OperatorType, Outcome, Polarity
from evalmut.report import render
from evalmut.runner import MutationResult
from evalmut.score import score


def _run(tmp_path, capsys, *flags):
    suite = tmp_path / "empty_suite.py"
    suite.write_text("suite = []\n")
    code = main(["run", str(suite), *flags])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_json_export_withholds_the_score_on_an_empty_suite(tmp_path, capsys):
    code, out, _err = _run(tmp_path, capsys, "--json")
    assert code == 1
    payload = json.loads(out)
    assert payload["score"] is None
    assert payload["tally"]["caught"] == 0
    assert payload["tally"]["missed"] == 0
    assert payload["tally"]["flagged"] == 0


def test_json_all_on_an_empty_suite_is_also_null(tmp_path, capsys):
    code, out, _err = _run(tmp_path, capsys, "--json", "--all")
    assert code == 1
    payload = json.loads(out)
    assert payload["score"] is None
    assert payload["results"] == []


def test_html_page_says_nothing_was_measured(tmp_path, capsys):
    page_path = tmp_path / "r.html"
    code, _out, _err = _run(tmp_path, capsys, "--html", str(page_path))
    assert code == 1
    page = page_path.read_text(encoding="utf-8")
    assert "100.0%" not in page
    assert "None" not in page
    assert "Nothing was measured" in page
    assert "No holes found" not in page
    assert "unavailable" in page


def test_text_report_does_not_claim_holes_none_on_an_empty_suite(tmp_path, capsys):
    code, out, _err = _run(tmp_path, capsys)
    assert code == 1
    assert "every applied mutation was handled correctly" not in out
    assert "not measured" in out
    assert "%" not in out
    assert "UNAVAILABLE" in out


def test_short_and_verbose_publish_no_rate(tmp_path, capsys):
    code, out, _err = _run(tmp_path, capsys, "--short")
    assert code == 1
    assert out.startswith("evalmut NO-SCORE")
    assert "%" not in out
    assert "100" not in out
    code, out, _err = _run(tmp_path, capsys, "-v")
    assert code == 1
    assert "%" not in out
    assert "not measured" in out


def test_replay_of_an_empty_suite_writes_no_page(tmp_path, capsys):
    page_path = tmp_path / "replay.html"
    code, _out, err = _run(tmp_path, capsys, "--replay", str(page_path), "--all")
    assert code == 1
    assert not page_path.exists()
    assert "nothing was measured" in err
    assert "100.0%" not in err


def test_witness_on_an_empty_suite_withholds_the_score(tmp_path, capsys):
    suite = tmp_path / "empty_suite.py"
    suite.write_text("suite = []\n")
    code = main(["witness", str(suite), "--json"])
    out = capsys.readouterr().out
    assert code == 1
    payload = json.loads(out)
    assert payload["score"] is None
    assert payload["ungated"]["score"] is None

    code = main(["witness", str(suite)])
    text = capsys.readouterr().out
    assert code == 1
    assert "%" not in text
    assert "UNAVAILABLE" in text
    assert "100" not in text


def test_a_measured_run_still_exports_its_rate(tmp_path, capsys):
    """The guard must not null out a real score (the obvious over-correction)."""
    demo = pathlib.Path(__file__).resolve().parent.parent / "demos" / "weak_and_strong.py"
    code = main(["run", str(demo), "--json"])
    score_value = json.loads(capsys.readouterr().out)["score"]
    assert code == 1
    assert isinstance(score_value, float) and 0.0 < score_value < 1.0


def test_a_clean_measured_report_still_says_no_holes():
    """Withholding the score on an empty population must not swallow a real 100%."""
    row = MutationResult(
        case_name="c", grader_id="g", operator_id="op", family="f",
        polarity=Polarity.DEFECT, op_type=OperatorType.KILL,
        outcome=Outcome.CAUGHT, real_origin="origin", defect_shape="shape",
        detail="caught", mutant_preview="preview",
    )
    out = render(score([row]))
    assert "100.0%" in out
    assert "every applied mutation was handled correctly" in out
    assert "not measured" not in out
    assert "UNAVAILABLE" not in out
