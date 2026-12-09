"""Stage 3: find framings, label items twice independently, and measure whether the divide is real."""
import json
import random
import re
from datetime import date

from . import prompts
from .llm.base import parse_json_reply
from .util import clip, log


def _block(items, max_chars):
    lines = []
    for idx, it in enumerate(items):
        text = it.en.replace("\n", " ").replace("<", "‹").replace(">", "›")
        lines.append(f'<item i="{idx}" type="{it.kind}">{clip(text, max_chars)}</item>')
    return "\n".join(lines)


def get_framings(llm, topic, items, store, cfg):
    """Framings are frozen per topic so labels stay comparable across days. Edit the saved
    file by hand and your version is kept."""
    rel = f"topics/{topic['slug']}.json"
    saved = store.read(rel)
    if saved and len(saved.get("framings", [])) >= 2:
        return saved
    a = cfg["analysis"]
    sample = items[:40]
    data = llm.complete_json(prompts.SYSTEM,
                             prompts.propose_framings(topic["topic"], _block(sample, a["max_item_chars"])),
                             tier="smart", max_tokens=1500)
    framings = []
    for n, f in enumerate(data.get("framings", [])[:5], 1):
        if f.get("label"):
            framings.append({"id": f"f{n}", "label": f["label"], "description": f.get("description", "")})
    result = {
        "topic": topic["topic"],
        "has_distinct_framings": bool(data.get("has_distinct_framings")) and len(framings) >= 2,
        "framings": framings,
        "created": date.today().isoformat(),
        "history": (saved or {}).get("history", []),
    }
    store.write(rel, result)
    return result


_OBJECT = re.compile(r"\{[^{}]*\}")


def salvage_label_rows(text):
    """Recover label rows from a reply whose JSON is broken (typically an unescaped quote inside the
    evidence text). The index, label and confidence are read from each object; broken evidence is dropped."""
    rows = []
    for chunk in _OBJECT.findall(text or ""):
        try:
            row = json.loads(chunk)
        except json.JSONDecodeError:
            idx = re.search(r'"i"\s*:\s*(\d+)', chunk)
            lab = re.search(r'"label"\s*:\s*"([^"]*)"', chunk)
            if not (idx and lab):
                continue
            row = {"i": int(idx.group(1)), "label": lab.group(1), "evidence": ""}
            conf = re.search(r'"confidence"\s*:\s*([0-9]*\.?[0-9]+)', chunk)
            if conf:
                row["confidence"] = float(conf.group(1))
        if isinstance(row, dict) and "i" in row and "label" in row:
            rows.append(row)
    return rows


def _label_chunks(items, a, seed):
    """The batches of items one labelling pass sends, in the order it sends them."""
    order = list(range(len(items)))
    if seed is not None:
        random.Random(seed).shuffle(order)
    bs = a["batch_size"]
    return [[items[i] for i in order[start:start + bs]] for start in range(0, len(order), bs)]


def _label_request(topic_name, framings, chunk, a, reverse):
    shown = list(reversed(framings)) if reverse else framings
    return (prompts.SYSTEM, prompts.label(topic_name, shown, _block(chunk, a["max_item_chars"])), "fast", 1500)


def _label_pass(llm, topic_name, framings, items, a, seed, reverse, replies=None):
    """One labelling pass. `replies` may hold the already-fetched reply text of each chunk (from a batch); a chunk
    whose reply is missing or unreadable is simply asked again the normal way."""
    shown = list(reversed(framings)) if reverse else framings
    allowed = {f["id"] for f in framings} | {"none", "unclear"}
    out = {}

    def run_batch(batch, text=None):
        try:
            data = None
            if text is not None:
                try:
                    data = parse_json_reply(text, salvage_label_rows)
                except ValueError:
                    data = None
            if data is None:
                data = llm.complete_json(prompts.SYSTEM,
                                         prompts.label(topic_name, shown, _block(batch, a["max_item_chars"])),
                                         tier="fast", max_tokens=1500, salvage=salvage_label_rows)
        except ValueError:          # unreadable even after the retry: split the batch to isolate the cause
            if len(batch) > 1:
                mid = len(batch) // 2
                run_batch(batch[:mid])
                run_batch(batch[mid:])
            else:
                log.warning("labelling skipped one item: the model's reply could not be read")
            return
        except Exception as e:
            log.warning("labelling batch failed: %s", e)
            return
        if isinstance(data, dict):
            data = data.get("labels", [])
        for row in data:
            try:
                j, lab = int(row["i"]), str(row["label"]).strip()
                if not 0 <= j < len(batch) or lab not in allowed:
                    continue
                try:
                    conf = float(row.get("confidence", 0.5))
                except (TypeError, ValueError):
                    conf = 0.5
                out[batch[j].id] = {"label": lab, "confidence": conf,
                                    "evidence": clip(str(row.get("evidence", "")), 160)}
            except (KeyError, ValueError, TypeError, AttributeError):
                continue

    chunks = _label_chunks(items, a, seed)
    for n, chunk in enumerate(chunks):
        run_batch(chunk, replies[n] if replies and n < len(replies) else None)
    for it in items:
        out.setdefault(it.id, {"label": "unclear", "confidence": 0.0, "evidence": ""})
    return out


def cohens_kappa(xs, ys):
    n = len(xs)
    if n == 0:
        return 0.0
    po = sum(x == y for x, y in zip(xs, ys)) / n
    cats = set(xs) | set(ys)
    pe = sum((xs.count(c) / n) * (ys.count(c) / n) for c in cats)
    if pe >= 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1 - pe)


def label_with_consensus(llm, topic_name, framings, items, cfg):
    """Two independent passes (different item order and framing order). An item keeps a label only
    if both passes agree; otherwise it is 'unclear'. Agreement is reported as Cohen's kappa."""
    a = cfg["analysis"]
    fr = framings["framings"]
    r1 = r2 = None
    if getattr(llm, "batching", False):      # both passes in one cheaper batch request (they are independent)
        c1, c2 = _label_chunks(items, a, None), _label_chunks(items, a, 7)
        reqs = ([_label_request(topic_name, fr, c, a, False) for c in c1]
                + [_label_request(topic_name, fr, c, a, True) for c in c2])
        got = llm.complete_many(reqs)
        r1, r2 = got[:len(c1)], got[len(c1):]
    p1 = _label_pass(llm, topic_name, fr, items, a, seed=None, reverse=False, replies=r1)
    p2 = _label_pass(llm, topic_name, fr, items, a, seed=7, reverse=True, replies=r2)
    labels = {}
    for it in items:
        x, y = p1[it.id], p2[it.id]
        labels[it.id] = dict(x) if x["label"] == y["label"] else \
            {"label": "unclear", "confidence": 0.0, "evidence": ""}
    kappa = cohens_kappa([p1[i.id]["label"] for i in items], [p2[i.id]["label"] for i in items])
    return labels, kappa


def divide_report(labels, framings, kappa, cfg):
    a = cfg["analysis"]
    n = len(labels)
    ids = {f["id"] for f in framings["framings"]}
    counts = {f["id"]: 0 for f in framings["framings"]}
    for lab in labels.values():
        if lab["label"] in ids:
            counts[lab["label"]] += 1
    framed = sum(counts.values())
    framed_share = framed / n if n else 0.0
    shares = {k: (v / framed if framed else 0.0) for k, v in counts.items()}
    significant = [k for k, s in shares.items() if s >= a["min_framing_share"]]

    if kappa < a["min_kappa"]:
        verdict = "unreliable"      # the two passes disagree: any split may be imagined
    elif framed < a["min_framed_items"] or framed_share < a["min_framed_share"]:
        verdict = "weak"            # most items are neutral or unlabelled
    elif len(significant) >= 2:
        verdict = "strong"
    else:
        verdict = "one-sided"
    return {"verdict": verdict, "kappa": round(kappa, 2), "n_items": n, "n_framed": framed,
            "framed_share": round(framed_share, 2), "counts": counts,
            "shares": {k: round(v, 2) for k, v in shares.items()}}
