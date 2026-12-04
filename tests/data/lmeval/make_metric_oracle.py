"""Regenerate metric_oracle_0.4.13.json from the real lm-eval:  pip install lm-eval && python make_metric_oracle.py
Each row: [predictions, references, settings, exact_match recorded from lm_eval.api.metrics.exact_match_hf_evaluate]."""
import json, random
from pathlib import Path
from lm_eval.api.metrics import exact_match_hf_evaluate as real

rnd = random.Random(20261204)
ALPHA = list("abcXYZ 019.,!?-'\"()") + ["\n", "\t", "\x00", "İ", "ß", "ǅ", "Σ", "ς", "é", "e\u0301", "😀",
        "\u00a0", "٣", "²", "ﬁ", "\u212a", "I", "ı", ".\x00"]
RX = [None, [], [r"\."], [r"\s+"], [r"[aeiou]", r"\d"], [r"^The "], [r"(?i)the"], ["\x00"]]
rs = lambda: "".join(rnd.choice(ALPHA) for _ in range(rnd.randint(0, 6)))
def variant(s):
    t = rnd.choice(["same", "case", "punct", "digit", "trail0", "ws", "rand"])
    return {"same": s, "case": s.swapcase(), "punct": s + rnd.choice(".!,"), "digit": s + rnd.choice("12"),
            "trail0": s + "\x00", "ws": " " + s}.get(t) if t != "rand" else rs()
rows = []
for _ in range(2000):
    g = rs(); k = rnd.choice([1, 1, 1, 3])
    golds = [g] + [rs() for _ in range(k - 1)]
    kw = dict(regexes_to_ignore=rnd.choice(RX), ignore_case=rnd.random() < .5,
              ignore_punctuation=rnd.random() < .5, ignore_numbers=rnd.random() < .5)
    preds = [variant(g)] * k
    rows.append([preds, golds, kw, float(real(predictions=preds, references=golds, **kw)["exact_match"])])
Path(__file__).with_name("metric_oracle_0.4.13.json").write_text(
    json.dumps({"lm_eval_version": "0.4.13", "rows": rows}, ensure_ascii=True), encoding="utf-8")
print(len(rows), sum(r[3] == 1.0 for r in rows), "pass")
