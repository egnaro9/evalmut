"""evalmut demo: the bundled sample runs from an installed package with no setup."""
import json
from pathlib import Path

from evalmut.cli import _sample_path, main

REPO = Path(__file__).resolve().parents[1]


def test_sample_is_the_documented_demo():
    # One sample, two locations: the package copy must not drift from demos/.
    assert _sample_path().read_text(encoding="utf-8") == \
        (REPO / "demos" / "weak_and_strong.py").read_text(encoding="utf-8")


def test_demo_runs_and_exits_zero(capsys):
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "mutation score" in out and "BLIND SPOTS" in out and "VACUOUS" in out


def test_demo_strict_keeps_run_exit_code():
    assert main(["demo", "--strict", "--short"]) == 1


def test_demo_json_matches_run(capsys):
    main(["demo", "--json"])
    demo = json.loads(capsys.readouterr().out)
    main(["run", str(REPO / "demos" / "weak_and_strong.py"), "--json"])
    ran = json.loads(capsys.readouterr().out)
    assert demo["tally"] == ran["tally"] and demo["score"] == ran["score"]
    t = demo["tally"]
    assert t["caught"] + t["missed"] + t["flagged"] > 0


def test_demo_copy_writes_and_refuses_overwrite(tmp_path, capsys):
    dest = tmp_path / "my_suite.py"
    assert main(["demo", "--copy", str(dest)]) == 0
    assert dest.read_text(encoding="utf-8") == _sample_path().read_text(encoding="utf-8")
    try:
        main(["demo", "--copy", str(dest)])
    except SystemExit as e:
        assert "already exists" in str(e)
    else:
        raise AssertionError("overwrote an existing file")
    assert main(["run", str(dest), "--short"]) == 1  # the copy is a working suite
