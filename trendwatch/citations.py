"""Check every sentence of the narratives against the articles it is supposed to come from.

The writer model (Sonnet) produces the narratives. A second, cheaper model (Haiku) then reads each sentence next to
the articles the writer saw and answers: which article states this, and quote the words that show it. The code does
not trust that answer: the quote must really appear in the cited article, otherwise the sentence is not counted as
supported. Sentences that no article backs up are flagged in the report instead of being passed off as fact.

Verdicts: supported (an article says it), partial (only partly, or only one detail), unsupported (no article says it),
unchecked (the check itself failed, so nothing is claimed either way).
"""
import re

from . import prompts
from .kb.schema import norm
from .util import clip, log

VERDICTS = ("supported", "partial", "unsupported", "unchecked")
_ABBREVIATIONS = {"u.s", "u.k", "u.n", "e.u", "mr", "mrs", "ms", "dr", "st", "no", "vs", "gen", "sen", "rep", "gov",
                  "lt", "col", "sgt", "prof", "inc", "ltd", "co", "jr", "sr", "etc", "a.m", "p.m"}
_BOUNDARY = re.compile(r"(?<=[.!?])[\"'”’)]*\s+(?=[\"'“‘(]*[A-Z0-9])")


def split_sentences(text):
    """The sentences of `text`, without splitting after common abbreviations such as 'U.S.' or 'Mr.'."""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    out, start = [], 0
    for m in _BOUNDARY.finditer(text):
        words = text[start:m.start()].split()
        last = words[-1].rstrip(".!?").lower() if words else ""
        if text[m.start() - 1] == "." and (last in _ABBREVIATIONS or (len(last) == 1 and last.isalpha())):
            continue                                  # 'U.S.' or 'Mr.' or an initial: not the end of a sentence
        out.append(text[start:m.end()].strip())
        start = m.end()
    if text[start:].strip():
        out.append(text[start:].strip())
    return out


def _item_text(item):
    return norm(getattr(item, "en", "") or getattr(item, "text", ""))


def judge(raw, refs):
    """Turn one verifier answer into (verdict, [item index, ...]). A 'supported' answer only stands if the quote it gives
    is really inside one of the articles it cites; otherwise it drops to 'unchecked' (the claim is not confirmed, but
    the verifier's word alone is not enough to call it wrong either)."""
    if not isinstance(raw, dict):
        return "unchecked", []
    verdict = str(raw.get("verdict", "")).strip().lower()
    ids = [i for i in (raw.get("item_ids") if isinstance(raw.get("item_ids"), list) else [])
           if isinstance(i, int) and 0 <= i < len(refs)]
    if verdict not in VERDICTS[:3]:
        return "unchecked", []
    if verdict == "unsupported":
        return verdict, []
    quote = norm(raw.get("evidence", ""))
    if not ids or len(quote) < 8 or not any(quote in _item_text(refs[i]) for i in ids):
        return "unchecked", ids
    return verdict, ids


def _links(ids, refs, cap=3):
    out, seen = [], set()
    for i in ids:
        r = refs[i]
        if r.url and r.url not in seen:
            seen.add(r.url)
            out.append({"outlet": r.outlet, "url": r.url})
    return out[:cap]


def annotate(llm, narrative, refs, items_block, tier="fast"):
    """Add sentence-level checks to a narrative built by narratives.build(), in place, with one verifier call.
    Adds `common_sentences`, `sentences` on every group, `conflict_checks`, and a `citations` summary."""
    sections = []                                   # (kind, key, sentence)
    for s in split_sentences(narrative.get("common")):
        sections.append(("common", None, s))
    for gi, g in enumerate(narrative.get("groups", [])):
        for s in split_sentences(g.get("distinct")):
            sections.append(("group", gi, s))
    for ci, c in enumerate(narrative.get("conflicts", [])):
        sections.append(("conflict", ci, c))
    if not sections or not refs:
        return narrative

    listing = "\n".join(f'<sentence s="{n}">{s.replace("<", "‹").replace(">", "›")}</sentence>'
                        for n, (_k, _g, s) in enumerate(sections))
    answers = {}
    try:
        data = llm.complete_json(prompts.SYSTEM, prompts.verify_citations(listing, items_block), tier=tier,
                                 max_tokens=min(8000, 150 * len(sections) + 400))
        if isinstance(data, dict):
            data = data.get("sentences", [])
        for row in data if isinstance(data, list) else []:
            if isinstance(row, dict) and isinstance(row.get("s"), int) and 0 <= row["s"] < len(sections):
                answers[row["s"]] = row
    except Exception as e:
        log.warning("citation check failed: %s", e)

    results = []
    for n, (kind, key, sentence) in enumerate(sections):
        verdict, ids = judge(answers.get(n), refs)
        results.append({"text": sentence, "verdict": verdict, "links": _links(ids, refs) if verdict != "unsupported" else []})

    narrative["common_sentences"] = [r for r, s in zip(results, sections) if s[0] == "common"]
    for gi, g in enumerate(narrative.get("groups", [])):
        g["sentences"] = [r for r, s in zip(results, sections) if s[0] == "group" and s[1] == gi]
    narrative["conflict_checks"] = [{"verdict": r["verdict"], "links": r["links"]}
                                    for r, s in zip(results, sections) if s[0] == "conflict"]
    counts = {v: sum(r["verdict"] == v for r in results) for v in VERDICTS}
    narrative["citations"] = {"total": len(results), **counts}
    return narrative


def summary_line(citations):
    """One line for the report, or '' when no check ran."""
    if not citations or not citations.get("total"):
        return ""
    t, ok = citations["total"], citations["supported"]
    flagged = citations["partial"] + citations["unsupported"]
    text = f"Citation check: {ok} of {t} sentences are backed by the articles cited"
    if flagged:
        text += f"; {flagged} flagged as only partly or not supported (marked ⚠)"
    if citations.get("unchecked"):
        text += f"; {citations['unchecked']} could not be checked"
    return text + "."
