"""Read a promptfoo config and turn its deterministic assertions into evalmut cases.

    evalmut run promptfooconfig.yaml

No model is called and nothing touches the network. Each supported assertion becomes a
grader that mirrors promptfoo's own handler, and evalmut mutates a reference output that
promptfoo itself would have graded:

  * `providerOutput` on a test (promptfoo's own "precomputed output" field), or
  * the rendered prompt, when the config's provider is `echo` (promptfoo's echo provider
    returns the prompt unchanged), or
  * for an `equals` assertion with a string value and no other reference, that value, or
  * the outputs in a `promptfoo eval -o results.json` export (`evalmut run results.json`),
    after checking each port against the verdict promptfoo recorded for that output.

Everything the adapter cannot mirror exactly is skipped and counted by reason: model-graded
assertions (llm-rubric and friends), script assertions, types not ported yet, and features
such as `transform`, `file://` values, schemas and Nunjucks beyond `{{ var }}`. A skipped
assertion is never graded by a lookalike.

Semantics were read from promptfoo's source at commit 664e39ab (2026-12-04); each port
names the file it mirrors.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from gradecore import GradeInput, Verdict

from .case import EvalCase

PROMPTFOO_SOURCE_COMMIT = "664e39ab7f18766e79a01c07a072d8995b173c55"


class Unsupported(Exception):
    """promptfoo would grade this, but the adapter cannot mirror it exactly. Skip and count."""

    def __init__(self, category: str, reason: str):
        super().__init__(reason)
        self.category = category
        self.reason = reason


# Skip categories, in report order.
REF_FAILS = "reference output fails this assertion (promptfoo recorded the same)"
DISAGREES = "port disagrees with promptfoo's recorded verdict (not used; please report)"
MODEL_GRADED = "model-graded (needs an LLM; never faked)"
SCRIPT = "script or webhook (runs user code; not executed)"
NOT_PORTED = "deterministic type not ported yet"
FEATURE = "unsupported feature on a supported type"
INVALID = "promptfoo itself would reject this assertion"
NO_REFERENCE = "no reference output to mutate"
# Not a neutral skip: these assertions can never fail, so any of them fails the run's gate.
FORCED_PASS = ("weight 0 on a type evalmut does not mirror: promptfoo always passes it, "
               "so it can never fail a test (vacuous; fails the gate)")

_MODEL_GRADED_TYPES = {
    "llm-rubric", "model-graded-closedqa", "model-graded-factuality", "factuality",
    "answer-relevance", "context-faithfulness", "context-recall", "context-relevance",
    "conversation-relevance", "g-eval", "select-best", "max-score", "similar",
    "similar:cosine", "similar:dot", "similar:euclidean", "classifier", "moderation", "pi",
    "search-rubric", "agent-rubric", "guardrails", "is-refusal", "trajectory:goal-success",
}
_SCRIPT_TYPES = {"javascript", "python", "ruby", "webhook"}


# ── JavaScript semantics the ports need ────────────────────────────────────────

# The characters JS `\s` matches (ECMA-262 WhiteSpace plus LineTerminator). Python's `\s` and
# str.split() use a different set (they include \x1c-\x1f, exclude \ufeff), so the ports use this.
_JS_WS = "\\t\\n\\x0b\\x0c\\r \\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_JS_WS_RE = re.compile(f"[{_JS_WS}]")
_JS_NON_WS_RUN = re.compile(f"[^{_JS_WS}]+")


def _utf16_units(s: str) -> str:
    """The string as JS sees it: one Python char per UTF-16 code unit (astral chars become a
    surrogate pair). JS `.`, `charCodeAt` and fastest-levenshtein all work on code units."""
    if all(ord(c) <= 0xFFFF for c in s):
        return s
    b = s.encode("utf-16-le", "surrogatepass")
    return "".join(chr(int.from_bytes(b[i:i + 2], "little")) for i in range(0, len(b), 2))


def _js_string(v: Any) -> str:
    """JS String(v) for the scalar types a YAML config produces."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        # A YAML or JSON integer is a JS Number in promptfoo, exact only up to 2**53. Past that,
        # String(1234567890123456789) is "1234567890123456800", so str(v) would grade a different
        # check than the one promptfoo runs. Skip it rather than guess the rounding.
        if abs(v) > 2 ** 53:
            raise Unsupported(FEATURE, f"integer {v} is past 2**53, where a JS Number is not exact "
                                       "(quote it in the config to keep every digit)")
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "Infinity" if v > 0 else "-Infinity"
        if v == int(v) and abs(v) < 1e21:
            return str(int(v))
        r = repr(v)
        if "e" in r or "E" in r:
            raise Unsupported(FEATURE, f"number {r} would need JS exponent formatting")
        return r
    if isinstance(v, str):
        return v
    if v is None:
        return "null"
    raise Unsupported(FEATURE, f"value of type {type(v).__name__} has no plain JS string form")


class _StrictJsonError(ValueError):
    pass


def _reject_constant(name: str):
    raise _StrictJsonError(name)


def _json_parse(text: str) -> Any:
    """JSON.parse: Python's json also accepts NaN/Infinity, which JS rejects."""
    return json.loads(text, parse_constant=_reject_constant)


def _deep_strict_equal(a: Any, b: Any) -> bool:
    """util.isDeepStrictEqual over JSON values: Python's == calls True equal to 1, JS does not."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_deep_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_deep_strict_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


# JS RegExp (no flags, as promptfoo builds it: `new RegExp(renderedValue)`) translated to Python.
_DOT = "[^\\n\\r\\u2028\\u2029]"


def _count_groups(p: str) -> int:
    n, i, in_class = 0, 0, False
    while i < len(p):
        c = p[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "(":
            if not p.startswith("(?", i) or (p.startswith("(?<", i) and p[i + 3:i + 4] not in ("=", "!")):
                n += 1
        i += 1
    return n


def translate_js_regex(pattern: str) -> "re.Pattern[str]":
    """Compile a JS regex source (no flags) into a Python pattern with the same matches, or raise
    Unsupported for any construct whose meaning differs and is not translated here."""
    groups = _count_groups(pattern)
    p = _utf16_units(pattern)
    out: list[str] = []
    i, in_class, class_start = 0, False, 0
    while i < len(p):
        c = p[i]
        if c == "\\":
            if i + 1 >= len(p):
                raise Unsupported(INVALID, "regex ends with a lone backslash")
            n = p[i + 1]
            if n == "s":
                out.append(_JS_WS if in_class else f"[{_JS_WS}]")
            elif n == "S":
                if in_class:
                    raise Unsupported(FEATURE, "regex uses \\S inside a character class")
                out.append(f"[^{_JS_WS}]")
            elif n in "dDwWbBnrtfv":
                out.append("\\" + n)
            elif n == "0" and not (i + 2 < len(p) and p[i + 2].isdigit()):
                out.append("\\x00")
            elif n.isdigit():
                m = re.match(r"\d+", p[i + 1:])
                num = int(m.group(0))
                if in_class or num == 0 or num > groups:
                    raise Unsupported(FEATURE, f"regex escape \\{m.group(0)} is a legacy octal in JS")
                out.append(f"(?:\\{num})")
                i += 1 + len(m.group(0))
                continue
            elif n == "x":
                if not re.fullmatch(r"[0-9a-fA-F]{2}", p[i + 2:i + 4]):
                    raise Unsupported(FEATURE, "regex \\x without two hex digits")
                out.append(p[i:i + 4])
                i += 4
                continue
            elif n == "u":
                if not re.fullmatch(r"[0-9a-fA-F]{4}", p[i + 2:i + 6]):
                    raise Unsupported(FEATURE, "regex \\u without four hex digits")
                out.append(p[i:i + 6])
                i += 6
                continue
            elif n == "k" and not in_class:
                m = re.match(r"k<([A-Za-z_$][\w$]*)>", p[i + 1:])
                if not m:
                    raise Unsupported(FEATURE, "regex \\k without a group name")
                out.append(f"(?P={m.group(1)})")
                i += 1 + len(m.group(0))
                continue
            elif n.isascii() and n.isalpha():
                raise Unsupported(FEATURE, f"regex escape \\{n} differs between JS and Python")
            else:
                out.append("\\" + n)
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
                out.append("]")
            elif c in "[&~|":
                out.append("\\" + c)
            elif c == "-" and out and out[-1] == "-":
                out.append("\\-")
            else:
                out.append(c)
            i += 1
            continue
        if c == "[":
            if p.startswith("[]", i):
                out.append("(?!)")
                i += 2
                continue
            if p.startswith("[^]", i):
                out.append("(?s:.)")
                i += 3
                continue
            in_class = True
            out.append("[")
            if p.startswith("[^", i):
                out.append("^")
                i += 1
            class_start = i + 1
            if p[class_start:class_start + 1] == "]":
                raise Unsupported(FEATURE, "regex class starting with ]")
            i += 1
            continue
        if c == ".":
            out.append(_DOT)
        elif c == "$":
            out.append("\\Z")
        elif c == "(" and p.startswith("(?", i):
            rest = p[i + 2:]
            if rest.startswith(("=", "!", ":", "<=", "<!")):
                out.append("(?")
                i += 2
                continue
            m = re.match(r"<([A-Za-z_$][\w$]*)>", rest)
            if m:
                out.append(f"(?P<{m.group(1)}>")
                i += 2 + len(m.group(0))
                continue
            raise Unsupported(FEATURE, "regex group syntax (?" + rest[:2] + " is not plain JS")
        elif c == "{" and p.startswith("{,", i):
            raise Unsupported(FEATURE, "regex {,n} is a literal in JS but a quantifier in Python")
        elif c == "+" and i > 0 and p[i - 1] in "*+?}" and (i < 2 or p[i - 2] != "\\"):
            raise Unsupported(FEATURE, "regex possessive quantifier is not JS")
        else:
            out.append(c)
        i += 1
    if in_class:
        raise Unsupported(INVALID, "regex has an unterminated character class")
    try:
        return re.compile("".join(out), re.ASCII)
    except re.error as e:
        raise Unsupported(FEATURE, f"regex did not translate to Python ({e})")


def _levenshtein(a: str, b: str) -> int:
    a, b = _utf16_units(a), _utf16_units(b)
    if a == b:
        return 0
    if not a or not b:
        return len(a) or len(b)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _normalize(text: str, form: Any) -> str:
    """normalize.ts normalizeForComparison: only when requested, `true` means NFC."""
    if not form:
        return text
    if form is True:
        form = "NFC"
    if form not in ("NFC", "NFD", "NFKC", "NFKD"):
        raise Unsupported(INVALID, f"normalizeUnicode {form!r}")
    return unicodedata.normalize(form, text)


def parse_comma_separated_values(value: str) -> list[str]:
    """validation/parseCommaSeparatedValues.ts, line for line."""
    results: list[str] = []
    i, n = 0, len(value)
    ws = _JS_WS_RE
    while i < n:
        while i < n:
            while i < n and ws.match(value[i]):
                i += 1
            if i >= n or value[i] != ",":
                break
            i += 1
        if i >= n:
            break
        quoted = value[i] == '"'
        fld = ""
        if quoted:
            i += 1
            terminated = False
            while i < n:
                if value[i] == "\\" and i + 1 < n and value[i + 1] in ('"', "\\"):
                    fld += value[i + 1]
                    i += 2
                elif value[i] == '"' and i + 1 < n and value[i + 1] == '"':
                    fld += '"'
                    i += 2
                elif value[i] == '"':
                    i += 1
                    terminated = True
                    break
                else:
                    fld += value[i]
                    i += 1
            if not terminated:
                raise Unsupported(INVALID, "unterminated quoted field in contains value")
        else:
            start = i
            comma = value.find(",", i)
            i = n if comma == -1 else comma
            fld = _js_trim(value[start:i])
        results.append(fld)
        while i < n and ws.match(value[i]):
            i += 1
        if quoted and i < n and value[i] != ",":
            raise Unsupported(INVALID, "expected comma after quoted field in contains value")
    return results


def _js_trim(s: str) -> str:
    return re.sub(f"^[{_JS_WS}]+|[{_JS_WS}]+$", "", s)


# ── Nunjucks: only the `{{ name }}` subset ─────────────────────────────────────

_SIMPLE_VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def render_template(template: str, variables: dict) -> str:
    """Render `{{ name }}` placeholders the way nunjucks does for plain scalar vars. Anything else
    that nunjucks would interpret ({% %}, {# #}, filters, dotted access) is unsupported."""
    leftover = _SIMPLE_VAR.sub("", template)
    if "{{" in leftover or "{%" in leftover or "{#" in leftover:
        raise Unsupported(FEATURE, "Nunjucks beyond {{ var }} (tags, filters, comments)")

    def sub(m: re.Match) -> str:
        name = m.group(1)
        if name not in variables:
            raise Unsupported(FEATURE, f"template var {name!r} is not defined on the test")
        v = variables[name]
        if isinstance(v, (dict, list)) or v is None:
            raise Unsupported(FEATURE, f"template var {name!r} is not a scalar")
        return _js_string(v)

    return _SIMPLE_VAR.sub(sub, template)


def _render_value(value: Any, variables: dict) -> Any:
    """assertions/index.ts: string values are rendered with nunjucks, list items too; `file://`
    and `package:` values run code or read files and are not mirrored."""
    if isinstance(value, str):
        if value.startswith("file://") or value.startswith("package:"):
            raise Unsupported(FEATURE, "value loaded from file:// or package:")
        return render_template(value, variables)
    if isinstance(value, list):
        out = []
        for v in value:
            if isinstance(v, str):
                if v.startswith("file://"):
                    raise Unsupported(FEATURE, "list value item loaded from file://")
                out.append(render_template(v, variables))
            else:
                out.append(v)
        return out
    return value


# ── assertion ports ────────────────────────────────────────────────────────────

POSITIVE_CONTENT = {"equals", "contains", "icontains", "contains-any", "icontains-any",
                    "contains-all", "icontains-all", "starts-with", "regex", "levenshtein",
                    "is-json"}
SUPPORTED = POSITIVE_CONTENT | {"word-count"}


@dataclass(frozen=True)
class PortedAssertion:
    grader: Callable[[GradeInput], Verdict]
    base_type: str
    inverse: bool
    expected: Optional[str]
    grader_family: Optional[str] = None

    @property
    def content_required(self) -> bool:
        return self.base_type in POSITIVE_CONTENT and not self.inverse


def _verdict(passed: bool, gid: str, detail: str) -> Verdict:
    return Verdict(passed=passed, score=1.0 if passed else 0.0,
                   severity="none" if passed else "med", detail=detail, grader_id=gid)


def _is_js_zero(value: Any) -> bool:
    """JS `=== 0` (assertions/index.ts `applyAssertionWeight`). 0 and 0.0 match; '0' and false do not.

    bool is a subclass of int in Python, so `False == 0` is True here; JS `false === 0` is not.
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0


def port_assertion(assertion: Any, variables: dict) -> PortedAssertion:
    """Build a grader that mirrors promptfoo's handler for one assertion, or raise Unsupported.

    `weight: 0` is special in promptfoo: the handler still runs and the score is recorded, but
    `applyAssertionWeight` forces `pass: true` (`weight === 0`). The port does the same, so a
    zero-weight check is vacuous rather than a perfect catcher of every mutant.
    """
    zero = isinstance(assertion, dict) and _is_js_zero(assertion.get("weight"))
    try:
        pa = _port_assertion(assertion, variables)
    except Unsupported as e:
        # promptfoo forces the pass AFTER the handler runs, so the handler's own result does not
        # matter: a model-graded, script or unported assertion with weight 0 can never fail a test
        # either. Counting it as "not ported" would hide a check that asserts nothing, so it gets
        # its own category, and that category fails the gate. An assertion promptfoo itself
        # rejects is not forced to pass, so it keeps its INVALID skip.
        if zero and e.category != INVALID:
            raise Unsupported(FORCED_PASS, f"{assertion['type']} has weight 0 ({e.reason})") from None
        raise
    if zero:
        atype = assertion["type"]
        gid = f"promptfoo:{atype}"

        def g(inp: GradeInput) -> Verdict:
            return _verdict(True, gid, "weight 0: promptfoo records the score but always passes")
        return PortedAssertion(g, pa.base_type, pa.inverse, pa.expected, pa.grader_family)
    return pa


def _port_assertion(assertion: Any, variables: dict) -> PortedAssertion:
    """The type-specific port, before `weight: 0` is applied."""
    if not isinstance(assertion, dict):
        raise Unsupported(FEATURE, "assertion given as a string shorthand or file reference")
    atype = assertion.get("type")
    if not isinstance(atype, str) or not atype:
        raise Unsupported(INVALID, "assertion has no type")
    if atype == "assert-set":
        raise Unsupported(FEATURE, "assert-set (grouped assertions with their own threshold)")
    inverse = atype.startswith("not-")  # index.ts isAssertionInverse
    base = atype[4:] if inverse else atype
    if base in _MODEL_GRADED_TYPES or base.startswith("promptfoo:redteam:"):
        raise Unsupported(MODEL_GRADED, f"{atype} is model-graded")
    if base in _SCRIPT_TYPES:
        raise Unsupported(SCRIPT, f"{atype} runs user code")
    if base not in SUPPORTED:
        raise Unsupported(NOT_PORTED, f"{atype} is not ported yet")
    if assertion.get("transform") is not None:
        raise Unsupported(FEATURE, "assertion transform runs user code on the output")
    value = _render_value(assertion.get("value"), variables)
    gid = f"promptfoo:{atype}"

    def flip(ok: bool) -> bool:
        return ok != inverse

    if base == "equals":  # equals.ts
        if isinstance(value, (dict, list)):
            expected_obj = value

            def g(inp: GradeInput) -> Verdict:
                try:
                    ok = _deep_strict_equal(expected_obj, _json_parse(inp.text or ""))
                except ValueError:
                    return _verdict(inverse, gid, "output is not JSON")
                return _verdict(flip(ok), gid, "deep-equal JSON")
            return PortedAssertion(g, base, inverse, None)
        if value is None:
            raise Unsupported(FEATURE, "equals without a value")
        exp = _js_string(value)
        form = assertion.get("normalizeUnicode")
        exp_n = _normalize(exp, form)

        def g(inp: GradeInput) -> Verdict:
            return _verdict(flip(exp_n == _normalize(inp.text or "", form)), gid, f"equals {exp!r}")
        return PortedAssertion(g, base, inverse, exp)

    if base in ("contains", "icontains", "contains-any", "icontains-any", "contains-all",
                "icontains-all"):  # contains.ts handleContainsValue
        ignore_case = base.startswith("i")
        mode = "single" if base in ("contains", "icontains") else base.rsplit("-", 1)[1]
        form = assertion.get("normalizeUnicode") if (mode == "single" and not ignore_case) else None
        if mode == "single":
            if isinstance(value, bool) or not (
                    (isinstance(value, str) and value != "")
                    or (isinstance(value, (int, float)) and not (isinstance(value, float) and math.isnan(value)))):
                raise Unsupported(INVALID, f'"{base}" needs a non-empty string or number value')
            items = [_js_string(value)]
        else:
            if not value and not isinstance(value, list):
                raise Unsupported(INVALID, f'"{base}" needs a value')
            if isinstance(value, str):
                value = parse_comma_separated_values(value)
            if not isinstance(value, list):
                raise Unsupported(INVALID, f'"{base}" needs an array value')
            items = [_js_string(v) for v in value]
        if ignore_case:
            needles = [s.lower() for s in items]
        else:
            needles = [_normalize(s, form) for s in items]

        def includes(text: str, needle: str) -> bool:
            if ignore_case:
                return needle in text.lower()
            return needle in _normalize(text, form)

        def g(inp: GradeInput) -> Verdict:
            t = inp.text or ""
            if mode == "any":
                ok = any(includes(t, s) for s in needles)
            else:
                ok = all(includes(t, s) for s in needles)
            return _verdict(flip(ok), gid, f"{base} {items}")
        return PortedAssertion(g, base, inverse, items[0] if mode == "single" else None)

    if base == "starts-with":  # startsWith.ts
        if not isinstance(value, str) or value == "":
            raise Unsupported(INVALID, '"starts-with" needs a non-empty string value')
        prefix = value

        def g(inp: GradeInput) -> Verdict:
            return _verdict(flip((inp.text or "").startswith(prefix)), gid, f"starts-with {prefix!r}")
        return PortedAssertion(g, base, inverse, prefix)

    if base == "regex":  # regex.ts
        if not isinstance(value, str) or value == "":
            raise Unsupported(INVALID, '"regex" needs a non-empty string value')
        rx = translate_js_regex(value)

        def g(inp: GradeInput) -> Verdict:
            return _verdict(flip(rx.search(_utf16_units(inp.text or "")) is not None), gid,
                            f"regex {value!r}")
        return PortedAssertion(g, base, inverse, None)

    if base == "levenshtein":  # levenshtein.ts
        if not isinstance(value, str):
            raise Unsupported(INVALID, '"levenshtein" needs a string value')
        thr = assertion.get("threshold")
        thr = 5 if thr is None else thr
        if isinstance(thr, bool) or not isinstance(thr, (int, float)):
            raise Unsupported(FEATURE, "levenshtein threshold is not a number")
        target = value

        def g(inp: GradeInput) -> Verdict:
            d = _levenshtein(inp.text or "", target)
            return _verdict(flip(d <= thr), gid, f"levenshtein {d} <= {thr}")
        return PortedAssertion(g, base, inverse, target)

    if base == "is-json":  # json.ts handleIsJson
        if value:
            raise Unsupported(FEATURE, "is-json with a JSON schema (ajv is not mirrored)")

        def g(inp: GradeInput) -> Verdict:
            try:
                _json_parse(inp.text or "")
                ok = True
            except ValueError:
                ok = False
            return _verdict(flip(ok), gid, "valid JSON" if ok else "not valid JSON")
        return PortedAssertion(g, base, inverse, None, None if inverse else "valid_json")

    if base == "word-count":  # wordCount.ts
        if value is None:
            raise Unsupported(INVALID, '"word-count" needs a value')
        if isinstance(value, dict):
            lo, hi = value.get("min"), value.get("max")
            if lo is None and hi is None:
                raise Unsupported(INVALID, '"word-count" object needs min and/or max')
            if any(x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)))
                   for x in (lo, hi)):
                raise Unsupported(FEATURE, '"word-count" min/max that are not numbers')
            if lo is not None and hi is not None and lo > hi:
                raise Unsupported(INVALID, '"word-count" min is greater than max')

            def ok_count(n: int) -> bool:
                return (lo is None or n >= lo) and (hi is None or n <= hi)
            desc = f"word-count in [{lo}, {hi}]"
        else:
            if isinstance(value, bool) or isinstance(value, list):
                raise Unsupported(INVALID, '"word-count" value must be a number or min/max object')
            if isinstance(value, str):
                s = _js_trim(value)
                if s == "":
                    exact = 0.0
                elif re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", s):
                    exact = float(s)
                else:
                    raise Unsupported(FEATURE, "word-count string value outside plain decimals")
            else:
                exact = float(value)

            def ok_count(n: int) -> bool:
                return n == exact
            desc = f"word-count == {_js_string(value) if not isinstance(value, str) else value}"

        def g(inp: GradeInput) -> Verdict:
            n = len(_JS_NON_WS_RUN.findall(_js_trim(inp.text or "")))
            return _verdict(flip(ok_count(n)), gid, f"{desc} (got {n})")
        return PortedAssertion(g, base, inverse, None)

    raise Unsupported(NOT_PORTED, f"{atype} is not ported yet")  # pragma: no cover


# ── YAML that resolves scalars like promptfoo's js-yaml CORE schema ───────────

def _yaml_loader():
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise SystemExit("evalmut: reading a promptfoo config needs PyYAML. "
                         "Install it with: pip install 'evalmut[promptfoo]'")

    class CoreLoader(yaml.SafeLoader):
        """YAML 1.2 core scalars. PyYAML's default is YAML 1.1, where `yes`, `on` and `1:20` are
        not strings; js-yaml (what promptfoo uses, util/yamlLoad.ts) reads them as strings."""

    CoreLoader.yaml_implicit_resolvers = {
        k: [(tag, rx) for tag, rx in v if tag not in (
            "tag:yaml.org,2002:bool", "tag:yaml.org,2002:int", "tag:yaml.org,2002:float")]
        for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    CoreLoader.add_implicit_resolver(
        "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
        list("tTfF"))
    CoreLoader.add_implicit_resolver(
        "tag:yaml.org,2002:int", re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"),
        list("-+0123456789"))
    CoreLoader.add_implicit_resolver(
        "tag:yaml.org,2002:float",
        re.compile(r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
                   r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"),
        list("-+0123456789."))

    def _int(loader, node):
        s = loader.construct_scalar(node)
        if s.startswith("0o"):
            return int(s[2:], 8)
        if s.startswith("0x"):
            return int(s[2:], 16)
        return int(s, 10)

    def _float(loader, node):
        s = loader.construct_scalar(node).lower()
        if s.endswith(".inf"):
            return float("-inf") if s.startswith("-") else float("inf")
        if s == ".nan":
            return float("nan")
        return float(s)

    CoreLoader.add_constructor("tag:yaml.org,2002:int", _int)
    CoreLoader.add_constructor("tag:yaml.org,2002:float", _float)
    return yaml, CoreLoader


# A UTF-16 surrogate escape in the raw YAML (js-yaml / promptfoo writes these as
# "\uD83D\uDE00" or "\U0000D83D\U0000DE00"). Only then does the parsed tree need walking.
_SURROGATE_ESCAPE = re.compile(r"\\(?:u|U0000)[dD][89aAbB][0-9a-fA-F]{2}")


def _join_surrogates(v: Any, *, _seen: Optional[dict[int, Any]] = None) -> Any:
    """PyYAML decodes an escaped pair like "\\ud83d\\ude00" into two lone surrogates; JS strings are
    UTF-16, so for promptfoo that pair IS the emoji. Rejoin pairs so both read the same text.

    Memoized by id() so a YAML alias forest (the same list attached many times) is walked once,
    not once per path. Without that, a small "billion laughs" alias file expands into a walk
    that does not finish in reasonable time.
    """
    if _seen is None:
        _seen = {}
    ident = id(v)
    if ident in _seen:
        return _seen[ident]
    if isinstance(v, str):
        if any(0xD800 <= ord(c) <= 0xDFFF for c in v):
            out = v.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
        else:
            out = v
        _seen[ident] = out
        return out
    if isinstance(v, list):
        out: list = []
        _seen[ident] = out  # record first, so a cycle does not recurse forever
        out.extend(_join_surrogates(x, _seen=_seen) for x in v)
        return out
    if isinstance(v, dict):
        out_d: dict = {}
        _seen[ident] = out_d
        for k, x in v.items():
            out_d[_join_surrogates(k, _seen=_seen)] = _join_surrogates(x, _seen=_seen)
        return out_d
    return v


def load_yaml(text: str) -> Any:
    yaml, loader = _yaml_loader()
    parsed = yaml.load(text, Loader=loader)
    # Most configs have no surrogate escapes. Skip the walk: a YAML alias tree can be huge
    # as a path-expansion even when it is small as a graph.
    if _SURROGATE_ESCAPE.search(text):
        return _join_surrogates(parsed)
    return parsed


# ── config to cases ────────────────────────────────────────────────────────────

@dataclass
class Skip:
    test: str
    assertion: str
    category: str
    reason: str


@dataclass
class AdapterResult:
    path: str
    cases: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    tests_total: int = 0
    assertions_total: int = 0
    assertions_ported: int = 0
    references: Counter = field(default_factory=Counter)
    notes: list = field(default_factory=list)
    # case name -> (the promptfoo assertions it grades, the test vars), so a run can be replayed
    # through promptfoo itself to confirm every verdict the ports gave.
    sources: dict = field(default_factory=dict)

    def skip_counts(self) -> Counter:
        return Counter(s.category for s in self.skipped)

    @property
    def forced_pass(self) -> int:
        """Assertions that promptfoo always passes (weight 0) and evalmut could not mirror."""
        return sum(1 for s in self.skipped if s.category == FORCED_PASS)

    def summary_lines(self) -> list[str]:
        lines = [f"promptfoo input {self.path}: {self.tests_total} tests, "
                 f"{self.assertions_total} assertions; {self.assertions_ported} mirrored, "
                 f"{self.assertions_total - self.assertions_ported} skipped; "
                 f"{len(self.cases)} evalmut cases"]
        for src, n in sorted(self.references.items()):
            lines.append(f"  reference outputs from {src}: {n}")
        for cat, n in self.skip_counts().most_common():
            lines.append(f"  skipped, {cat}: {n}")
        lines.extend(f"  note: {n}" for n in self.notes)
        return lines

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "promptfoo_source_commit": PROMPTFOO_SOURCE_COMMIT,
            "tests": self.tests_total,
            "assertions": self.assertions_total,
            "mirrored": self.assertions_ported,
            "cases": len(self.cases),
            "references": dict(self.references),
            "skipped": dict(self.skip_counts()),
            "forced_pass": self.forced_pass,
            "skipped_detail": [s.__dict__ for s in self.skipped],
            "notes": list(self.notes),
        }


def _maybe_file_path(s: str) -> bool:
    """prompts/utils.ts maybeFilePath, conservatively: a prompt that could be a path is not
    treated as inline text."""
    if "\n" in s:
        return False
    return (s.startswith("file://") or "*" in s or "/" in s or "\\" in s
            or (len(s) >= 3 and s[-3] == ".") or (len(s) >= 4 and s[-4] == ".")
            or bool(re.search(r"\.[A-Za-z0-9]{1,5}(:[\w.]+)?$", s)))


def _prompts(cfg: dict) -> tuple[list[dict], Optional[str]]:
    """Inline prompts as {raw, id, label}. Returns (prompts, reason-unsupported)."""
    raw = cfg.get("prompts")
    if raw is None:
        return [], "config has no prompts"
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, dict):
        return [], "prompts given as a mapping"
    out = []
    for p in raw:
        if isinstance(p, str):
            if _maybe_file_path(p):
                return [], "a prompt is loaded from a file"
            out.append({"raw": p, "id": None, "label": p})
        elif isinstance(p, dict):
            text = p.get("raw") or p.get("id")
            if not isinstance(text, str) or _maybe_file_path(text):
                return [], "a prompt is loaded from a file"
            out.append({"raw": text, "id": p.get("id"), "label": p.get("label") or text})
        else:
            return [], "unrecognized prompt entry"
    for p in out:
        try:
            json.loads(p["raw"])
            return [], "a prompt is JSON (promptfoo re-serializes it)"
        except ValueError:
            pass
    return out, None


def _is_echo_only(cfg: dict) -> bool:
    provs = cfg.get("providers")
    if isinstance(provs, str):
        provs = [provs]
    if not isinstance(provs, list) or not provs:
        return False
    for p in provs:
        pid = p if isinstance(p, str) else (p.get("id") if isinstance(p, dict) else None)
        if pid != "echo":
            return False
        if isinstance(p, dict) and (p.get("transform") or (p.get("config") or {}).get("transformResponse")):
            return False
    return True


def _test_prompts(sel: Any, prompts: list[dict]) -> tuple[list[dict], Optional[str]]:
    if sel is None:
        return prompts, None
    if not isinstance(sel, list) or any(not isinstance(s, str) or "*" in s for s in sel):
        return [], "test prompt filter with wildcards"
    return [p for p in prompts if p["label"] in sel or (p["id"] is not None and p["id"] in sel)], None


def _has_output_transform(opts: Any) -> bool:
    return isinstance(opts, dict) and any(opts.get(k) for k in ("transform", "postprocess"))


def load_promptfoo(path: str, *, composite: bool = True) -> AdapterResult:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SystemExit(f"evalmut: cannot read {path} as UTF-8 text: {e}")
    if any(ch in text for ch in ("\u2028", "\u2029", "\x85")):
        # PyYAML reads these as line breaks (YAML 1.1); js-yaml does not. Measured: a quoted
        # scalar holding U+2028 came back with different text from each parser.
        raise SystemExit(f"evalmut: {path} contains a raw U+2028, U+2029 or U+0085 character; "
                         "PyYAML and promptfoo's js-yaml read it differently. Write it as an "
                         "escape inside double quotes.")
    try:
        cfg = load_yaml(text)
    except RecursionError:
        raise SystemExit(f"evalmut: {path} has a self-referencing YAML alias; not a promptfoo config")
    except Exception as e:  # yaml.YAMLError, including tags the core schema does not construct
        if type(e).__module__.split(".")[0] != "yaml":
            raise
        raise SystemExit(f"evalmut: {path} is not valid YAML: {' '.join(str(e).split())}")
    if not isinstance(cfg, dict):
        raise SystemExit(f"evalmut: {path} is not a promptfoo config (top level is not a mapping)")
    res = AdapterResult(path=str(path))
    tests = cfg.get("tests")
    if tests is None:
        tests = []
    if isinstance(tests, str):
        res.notes.append("tests are loaded from a file (" + tests + "); only inline tests are read")
        tests = []
    elif not isinstance(tests, list):
        res.notes.append(f"tests is a {type(tests).__name__}, not a list; no tests were read")
        tests = []
    default = cfg.get("defaultTest") or {}
    if isinstance(default, str):
        res.notes.append("defaultTest is loaded from a file; its assertions were not read")
        default = {}
    elif not isinstance(default, dict):
        res.notes.append(f"defaultTest is a {type(default).__name__}, not a mapping; ignored")
        default = {}
    if isinstance(cfg.get("scenarios"), list) and cfg["scenarios"]:
        res.notes.append("scenarios are not expanded; only top-level tests are read")
    echo = _is_echo_only(cfg)
    prompts, prompt_problem = _prompts(cfg) if echo else ([], None)
    if echo and prompt_problem:
        res.notes.append(f"echo provider, but {prompt_problem}; rendered-prompt references unavailable")

    for ti, test in enumerate(tests, 1):
        if not isinstance(test, dict):
            res.notes.append(f"test {ti} is a file reference or string; not read")
            continue
        res.tests_total += 1
        label = f"t{ti}" + (f" {test['description']}" if isinstance(test.get("description"), str) else "")
        bad = _first_bad_shape((("options", test.get("options")),
                                ("metadata", test.get("metadata")),
                                ("defaultTest.metadata", default.get("metadata"))))
        if bad:
            res.notes.append(f"{label}: {bad}; test not read")
            continue
        # evaluator/engine.ts prepareTestCaseForEval: how defaultTest merges into a test.
        d_opts = default.get("options") if isinstance(default.get("options"), dict) else {}
        opts = {**d_opts, **(test.get("options") or {})}
        disable_default = opts.get("disableDefaultAsserts") is True
        raw_assert = test.get("assert")
        if raw_assert is not None and not isinstance(raw_assert, list):
            res.notes.append(f"{label}: assert is a {type(raw_assert).__name__}, not a list; test not read")
            continue
        raw_default_assert = default.get("assert")
        if raw_default_assert is not None and not isinstance(raw_default_assert, list):
            res.notes.append(
                f"{label}: defaultTest.assert is a {type(raw_default_assert).__name__}, not a list; test not read")
            continue
        asserts = list(raw_assert or [])
        if not disable_default:
            asserts = list(raw_default_assert or []) + asserts
        res.assertions_total += len(asserts)
        raw_vars = test.get("vars")
        default_vars = default.get("vars")
        if raw_vars is not None and not isinstance(raw_vars, dict):
            res.notes.append(f"{label}: vars is a {type(raw_vars).__name__}, not a mapping; test not read")
            continue
        if default_vars is not None and not isinstance(default_vars, dict):
            res.notes.append(
                f"{label}: defaultTest.vars is a {type(default_vars).__name__}, not a mapping; test not read")
            continue
        variables = dict(default_vars or {})
        variables.update(raw_vars or {})
        # evaluatorHelpers.ts renderPrompt drops ONE trailing "\n" from every string var, and the
        # assertion values see the same stripped vars (measured against promptfoo 0.127.0).
        variables = {k: (v[:-1] if isinstance(v, str) and v.endswith("\n") else v)
                     for k, v in variables.items()}
        threshold = test.get("threshold", default.get("threshold"))
        scoring = test.get("assertScoringFunction") or default.get("assertScoringFunction")
        provider_override = test.get("provider") or default.get("provider")
        prompt_filter = test.get("prompts", default.get("prompts"))
        provider_filter = test.get("providers", default.get("providers"))
        metadata = {**(default.get("metadata") or {}), **(test.get("metadata") or {})}
        meta = metadata.get("evalmut") or {}
        if not isinstance(meta, dict):
            meta = {}

        def skip_all(cat: str, why: str):
            for a in asserts:
                t = a.get("type", "?") if isinstance(a, dict) else str(a)
                res.skipped.append(Skip(label, t, cat, why))

        if _has_output_transform(opts):
            skip_all(FEATURE, "test or defaultTest options transform/postprocess the output")
            continue
        if any(isinstance(v, list) for v in variables.values()):
            skip_all(FEATURE, "array vars expand into several promptfoo cases")
            continue
        if any(isinstance(v, str) and ("{{" in v or "{%" in v or v.startswith("file://"))
               for v in variables.values()):
            skip_all(FEATURE, "a var is a template or a file:// reference")
            continue
        if threshold is not None or scoring is not None:
            res.notes.append(f"{label}: test threshold or scoring function; per-assertion cases only")

        # Reference outputs promptfoo itself would grade for this test.
        refs: list[tuple[str, str, str]] = []  # (source, suffix, text)
        po = test.get("providerOutput")
        if po == "":
            po = None  # evaluator/runEval.ts: `if (test.providerOutput)`, so "" calls the provider
        if isinstance(po, str):
            refs.append(("providerOutput", "", po))
        elif po is not None:
            skip_all(FEATURE, "providerOutput is an object (outputString would be its JSON)")
            continue
        elif (echo and prompts and not provider_override
              and (provider_filter is None or "echo" in provider_filter)):
            chosen, why = _test_prompts(prompt_filter, prompts)
            if why:
                skip_all(FEATURE, why)
                continue
            for pr in chosen:
                try:
                    text = render_template(pr["raw"], variables)
                except Unsupported as e:
                    res.notes.append(f"{label}: prompt not rendered ({e.reason})")
                    continue
                suffix = f" [{pr['id'] or pr['label'][:24]}]" if len(prompts) > 1 else ""
                refs.append(("echo provider (rendered prompt)", suffix, text))

        ported: list[tuple[int, dict, PortedAssertion]] = []
        for ai, a in enumerate(asserts, 1):
            t = a.get("type", "?") if isinstance(a, dict) else str(a)
            try:
                pa = port_assertion(a, variables)
            except Unsupported as e:
                res.skipped.append(Skip(label, t, e.category, e.reason))
                continue
            ported.append((ai, a, pa))

        if not refs:
            mirrored_here = 0
            for ai, a, pa in ported:
                if pa.base_type == "equals" and not pa.inverse and pa.expected is not None \
                        and not a.get("normalizeUnicode"):
                    name = f"{label} #{ai} {a['type']}"
                    res.cases.append(_case(name, pa, pa.expected, meta))
                    res.sources[name] = ([a], variables)
                    res.references["equals value"] += 1
                    mirrored_here += 1
                else:
                    res.skipped.append(Skip(label, a["type"], NO_REFERENCE,
                                            "no providerOutput, no echo provider"))
            res.assertions_ported += mirrored_here
            continue

        res.assertions_ported += len(ported)
        for src, suffix, text in refs:
            res.references[src] += 1
            for ai, a, pa in ported:
                name = f"{label}{suffix} #{ai} {a['type']}"
                res.cases.append(_case(name, pa, text, meta))
                res.sources[name] = ([a], variables)
            if (composite and len(ported) >= 2 and len(ported) == len(asserts)
                    and threshold is None and scoring is None):
                name = f"{label}{suffix} all {len(ported)} asserts"
                res.cases.append(_composite(name, [pa for _, _, pa in ported], text, meta))
                res.sources[name] = ([a for _, a, _ in ported], variables)
    return res


def is_promptfoo_results(path: str) -> bool:
    """A `promptfoo eval -o results.json` export: top-level `results.results` rows."""
    if Path(path).suffix.lower() != ".json":
        return False
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(d, dict) and isinstance(d.get("results"), dict) \
        and isinstance(d["results"].get("results"), list)


def _first_bad_shape(checks) -> Optional[str]:
    """The first (name, value) whose value is present but not a mapping, as a note fragment.

    A wrong-typed key used to end the whole file with a leaked `TypeError` or `AttributeError`
    that named neither the test nor the key. Like `assert` and `vars`, it now skips that one test.
    """
    for name, value in checks:
        if value is not None and not isinstance(value, dict):
            return f"{name} is a {type(value).__name__}, not a mapping"
    return None


def load_promptfoo_results(path: str, *, composite: bool = True) -> AdapterResult:
    """Use the outputs a real `promptfoo eval` produced as references. Each row carries the
    provider's output and promptfoo's own verdict per assertion (gradingResult.componentResults),
    so every port is checked against promptfoo on that output before evalmut mutates it."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    res = AdapterResult(path=str(path))
    for ri, row in enumerate(d["results"]["results"], 1):
        if not isinstance(row, dict) or not isinstance(row.get("testCase") or {}, dict):
            res.notes.append(f"result row {ri} is not a promptfoo result object; not read")
            continue
        tc = row.get("testCase") or {}
        res.tests_total += 1
        desc = tc.get("description")
        prov = row.get("provider") or {}
        plabel = prov.get("label") or prov.get("id") if isinstance(prov, dict) else None
        label = f"r{ri}" + (f" {desc}" if isinstance(desc, str) else "") + (f" [{plabel}]" if plabel else "")
        raw_assert = tc.get("assert")
        if raw_assert is not None and not isinstance(raw_assert, list):
            res.notes.append(
                f"{label}: testCase.assert is a {type(raw_assert).__name__}, not a list; not read")
            continue
        bad = _first_bad_shape((("response", row.get("response")),
                                ("vars", row.get("vars")),
                                ("testCase.vars", tc.get("vars")),
                                ("testCase.options", tc.get("options")),
                                ("testCase.metadata", tc.get("metadata")),
                                ("gradingResult", row.get("gradingResult"))))
        components = ((row.get("gradingResult") or {}).get("componentResults")
                      if not bad else None)
        if not bad and components is not None and not (
                isinstance(components, list) and all(isinstance(c, dict) for c in components)):
            bad = "gradingResult.componentResults is not a list of objects"
        if bad:
            res.notes.append(f"{label}: {bad}; not read")
            continue
        asserts = list(raw_assert or [])
        res.assertions_total += len(asserts)
        out = (row.get("response") or {}).get("output")
        # failureReason 2 is ResultFailureReason.ERROR (the provider failed); 1 is an assertion
        # failure, whose `error` field is just the assertion's reason.
        if not isinstance(out, str) or row.get("failureReason") == 2:
            for a in asserts:
                res.skipped.append(Skip(label, a.get("type", "?") if isinstance(a, dict) else str(a),
                                        NO_REFERENCE, "row has no string output"))
            continue
        opts = tc.get("options") or {}
        if _has_output_transform(opts):
            for a in asserts:
                res.skipped.append(Skip(label, a.get("type", "?") if isinstance(a, dict) else str(a),
                                        FEATURE, "options transform/postprocess the output"))
            continue
        variables = {k: (v[:-1] if isinstance(v, str) and v.endswith("\n") else v)
                     for k, v in (row.get("vars") or tc.get("vars") or {}).items()}
        meta = ((tc.get("metadata") or {}).get("evalmut") or {})
        meta = meta if isinstance(meta, dict) else {}
        recorded = list(((row.get("gradingResult") or {}).get("componentResults")) or [])
        ported = []
        for ai, a in enumerate(asserts, 1):
            t = a.get("type", "?") if isinstance(a, dict) else str(a)
            try:
                pa = port_assertion(a, variables)
            except Unsupported as e:
                res.skipped.append(Skip(label, t, e.category, e.reason))
                continue
            ours = pa.grader(GradeInput(text=out, expected=pa.expected)).passed
            theirs = next((c.get("pass") for c in recorded if c.get("assertion") == a), None)
            if theirs is not None and bool(theirs) != ours:
                res.skipped.append(Skip(label, t, DISAGREES, f"ours={ours} promptfoo={theirs}"))
                continue
            if not ours:
                res.skipped.append(Skip(label, t, REF_FAILS, "the recorded output fails it"))
                continue
            ported.append((ai, a, pa))
        if not ported:
            continue
        res.references["promptfoo results export"] += 1
        res.assertions_ported += len(ported)
        for ai, a, pa in ported:
            name = f"{label} #{ai} {a['type']}"
            res.cases.append(_case(name, pa, out, meta))
            res.sources[name] = ([a], variables)
        if (composite and len(ported) >= 2 and len(ported) == len(asserts)
                and tc.get("threshold") is None and not tc.get("assertScoringFunction")):
            name = f"{label} all {len(ported)} asserts"
            res.cases.append(_composite(name, [pa for _, _, pa in ported], out, meta))
            res.sources[name] = ([a for _, a, _ in ported], variables)
    disagree = sum(1 for s in res.skipped if s.category == DISAGREES)
    if disagree:
        res.notes.append(f"{disagree} assertion(s) graded differently by the port than promptfoo "
                         "recorded; they were left out")
    return res


def _decl(meta: dict, content_required: bool) -> dict:
    tags = meta.get("tags") or ()
    tol = meta.get("tolerates") or ()
    cr = meta.get("content_required")
    return {
        "tags": tuple(tags) if isinstance(tags, (list, tuple)) else (),
        "tolerates": tuple(tol) if isinstance(tol, (list, tuple)) else (),
        "content_required": cr if isinstance(cr, bool) else content_required,
    }


def _case(name: str, pa: PortedAssertion, text: str, meta: dict) -> EvalCase:
    return EvalCase(name, pa.grader, GradeInput(text=text, expected=pa.expected),
                    grader_family=pa.grader_family,
                    intent=f"promptfoo {'not-' if pa.inverse else ''}{pa.base_type}",
                    **_decl(meta, pa.content_required))


def _composite(name: str, pas: list, text: str, meta: dict) -> EvalCase:
    """A promptfoo test passes when every assertion passes (assertionsResult.ts testResult, no
    threshold). Built only when every assertion in the test was mirrored."""
    ids = "+".join(f"{'not-' if p.inverse else ''}{p.base_type}" for p in pas)
    gid = f"promptfoo:test[{ids}]"

    def g(inp: GradeInput) -> Verdict:
        for p in pas:
            v = p.grader(inp)
            if not v.passed:
                return _verdict(False, gid, v.detail)
        return _verdict(True, gid, "all assertions passed")
    return EvalCase(name, g, GradeInput(text=text),
                    intent="promptfoo test (all assertions)",
                    **_decl(meta, any(p.content_required for p in pas)))


def is_promptfoo_config(path: str) -> bool:
    return Path(path).suffix.lower() in (".yaml", ".yml")


def load_any(path: str) -> Optional[AdapterResult]:
    """A promptfoo config or results export, or None for anything else (a Python suite)."""
    if is_promptfoo_config(path):
        return load_promptfoo(path)
    if is_promptfoo_results(path):
        return load_promptfoo_results(path)
    return None
