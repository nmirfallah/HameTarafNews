"""Evaluation harness: how often is the AI right, what does it cost, and did a change make it better or worse?

You label a few dozen to a hundred cases by hand (eval/labels/<task>.csv, column `expected`). The harness asks the model
the same question the pipeline asks, compares the answers with yours, and appends the result to data/eval/runs.jsonl so
runs of different models and prompts can be compared over time.

Tasks (each mirrors one step of the pipeline, with the same wording and the same 40-per-call chunks):
  leanings  the usual political leaning of an outlet (trendwatch/leanings.py)
  groups    the country/region group of an outlet (trendwatch/groups.py)

A run is never part of the daily job: it only runs when you start it, and it spends real money.
"""
import csv
import glob
import json
import os
import random
from datetime import datetime, timezone

from . import leanings, prompts
from .llm.usage import money
from .stance import cohens_kappa
from .util import log

CHUNK = 40                         # outlets per call, as in the pipeline
LABEL_DIR = os.path.join("eval", "labels")
RUNS_FILE = os.path.join("eval", "runs.jsonl")
UNKNOWN = "unknown"


def _group_key(value):
    return " ".join(str(value or "").split()).lower()


def _clean_leaning(value):
    return leanings.clean(value) or UNKNOWN


def _clean_group(value):
    return _group_key(value) or UNKNOWN


# task -> prompt variants (name -> function(names) -> prompt), the answer field, how to normalise it, the source of
# candidate names, and how a label looks to a human. Add a variant here to compare it with the others.
TASKS = {
    "leanings": {
        "prompts": {"v1": prompts.classify_leanings_v1, "v2": prompts.classify_leanings},
        "field": "leaning",
        "clean": _clean_leaning,
        "source": "outlet_leanings.json",
        "help": "left | center-left | center | center-right | right | unknown",
    },
    "groups": {
        "prompts": {"v1": prompts.classify_outlets},
        "field": "group",
        "clean": _clean_group,
        "source": "outlet_groups.json",
        "help": "for example: US media, Israeli media, Iranian media, International / wire, Unknown",
    },
}


def label_path(task, root="."):
    return os.path.join(root, LABEL_DIR, f"{task}.csv")


def runs_path(root="."):
    return os.path.join(root, RUNS_FILE)


# ---- the labelled cases -----------------------------------------------------------------------------------------

def known_outlets(data_dir="data", cfg=None):
    """Outlets you are likely to recognise, most important first: the ones you named in config.yaml, then the ones that
    appeared in your saved reports, the most often covered first."""
    names = [str(x.get("name")) for key in ("news_feeds", "news_sites") for x in ((cfg or {}).get(key) or [])
             if isinstance(x, dict) and x.get("name")]
    counts = {}
    for path in sorted(glob.glob(os.path.join(data_dir, "reports", "????-??-??.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                topics = json.load(f)
        except (OSError, ValueError):
            continue
        for t in topics if isinstance(topics, list) else []:
            for o in ((t.get("rows") or {}).get("outlets") or []):
                if o.get("name"):
                    counts[o["name"]] = counts.get(o["name"], 0) + int(o.get("n") or 0)
    ordered = names + [n for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return list(dict.fromkeys(ordered))


def make_candidates(task, data_dir="data", n=100, seed=1, root=".", cfg=None, pool="known"):
    """Write eval/labels/<task>.csv with outlets to label and an empty `expected` column for you to fill in.
    pool="known" (default) uses the outlets from config.yaml and your reports, most important first, so they are ones
    you can recognise; pool="cache" takes a random sample of every outlet the pipeline has ever met (mostly obscure).
    Existing labels are kept; only missing rows are added. The model's own answers are deliberately NOT filled in:
    labelling on top of them would make the score measure your agreement with the model instead of its correctness."""
    spec = TASKS[task]
    if pool == "cache":
        with open(os.path.join(data_dir, spec["source"]), encoding="utf-8") as f:
            names = sorted(json.load(f))
        random.Random(seed).shuffle(names)
    else:
        with open(os.path.join(data_dir, spec["source"]), encoding="utf-8") as f:
            cached = set(json.load(f))
        names = [o for o in known_outlets(data_dir, cfg) if o in cached] or known_outlets(data_dir, cfg)
    path = label_path(task, root)
    have = {r["outlet"]: r for r in load_labels(task, root, labelled_only=False)}
    free = [o for o in names if o not in have]
    rows = list(have.values()) + [{"outlet": o, "expected": ""} for o in free[:max(0, n - len(have))]]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["outlet", "expected"])
        w.writeheader()
        w.writerows({"outlet": r["outlet"], "expected": r["expected"]} for r in rows)
    return path, len(rows)


def load_labels(task, root=".", labelled_only=True):
    path = label_path(task, root)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        rows = [{"outlet": (r.get("outlet") or "").strip(), "expected": (r.get("expected") or "").strip()}
                for r in csv.DictReader(f)]
    return [r for r in rows if r["outlet"] and (r["expected"] or not labelled_only)]


# ---- asking the model -------------------------------------------------------------------------------------------

def predict(llm, task, names, prompt="v1"):
    """{outlet: cleaned answer} for `names`, asked the way the pipeline asks (a failed call leaves its outlets out)."""
    spec = TASKS[task]
    build = spec["prompts"][prompt]
    answers = {}
    for start in range(0, len(names), CHUNK):
        chunk = names[start:start + CHUNK]
        try:
            data = llm.complete_json(prompts.SYSTEM, build(chunk), tier="fast", max_tokens=2500)
        except Exception as e:
            log.warning("evaluation call failed: %s", e)
            continue
        if isinstance(data, dict):
            data = data.get("outlets", [])
        for row in data:
            if isinstance(row, dict) and row.get("outlet") in chunk:
                answers[row["outlet"]] = spec["clean"](row.get(spec["field"]))
    return answers


# ---- scoring ----------------------------------------------------------------------------------------------------

def _steps(a, b):
    if a in leanings.LEANINGS and b in leanings.LEANINGS:
        return abs(leanings.LEANINGS.index(a) - leanings.LEANINGS.index(b))
    return None


def score(task, rows, answers):
    """Accuracy and friends. A missing answer counts as 'unknown'. 'unknown' is a legitimate answer: it is right when
    you labelled the case unknown, and otherwise it is a miss (counted in `abstained`, not in `wrong`)."""
    clean = TASKS[task]["clean"]
    expected = [clean(r["expected"]) for r in rows]
    got = [answers.get(r["outlet"], UNKNOWN) for r in rows]
    n = len(rows)
    correct = sum(e == g for e, g in zip(expected, got))
    abstained = sum(g == UNKNOWN and e != UNKNOWN for e, g in zip(expected, got))
    answered = sum(g != UNKNOWN for g in got)
    wrong = n - correct - abstained
    out = {"n": n, "correct": correct, "accuracy": correct / n if n else 0.0, "abstained": abstained, "wrong": wrong,
           "accuracy_when_answered": (sum(e == g for e, g in zip(expected, got) if g != UNKNOWN) / answered)
           if answered else 0.0,
           "kappa": cohens_kappa(expected, got) if n else 0.0}
    if task == "leanings":
        steps = [_steps(e, g) for e, g in zip(expected, got)]
        known = [s for s in steps if s is not None]
        out["within_one_step"] = (sum(s <= 1 for s in known) / len(known)) if known else 0.0
        bucket = lambda x: leanings.BUCKET.get(x, UNKNOWN)
        out["same_side"] = sum(bucket(e) == bucket(g) for e, g in zip(expected, got)) / n if n else 0.0
    out["mistakes"] = [{"outlet": r["outlet"], "expected": e, "got": g}
                       for r, e, g in zip(rows, expected, got) if e != g]
    return out


def run_eval(llm, cfg, task, prompt="v1", model_name=None, note="", root="."):
    """Run one evaluation and append it to eval/runs.jsonl. Returns the record."""
    rows = load_labels(task, root)
    if not rows:
        raise ValueError(f"No labelled cases: fill in the `expected` column of {label_path(task, root)} first "
                         f"(`python eval.py make --task {task}` creates the file).")
    if prompt not in TASKS[task]["prompts"]:
        raise ValueError(f"Unknown prompt {prompt!r} for {task}; choose from {sorted(TASKS[task]['prompts'])}")
    answers = predict(llm, task, [r["outlet"] for r in rows], prompt)
    result = score(task, rows, answers)
    summary = llm.usage.summary((cfg.get("llm") or {}).get("prices"))
    cost = summary["total"]["cost"]
    points = result["accuracy"] * 100
    record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "task": task, "prompt": prompt,
              "model": model_name or llm.models.get("fast"), "note": note,
              **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in result.items() if k != "mistakes"},
              "calls": summary["total"]["calls"], "cost": cost,
              "cost_per_point": (cost / points) if cost is not None and points else None,
              "mistakes": result["mistakes"]}
    path = runs_path(root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


# ---- reading the history ----------------------------------------------------------------------------------------

def load_runs(root=".", task=None):
    path = runs_path(root)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        runs = [json.loads(line) for line in f if line.strip()]
    return [r for r in runs if not task or r["task"] == task]


def pct(x):
    return f"{x * 100:.0f}%"


def _tiny(x):
    """Dollars with enough digits for amounts well below a cent."""
    return money(x) if x >= 0.01 else f"${x:.4f}"


def describe(record, mistakes=10):
    lines = [f"{record['task']} / prompt {record['prompt']} / {record['model']}: "
             f"{record['correct']}/{record['n']} right = {pct(record['accuracy'])}, "
             f"{record['wrong']} wrong, {record['abstained']} 'unknown' where you gave an answer, "
             f"kappa with your labels {record['kappa']:.2f}"]
    if "within_one_step" in record:
        lines.append(f"  within one step of the spectrum: {pct(record['within_one_step'])}, "
                     f"on the right side (left / centre / right): {pct(record['same_side'])}")
    lines.append(f"  right when it answered: {pct(record['accuracy_when_answered'])}; cost {money(record['cost'])} "
                 f"in {record['calls']} calls" +
                 (f", {_tiny(record['cost_per_point'])} per accuracy point" if record.get("cost_per_point") else ""))
    for m in record["mistakes"][:mistakes]:
        lines.append(f"  - {m['outlet']}: you said {m['expected']}, model said {m['got']}")
    if len(record["mistakes"]) > mistakes:
        lines.append(f"  ... and {len(record['mistakes']) - mistakes} more (in {RUNS_FILE})")
    return "\n".join(lines)


def history_table(runs):
    head = f"{'when':<17}{'task':<10}{'prompt':<8}{'model':<20}{'n':>4}{'acc':>6}{'wrong':>7}{'cost':>9}{'$/pt':>9}  note"
    rows = [head]
    for r in runs:
        rows.append(f"{r['time'][:16].replace('T', ' '):<17}{r['task']:<10}{r['prompt']:<8}{str(r['model'])[:19]:<20}"
                    f"{r['n']:>4}{pct(r['accuracy']):>6}{r['wrong']:>7}{money(r['cost']):>9}"
                    f"{_tiny(r['cost_per_point']) if r.get('cost_per_point') else 'n/a':>9}  {r.get('note', '')}")
    return "\n".join(rows)
