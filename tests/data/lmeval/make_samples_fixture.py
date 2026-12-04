"""Regenerate the lm-eval --log_samples fixtures with the real lm-eval evaluator (no model: a dummy LM
returns canned text).  pip install lm-eval && python make_samples_fixture.py
Writes <name>.yaml and samples_<name>.jsonl next to this file."""
import json, logging, os, tempfile, warnings
from pathlib import Path
logging.disable(logging.CRITICAL); warnings.filterwarnings("ignore")
import yaml
from lm_eval import evaluator
from lm_eval.api.model import LM
from lm_eval.api.task import ConfigurableTask
from lm_eval.utils import handle_non_serializable

HERE = Path(__file__).parent

class Canned(LM):
    def __init__(self, outs):
        super().__init__(); self.outs = outs
    def loglikelihood(self, r): return [(-1.0, False)] * len(r)
    def loglikelihood_rolling(self, r): return [-1.0] * len(r)
    def generate_until(self, reqs): return [self.outs[rq.args[0]] for rq in reqs]

def build(name, cfg_extra, rows):
    """rows: [(question, target, canned model output)]"""
    d = Path(tempfile.mkdtemp()); f = d / "docs.jsonl"
    f.write_text("".join(json.dumps({"q": q, "a": a}, ensure_ascii=False) + "\n" for q, a, _ in rows), encoding="utf-8")
    cfg = dict(task=name, dataset_path="json", dataset_kwargs={"data_files": {"test": str(f)}},
               test_split="test", output_type="generate_until", doc_to_text="{{q}}",
               generation_kwargs={"until": ["\n\n"]})
    cfg.update(cfg_extra)
    if cfg["output_type"] != "generate_until":
        del cfg["generation_kwargs"]
    task = ConfigurableTask(config=dict(cfg))
    res = evaluator.simple_evaluate(model=Canned({q: o for q, _, o in rows}), tasks=[task],
                                    log_samples=True, bootstrap_iters=0, verbosity="CRITICAL")
    shown = dict(cfg); shown["dataset_kwargs"] = {"data_files": {"test": "docs.jsonl"}}
    (HERE / f"{name}.yaml").write_text(yaml.safe_dump(shown, allow_unicode=True, sort_keys=True), encoding="utf-8")
    with open(HERE / f"samples_{name}.jsonl", "w", encoding="utf-8") as fh:
        for s in res["samples"][name]:
            fh.write(json.dumps(s, ensure_ascii=False, default=handle_non_serializable) + "\n")

TF = {"function": "take_first"}
build("gsm_like", dict(
    doc_to_target="{{a}}",
    filter_list=[{"name": "strict", "filter": [{"function": "regex", "regex_pattern": r"#### (\-?[0-9\.\,]+)"}, TF]}],
    metric_list=[{"metric": "exact_match", "aggregation": "mean", "higher_is_better": True,
                  "ignore_case": True, "ignore_punctuation": False,
                  "regexes_to_ignore": [",", r"\$"]}]),
    [("q1", "18", "She sells 9 eggs. #### 18"), ("q2", "1,000", "so #### 1000"), ("q3", "7", "#### 8"),
     ("q4", "$5", "#### 5"), ("q5", "12", "no final marker"), ("q6", "3", "#### 3.")])
build("shortans", dict(
    doc_to_target="a",
    metric_list=[{"metric": "exact_match", "aggregation": "mean", "higher_is_better": True,
                  "ignore_case": True, "ignore_punctuation": True}]),
    [("Capital of France?", ["Paris", "paris, france"], "PARIS!"), ("2+2?", ["4", "four"], "four"),
     ("Color of sky?", ["blue"], "Green"), ("Largest planet?", ["Jupiter"], "jupiter"),
     ("Pet?", ["cat", "dog"], "dog."), ("Empty?", ["x"], "")])
build("mixed_filters", dict(
    doc_to_target="{{a}}",
    filter_list=[{"name": "vote", "filter": [{"function": "majority_vote"}, TF]}],
    metric_list=[{"metric": "exact_match", "aggregation": "mean", "higher_is_better": True}]),
    [("m1", "yes", "yes"), ("m2", "no", "no"), ("m3", "maybe", "Maybe")])
build("lower_strip", dict(
    doc_to_target="{{a}}",
    filter_list=[{"name": "clean", "filter": [{"function": "lowercase"}, {"function": "remove_whitespace"}, TF]}]),
    [("l1", "ok", "  OK \n"), ("l2", "fine", "Fine"), ("l3", "yes", "NO")])
build("mc_acc", dict(output_type="multiple_choice", doc_to_choice=["yes", "no"], doc_to_target="a"),
      [("is sky blue", 0, ""), ("is fire cold", 1, "")])
print("fixtures written")
