"""Read an lm-evaluation-harness run and turn its deterministic metric verdicts into evalmut cases.

    evalmut run samples_mytask_2026-12-04T10-00-00.jsonl --lmeval-task mytask.yaml
    evalmut run mytask.yaml --lmeval-samples samples_mytask_2026-12-04T10-00-00.jsonl

No model is called and nothing touches the network. The input is what `lm_eval --log_samples`
wrote (one JSON object per document: the raw response, the filtered response, the target and the
metric values lm-eval recorded) plus the task YAML that holds the metric and filter settings.

What is mirrored, and from where (EleutherAI/lm-evaluation-harness, commit d6de8164, lm_eval 0.4.13):

  * `exact_match` with `ignore_case`, `ignore_punctuation`, `ignore_numbers`, `regexes_to_ignore`
    (api/metrics.py `exact_match_hf_evaluate`), including numpy's fixed-width string storage
    (trailing NULs are dropped, `lower()` cannot grow a string), and the gold handling of
    `ConfigurableTask.process_results` for `generate_until` (str() cast of a non-string target,
    any-of for a list of targets, i.e. `multiple_target`).
  * the filters `regex`, `take_first`, `remove_whitespace`, `lowercase`, `uppercase`, `map`
    (filters/extraction.py, selection.py, transformation.py), run as lm-eval runs them.

Everything else is skipped and counted by reason, never graded by a lookalike: every other metric
(`acc`, `acc_norm`, `perplexity`, `bleu`, `f1`, ...), other filters, `process_results` functions,
`doc_to_choice`, `hf_evaluate`, repeats above one, and any sample where the port does not
reproduce the verdict lm-eval recorded.

Reference outputs are the model responses lm-eval itself graded, and only ones it scored as passing.
When the task YAML's filter pipeline is reproduced exactly on the recorded raw response, evalmut
mutates the raw response and re-runs filters and metric. Otherwise it mutates the recorded
filtered response and says so.
"""
from __future__ import annotations

import json
import math
import re
import string
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from gradecore import GradeInput, Verdict

from .case import EvalCase
from .promptfoo import AdapterResult, Skip, Unsupported, _verdict

LMEVAL_SOURCE_COMMIT = "d6de81643928d653435c431bae19945d41d32520"
LMEVAL_VERSION = "0.4.13"

MODEL_NOTE = "lm-eval, not a model, graded the reference outputs"
REF_FAILS = "reference output fails this metric (lm-eval recorded the same)"
DISAGREES = "port disagrees with lm-eval's recorded verdict (not used; please report)"
NOT_PORTED = "metric not ported (needs loglikelihood, a model, or other code)"
FEATURE = "unsupported feature"
NO_PARAMS = "metric settings unknown (pass the task YAML)"
NO_REFERENCE = "no usable reference output"
MALFORMED = "the sample has a field of the wrong type (not read)"

_DEFAULT_REGEX = r"#### (\-?[0-9\.\,]+)"


# ── numpy fixed-width string semantics that exact_match inherits ───────────────

class _Arr:
    """A numpy `U` array of strings: one fixed width for every element, set when the array is made
    (the longest element, at least 1) and kept by the character operations, which cut a longer
    result to it (`"İ".lower()` is two characters, so it comes back as one). numpy drops trailing
    NUL characters when it reads an element back."""

    def __init__(self, items: list, width: Optional[int] = None):
        self.width = max([len(s) for s in items] + [1]) if width is None else width
        self.items = [s[:self.width].rstrip("\x00") for s in items]

    def elementwise(self, fn) -> "_Arr":
        return _Arr([fn(x) for x in self.items], self.width)


def _as_arr(v):
    return v if isinstance(v, _Arr) else _Arr(list(v))


def exact_match_list(predictions: list, references: list, regexes_to_ignore=None,
                     ignore_case=False, ignore_punctuation=False, ignore_numbers=False) -> float:
    """lm_eval.api.metrics.exact_match_hf_evaluate, string by string.

    With `regexes_to_ignore=[]` and no other option the function never builds numpy arrays and
    compares the two Python lists with `==`: the score is 1.0 only if every pair is identical."""
    p: Any
    r: Any
    if regexes_to_ignore is not None:
        p, r = list(predictions), list(references)
        for s in regexes_to_ignore:
            p = _Arr([re.sub(s, "", x) for x in (p.items if isinstance(p, _Arr) else p)])
            r = _Arr([re.sub(s, "", x) for x in (r.items if isinstance(r, _Arr) else r)])
    else:
        p, r = _Arr(list(predictions)), _Arr(list(references))
    if ignore_case:
        p, r = _as_arr(p).elementwise(str.lower), _as_arr(r).elementwise(str.lower)
    if ignore_punctuation:
        table = string.punctuation.maketrans("", "", string.punctuation)
        p, r = _as_arr(p).elementwise(lambda x: x.translate(table)), \
            _as_arr(r).elementwise(lambda x: x.translate(table))
    if ignore_numbers:
        table = string.digits.maketrans("", "", string.digits)
        p, r = _as_arr(p).elementwise(lambda x: x.translate(table)), \
            _as_arr(r).elementwise(lambda x: x.translate(table))
    if isinstance(p, _Arr) and isinstance(r, _Arr):
        return sum(1 for a, b in zip(p.items, r.items) if a == b) / len(p.items)
    pl = p.items if isinstance(p, _Arr) else p
    rl = r.items if isinstance(r, _Arr) else r
    return 1.0 if pl == rl else 0.0


def exact_match_score(result: str, gold: Any, params: dict, multiple_target: bool) -> float:
    """ConfigurableTask.process_results, generate_until branch, for the exact_match metric."""
    if multiple_target:
        golds = list(gold) if isinstance(gold, list) else [gold]
        if not all(isinstance(g, str) for g in golds):
            raise Unsupported(FEATURE, "a target list holds a non-string")
        s = exact_match_list([result] * len(golds), golds, **params)
        return 1.0 if s > 0.0 else 0.0
    if not isinstance(gold, str):
        if isinstance(gold, (bool, int, float)):
            gold = str(gold)          # `type(result)(gold)`
        else:
            raise Unsupported(FEATURE, f"target of type {type(gold).__name__}")
    return exact_match_list([result], [gold], **params)


# ── filters, as lm-eval runs them (each takes one document's responses) ────────

def _f_regex(inst, regex_pattern=_DEFAULT_REGEX, group_select=0, fallback="[invalid]"):
    rx = re.compile(regex_pattern)
    out = []
    for resp in inst:
        if not isinstance(resp, str):
            resp = ""
        match = rx.findall(resp)
        if match:
            match = match[group_select]
            if isinstance(match, tuple):
                match = [m for m in match if m]
                match = match[0] if match else fallback
            match = match.strip()
        else:
            match = fallback
        out.append(match)
    return out


def _f_take_first(inst):
    return inst[0]


def _f_remove_whitespace(inst):
    return [resp.strip() for resp in inst]


def _f_lowercase(inst):
    return [resp.lower() for resp in inst]


def _f_uppercase(inst):
    return [resp.upper() for resp in inst]


def _f_map(inst, mapping_dict=None, default_value=None):
    mapping_dict = {} if mapping_dict is None else mapping_dict
    if not isinstance(mapping_dict, dict):
        raise Unsupported(FEATURE, "map filter mapping_dict is not a dict")
    return [mapping_dict.get(resp, default_value) for resp in inst]


_FILTERS = {"regex": _f_regex, "take_first": _f_take_first, "remove_whitespace": _f_remove_whitespace,
            "lowercase": _f_lowercase, "uppercase": _f_uppercase, "map": _f_map}
_FILTER_KW = {"regex": {"regex_pattern", "group_select", "fallback"},
              "map": {"mapping_dict", "default_value"}}


def build_chain(steps: list) -> list:
    """steps: [(name, kwargs)]. Raises Unsupported for a filter that is not ported."""
    chain = []
    for name, kw in steps:
        if name not in _FILTERS:
            raise Unsupported(FEATURE, f"filter '{name}' not ported")
        kw = dict(kw or {})
        if set(kw) - _FILTER_KW.get(name, set()):
            raise Unsupported(FEATURE, f"filter '{name}' has settings that are not ported")
        if name == "regex":
            try:
                re.compile(kw.get("regex_pattern", _DEFAULT_REGEX))
            except (re.error, TypeError) as e:
                raise Unsupported(FEATURE, f"regex filter pattern: {e}")
        chain.append((name, kw))
    return chain


def apply_chain(chain: list, raw: list):
    """Run the pipeline on one document's raw responses; lm-eval applies it per document."""
    v = raw
    for name, kw in chain:
        v = _FILTERS[name](v, **kw)
    return v


def _a(v) -> str:
    n = type(v).__name__
    return ("an " if n[:1] in "aeiou" else "a ") + n


# ── task YAML ──────────────────────────────────────────────────────────────────

class _Func(str):
    """A `!function` tag: code the adapter never imports or runs."""


MAX_INCLUDE_DEPTH = 16
MAX_TASK_BYTES = 1 << 20


def _read_task_text(path: Path) -> str:
    """Read one task YAML (or an `include:` target) safely: a fifo would block forever and
    /dev/zero would fill memory, so only a regular file of bounded size is read."""
    import os
    import stat
    try:
        st = os.stat(path)
    except OSError as e:
        raise ValueError(f"cannot read {path}: {e.strerror or e}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{path} is not a regular file")
    if st.st_size > MAX_TASK_BYTES:
        raise ValueError(f"{path} is larger than {MAX_TASK_BYTES} bytes; not a task YAML")
    with open(path, "rb") as fh:
        data = fh.read(MAX_TASK_BYTES + 1)
    if len(data) > MAX_TASK_BYTES:
        raise ValueError(f"{path} is larger than {MAX_TASK_BYTES} bytes; not a task YAML")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{path} is not UTF-8: {e}")


MAX_INCLUDE_FILES = 64


def _yaml_load_file(path: Path, seen: Optional[tuple] = None, budget: Optional[list] = None) -> dict:
    try:
        import yaml
    except ImportError:  # pragma: no cover
        raise SystemExit("evalmut: reading an lm-eval task needs PyYAML. "
                         "Install it with: pip install 'evalmut[lmeval]'")

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!function", lambda l, n: _Func(l.construct_scalar(n)))
    path = path.resolve()
    seen = () if seen is None else seen  # the include chain from the root to here
    budget = [MAX_INCLUDE_FILES] if budget is None else budget  # files read in total
    if path in seen:
        raise ValueError(f"include cycle at {path}")
    if len(seen) >= MAX_INCLUDE_DEPTH:
        raise ValueError(f"include chain deeper than {MAX_INCLUDE_DEPTH} files at {path}")
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError(f"more than {MAX_INCLUDE_FILES} task files in one include tree")
    seen = seen + (path,)
    cfg = yaml.load(_read_task_text(path), Loader=Loader)
    if not isinstance(cfg, dict):
        raise ValueError(f"{path} is not a YAML mapping")
    if "include" not in cfg:
        return cfg
    includes = cfg.pop("include")
    merged: dict = {}
    for inc in includes if isinstance(includes, list) else [includes]:
        if not isinstance(inc, str):
            raise ValueError(f"{path}: include entry is {_a(inc)}, not a path")
        ip = Path(inc) if Path(inc).is_absolute() else path.parent / inc
        base = _yaml_load_file(ip, seen, budget)
        base.pop("task_list", None)
        merged.update(base)
    merged.update(cfg)
    return merged


def is_lmeval_task(path: str) -> bool:
    """A lm-eval task YAML: a mapping with `task` and at least one of the dataset or output keys,
    and no promptfoo keys."""
    if Path(path).suffix.lower() not in (".yaml", ".yml"):
        return False
    try:
        import yaml
    except ImportError:
        # Without PyYAML we cannot tell a promptfoo config from an lm-eval task, so name both.
        raise SystemExit("evalmut: reading a YAML file (a promptfoo config or an lm-eval task) "
                         "needs PyYAML. Install it with: pip install 'evalmut[promptfoo]' "
                         "(or 'evalmut[lmeval]', the same dependency)")
    try:
        d = yaml.load(_read_task_text(Path(path)), Loader=type("L", (yaml.SafeLoader,), {}))
    except Exception:
        try:
            # `!function` tags need a constructor to parse at all
            d = _yaml_load_file(Path(path))
        except Exception:
            return False
    if not isinstance(d, dict) or "task" not in d:
        return False
    if {"prompts", "tests", "providers", "defaultTest"} & set(d):
        return False
    return bool({"dataset_path", "output_type", "metric_list", "doc_to_text", "doc_to_target",
                 "filter_list", "include", "generation_kwargs"} & set(d))


def is_lmeval_samples(path: str) -> bool:
    if Path(path).suffix.lower() != ".jsonl":
        return False
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    d = json.loads(line)
                    return isinstance(d, dict) and {"doc_id", "resps", "filtered_resps"} <= set(d)
    except (OSError, ValueError):
        return False
    return False


class TaskSettings:
    """What the YAML says about exact_match and the filter pipelines."""

    def __init__(self):
        self.name: Optional[str] = None
        self.exact_match_params: Optional[dict] = None   # None: not configured
        self.exact_match_skip: Optional[str] = None
        self.pipelines: dict = {}                        # filter name -> chain or Unsupported
        self.notes: list = []


def read_task(path: str) -> TaskSettings:
    ts = TaskSettings()
    try:
        cfg = _yaml_load_file(Path(path))
    except RecursionError:
        ts.exact_match_skip = "task YAML could not be read: a self-referencing YAML alias"
        return ts
    except Exception as e:  # OSError, ValueError (incl. UnicodeDecodeError), yaml.YAMLError
        if not isinstance(e, (OSError, ValueError)) and type(e).__module__.split(".")[0] != "yaml":
            raise
        ts.exact_match_skip = f"task YAML could not be read: {' '.join(str(e).split())}"
        return ts
    ts.name = cfg.get("task") if isinstance(cfg.get("task"), str) else None
    if cfg.get("process_results") is not None:
        ts.exact_match_skip = "the task defines process_results (custom code)"
    elif cfg.get("doc_to_choice") is not None:
        ts.exact_match_skip = "the task sets doc_to_choice (the target is derived from a choice list)"
    elif cfg.get("output_type", "generate_until") != "generate_until":
        ts.exact_match_skip = f"output_type is {cfg.get('output_type')}"
    else:
        ml = cfg.get("metric_list")
        if ml is None:
            ts.exact_match_params = {}
        else:
            entries = [m for m in ml if isinstance(m, dict) and m.get("metric") == "exact_match"] \
                if isinstance(ml, list) else []
            if entries:
                m = entries[-1]       # lm-eval's dict keeps the last entry for a repeated name
                kw = {k: v for k, v in m.items()
                      if k not in ("metric", "aggregation", "higher_is_better", "hf_evaluate")}
                bad = set(kw) - {"regexes_to_ignore", "ignore_case", "ignore_punctuation", "ignore_numbers"}
                rti = kw.get("regexes_to_ignore")
                if m.get("hf_evaluate") is True:
                    ts.exact_match_skip = "hf_evaluate: true loads the Hugging Face metric"
                elif bad:
                    ts.exact_match_skip = f"exact_match settings not ported: {sorted(bad)}"
                elif rti is not None and not (isinstance(rti, list) and all(isinstance(x, str) for x in rti)):
                    ts.exact_match_skip = "regexes_to_ignore is not a list of strings"
                else:
                    try:
                        for x in rti or []:
                            re.compile(x)
                    except re.error as e:
                        ts.exact_match_skip = f"regexes_to_ignore does not compile: {e}"
                    kw["ignore_case"] = bool(kw.get("ignore_case", False))
                    kw["ignore_punctuation"] = bool(kw.get("ignore_punctuation", False))
                    kw["ignore_numbers"] = bool(kw.get("ignore_numbers", False))
                    if ts.exact_match_skip is None:
                        ts.exact_match_params = kw
            else:
                ts.exact_match_skip = "exact_match is not in this task's metric_list"
    fl = cfg.get("filter_list")
    if fl is None:
        ts.pipelines["none"] = build_chain([("take_first", None)])
    elif isinstance(fl, list):
        for f in fl:
            try:
                steps = [(fn["function"], {k: v for k, v in fn.items() if k != "function"})
                         for fn in f["filter"]]
                ts.pipelines[f["name"]] = build_chain(steps)
            except Unsupported as e:
                ts.pipelines[f.get("name", "?") if isinstance(f, dict) else "?"] = e
            except (KeyError, TypeError):
                ts.pipelines[f.get("name", "?") if isinstance(f, dict) else "?"] = \
                    Unsupported(FEATURE, "filter_list entry is malformed")
    return ts


# ── samples to cases ───────────────────────────────────────────────────────────

class LmevalResult(AdapterResult):
    def summary_lines(self) -> list:
        lines = [f"lm-eval input {self.path}: {self.tests_total} samples, "
                 f"{self.assertions_total} metric verdicts; {self.assertions_ported} mirrored, "
                 f"{self.assertions_total - self.assertions_ported} skipped; "
                 f"{len(self.cases)} evalmut cases"]
        for src, n in sorted(self.references.items()):
            lines.append(f"  reference outputs from {src}: {n}")
        for cat, n in self.skip_counts().most_common():
            lines.append(f"  skipped, {cat}: {n}")
        lines.extend(f"  note: {n}" for n in self.notes)
        return lines

    def to_dict(self) -> dict:
        d = super().to_dict()
        d.pop("promptfoo_source_commit", None)
        d["lmeval_source_commit"] = LMEVAL_SOURCE_COMMIT
        d["lmeval_version"] = LMEVAL_VERSION
        return d


def _grader(chain, params, gold, multi, gid):
    def g(inp: GradeInput) -> Verdict:
        raw = inp.text
        try:
            v = apply_chain(chain, [raw]) if chain is not None else raw
            if not isinstance(v, str):
                return _verdict(False, gid, "filtered response is not a string")
            ok = exact_match_score(v, gold, params, multi) > 0.0
        except Unsupported as e:
            return _verdict(False, gid, e.reason)
        return _verdict(ok, gid, "exact_match 1.0" if ok else "exact_match 0.0")
    return g


def _content_required(gold, params, multi) -> bool:
    golds = gold if multi and isinstance(gold, list) else [gold]
    for g in golds:
        s = exact_match_list([""], [str(g) if not isinstance(g, str) else g], **params)
        if s == 0.0:
            return True       # an empty answer does not match this target, so content is required
    return False


def load_lmeval(samples_path: str, task_path: Optional[str]) -> LmevalResult:
    res = LmevalResult(path=str(samples_path))
    ts = read_task(task_path) if task_path else None
    task_label = (ts.name if ts and ts.name else None) or Path(samples_path).stem
    if ts is None:
        res.notes.append("no task YAML given: metric settings (ignore_case and the rest) and filters "
                         "are unknown, so no verdict is mirrored. Pass --lmeval-task.")
    elif ts.exact_match_skip:
        res.notes.append(f"exact_match not mirrored: {ts.exact_match_skip}")
    rows = []
    try:
        with open(samples_path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError as e:
                    raise SystemExit(f"evalmut: {samples_path} line {n} is not JSON: {e}")
                if not isinstance(row, dict):
                    raise SystemExit(f"evalmut: {samples_path} line {n} is not a JSON object; "
                                     "not an lm-eval samples file")
                rows.append(row)
    except (OSError, UnicodeDecodeError) as e:
        raise SystemExit(f"evalmut: cannot read lm-eval samples {samples_path}: {e}")
    for row in rows:
        res.tests_total += 1
        doc_id = row.get("doc_id")
        fname = row.get("filter", "none")
        label = f"{task_label} doc {doc_id if isinstance(doc_id, (int, str)) else '?'}"
        if not isinstance(fname, str):
            label += " [?]"
        else:
            label += f" [{fname}]"
        metrics = row.get("metrics") or []
        if not isinstance(metrics, list):
            res.notes.append(f"{label}: `metrics` is not a list; sample not read")
            continue
        res.assertions_total += len(metrics)
        for m in metrics:
            if not isinstance(m, str):
                res.skipped.append(Skip(label, "?", MALFORMED, f"a metric name is {_a(m)}"))
            elif m != "exact_match":
                res.skipped.append(Skip(label, m, NOT_PORTED, f"metric '{m}'"))
        if "exact_match" not in metrics:
            continue
        bad = None
        if not isinstance(fname, str):
            bad = f"`filter` is {_a(fname)}, not a string"
        else:
            for key in ("arguments", "resps", "filtered_resps"):
                v = row.get(key)
                if v is not None and not isinstance(v, list):
                    bad = f"`{key}` is {_a(v)}, not a list"
                    break
        gold0 = row.get("target")
        if not bad and not (gold0 is None or isinstance(gold0, (str, int, float))
                            and not isinstance(gold0, bool)
                            or isinstance(gold0, list) and all(isinstance(g, str) for g in gold0)):
            bad = f"`target` is {_a(gold0)}, not a string, number or list of strings"
        theirs0 = row.get("exact_match")
        if not bad and isinstance(theirs0, float) and not math.isfinite(theirs0):
            bad = f"the recorded exact_match is {theirs0!r}"
        if bad:
            res.notes.append(f"{label}: {bad}; sample not read")
            res.skipped.append(Skip(label, "exact_match", MALFORMED, bad))
            continue
        if ts is None:
            res.skipped.append(Skip(label, "exact_match", NO_PARAMS, "no task YAML"))
            continue
        if ts.exact_match_skip:
            res.skipped.append(Skip(label, "exact_match", FEATURE, ts.exact_match_skip))
            continue
        params = ts.exact_match_params
        args = row.get("arguments") or []
        resps = row.get("resps") or []
        filt = row.get("filtered_resps") or []
        if not (len(args) == 1 and isinstance(args[0], list) and len(args[0]) == 2
                and isinstance(args[0][1], dict)):
            res.skipped.append(Skip(label, "exact_match", FEATURE, "not a generate_until sample"))
            continue
        if len(resps) != 1 or not isinstance(resps[0], list) or len(resps[0]) != 1 or len(filt) != 1:
            res.skipped.append(Skip(label, "exact_match", FEATURE, "more than one response (repeats)"))
            continue
        raw, result = resps[0][0], filt[0]
        if not isinstance(result, str):
            res.skipped.append(Skip(label, "exact_match", FEATURE,
                                    "the filtered response is not a single string"))
            continue
        gold = row.get("target")
        multi = isinstance(gold, list)
        try:
            ours = exact_match_score(result, gold, params, multi)
        except (Unsupported, re.error, TypeError) as e:
            res.skipped.append(Skip(label, "exact_match", FEATURE, getattr(e, "reason", str(e))))
            continue
        theirs = row.get("exact_match")
        if theirs is not None and (not isinstance(theirs, (int, float)) or isinstance(theirs, bool)):
            res.skipped.append(Skip(label, "exact_match", FEATURE,
                                    f"the recorded exact_match is {_a(theirs)}, not a number"))
            continue
        if theirs is not None and float(theirs) != ours:
            res.skipped.append(Skip(label, "exact_match", DISAGREES, f"ours={ours} lm-eval={theirs}"))
            continue
        if ours != 1.0:
            res.skipped.append(Skip(label, "exact_match", REF_FAILS, "the recorded response fails it"))
            continue
        # Reproduce the filter pipeline on the raw response; only then mutate the raw response.
        chain = ts.pipelines.get(fname)
        mode = "filtered response"
        use_text, use_chain = result, None
        if isinstance(chain, list) and isinstance(raw, str):
            try:
                again = apply_chain(chain, [raw])
            except Exception:
                again = object()
            if again == result:
                use_text, use_chain = raw, chain
                mode = "raw response through the task's filters"
        res.references[mode] += 1
        res.assertions_ported += 1
        gid = "lmeval:exact_match"
        name = f"{label} exact_match"
        tgt = gold if multi else (gold if isinstance(gold, str) else str(gold))
        expected = None if multi else tgt
        res.cases.append(EvalCase(
            name, _grader(use_chain, params, gold, multi, gid),
            GradeInput(text=use_text, expected=expected),
            intent="lm-eval exact_match",
            content_required=_content_required(gold, params, multi)))
        res.sources[name] = ([{"metric": "exact_match", **params}], {"target": gold})
    if res.skip_counts().get(DISAGREES):
        res.notes.append(f"{res.skip_counts()[DISAGREES]} verdict(s) graded differently by the port than "
                         "lm-eval recorded; they were left out")
    if ts is not None and res.references.get("filtered response") and ts.pipelines:
        res.notes.append(f"{res.references['filtered response']} sample(s) mutate the recorded "
                         "filtered response: the task's filter pipeline was not reproduced exactly")
    return res


def load_lmeval_any(path: str, task: Optional[str] = None, samples: Optional[str] = None
                    ) -> Optional[LmevalResult]:
    """samples .jsonl (+ --lmeval-task), or a task YAML (+ --lmeval-samples); None for anything else."""
    if is_lmeval_samples(path):
        return load_lmeval(path, task)
    if is_lmeval_task(path):
        if not samples:
            r = LmevalResult(path=str(path))
            r.notes.append("a task YAML holds settings, not model outputs: pass --lmeval-samples "
                           "FILE (from `lm_eval --log_samples`)")
            return r
        return load_lmeval(samples, path)
    return None
