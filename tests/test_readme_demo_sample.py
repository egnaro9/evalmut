"""The README's first screen quotes `evalmut demo`. Keep that quote byte-exact.

A sample that was hand-edited (or left behind by a code change) is a claim about output the
tool does not produce, so this test re-runs the demo and compares it with the README block."""
from __future__ import annotations

import contextlib
import io
import pathlib

from evalmut.cli import main

README = pathlib.Path(__file__).resolve().parent.parent / "README.md"
FENCE_OPEN = "```\n$ evalmut demo\n"


def _readme_sample() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index(FENCE_OPEN) + len(FENCE_OPEN)
    end = text.index("```\n", start)
    return text[start:end]


def test_readme_first_screen_is_real_demo_output():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["demo"])
    assert code == 0
    # On a terminal the report (stdout) prints first and the closing note (stderr) after it.
    assert _readme_sample() == out.getvalue() + err.getvalue()
