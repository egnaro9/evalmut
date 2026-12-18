"""The replay page must stay inert when the run it replays carries hostile strings.

Case names come from promptfoo test descriptions and mutant previews carry model output, so
both are untrusted. These tests parse the generated page the way a browser tokenizer would and
fail if any of that text can open a script, add an element, or reach innerHTML.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

from evalmut.replay_html import render_replay_html

HOSTILE = ("t1 </script><script>alert('d')</script><!-- <script> \u2028 \u2029 ${x} ` \" ' "
           "<img src=x onerror=alert(3)> </SCRIPT > &amp; <\u2028/script>")

RUN = {"score": 0.5, "tally": {"caught": 1, "missed": 1},
       "results": [
           {"case_name": HOSTILE, "operator_id": "op <b onmouseover=alert(1)>x</b>",
            "family": "<i>f</i>", "polarity": "defect\"'", "outcome": "missed",
            "detail": "</script>" + HOSTILE, "mutant_preview": HOSTILE},
           {"case_name": "plain", "operator_id": "garbage_answer", "family": "answer",
            "polarity": "defect", "outcome": "caught", "detail": "ok",
            "mutant_preview": "zxqfp"},
       ]}


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[tuple[dict, str]] = []
        self.tags: list[str] = []
        self.handlers: list[tuple[str, str]] = []
        self._in: dict | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for k, _ in attrs:
            if k.lower().startswith("on"):
                self.handlers.append((tag, k))
        if tag == "script":
            self._in, self._buf = dict(attrs), []

    def handle_data(self, data):
        if self._in is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in is not None:
            self.scripts.append((self._in, "".join(self._buf)))
            self._in = None


def _scan(page: str) -> _Scan:
    s = _Scan()
    s.feed(page)
    s.close()
    return s


def test_hostile_strings_cannot_open_a_script_or_an_element():
    page = render_replay_html(RUN)
    s = _scan(page)
    assert len(s.scripts) == 2, [a for a, _ in s.scripts]
    assert s.scripts[0][0] == {"id": "d", "type": "application/json"}
    assert s.scripts[1][0] == {}
    # The second script must be the page's own code, not text lifted out of the data.
    assert s.scripts[1][1].lstrip().startswith("const D=JSON.parse(")
    assert "alert(" not in s.scripts[1][1]
    assert s.handlers == []
    # The same run with harmless strings must produce exactly the same elements.
    clean = {**RUN, "results": [{**r, "case_name": "c", "operator_id": "o", "family": "f",
                                 "polarity": "p", "detail": "d", "mutant_preview": "m"}
                                for r in RUN["results"]]}
    assert sorted(s.tags) == sorted(_scan(render_replay_html(clean)).tags)
    assert "img" not in s.tags


def test_the_embedded_data_round_trips_exactly():
    page = render_replay_html(RUN)
    blob = _scan(page).scripts[0][1]
    data = json.loads(blob)
    assert data["steps"][0]["c"] == HOSTILE
    assert data["steps"][0]["m"] == HOSTILE[:220]
    assert data["steps"][0]["o"] == RUN["results"][0]["operator_id"]


def test_no_raw_line_separators_or_comment_openers_in_the_data():
    page = render_replay_html(RUN)
    blob = _scan(page).scripts[0][1]
    for bad in ("\u2028", "\u2029", "<!--", "</", "<script", "<"):
        assert bad not in blob, bad
    assert "\u2028" not in page and "\u2029" not in page


def test_step_data_never_reaches_innerhtml():
    """Escaping the JSON is not enough if the page then pastes the decoded strings into
    innerHTML. Every innerHTML assignment in the inline script must be a constant."""
    script = _scan(render_replay_html(RUN)).scripts[1][1]
    for m in re.finditer(r"innerHTML\s*=([^;]*);", script):
        rhs = m.group(1)
        assert not re.search(r"\bs\.|\bm\[|\bD\.", rhs), rhs
    assert "textContent" in script
