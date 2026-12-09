"""Proposes knowledge-base claims from the day's articles, for a human to approve.

The model only PROPOSES. Each proposal carries the exact words of the article that state it, and is kept only if
code confirms that those words really occur in the article and that both parties are named in them. Nothing reaches
claims.jsonl until you approve it (`python kb.py approve <id>`, or paste the line shown in the proposals note into
vault/inbox/). Proposals live in data/kb/proposals.jsonl; a proposal counts as approved once its claim exists.
"""
import json
import os
import re
from email.utils import parsedate_to_datetime

from .. import prompts
from ..llm.base import parse_json_reply
from ..util import clip, log
from .schema import ENTITY_TYPES, PREDICATES, KBError, entity_id, norm
from .store import _hash

STATUSES = ("reported", "alleged", "denied")      # an article never makes a claim "documented" by itself
EXTRACTABLE = tuple(p for p, kind in PREDICATES.items()
                    if kind == "entity" and p not in ("covers", "narrative_aligned_with"))
# What the agent looks for by default: who owns, funds or controls whom. Employment, regulation, sanctions and
# "where is it based" are left out: news about trending topics is full of "Nvidia employs its CEO", which says nothing
# about who stands behind an outlet. Change with extraction.predicates in config.yaml.
TIES = ("owned_by", "funded_by", "publicly_funded_by", "state_linked", "affiliated_with", "part_of")
# At least one party must be a kind of party a media tie matters for: a company linked only to its CEO is not.
RELEVANT_TYPES = ("outlet", "account", "state", "government_body", "movement", "party", "institution")
FIELDS = ("subject", "subject_type", "predicate", "object", "object_type", "status")


# ---------------------------------------------------------------------- storage
def path(root):
    return os.path.join(root, "kb", "proposals.jsonl")


def load(root):
    rows = []
    try:
        with open(path(root), encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        pass
    return rows


def save(root, rows):
    os.makedirs(os.path.dirname(path(root)), exist_ok=True)
    tmp = path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for row in sorted(rows, key=lambda r: r["id"]):
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path(root))


# ----------------------------------------------------------------- identities
def to_date(text):
    """A YYYY-MM-DD date from what an article carries: an ISO date or time ('2026-12-07T08:00:00Z') or an RSS date
    ('Sun, 06 Dec 2026 08:00:00 GMT'). '' when it cannot be read, so an odd date never blocks a proposal."""
    text = str(text or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, IndexError, OverflowError):
        return ""


def _entity_id(kb, name, type_):
    found = kb.find_exact(name, type_) or kb.find_exact(name)
    return found[0]["id"] if len(found) == 1 else entity_id(type_, name)


def claim_id(kb, p):
    """The id the claim will get when approved (the same formula as KBStore.add_claim)."""
    return "c_" + _hash(_entity_id(kb, p["subject"], p["subject_type"]), p["predicate"],
                        _entity_id(kb, p["object"], p["object_type"]), p["status"], p["asserted_by"].casefold(),
                        p["source_url"], "")


def state(kb, p):
    """approved (the claim exists), rejected, or pending."""
    if claim_id(kb, p) in kb.claims:
        return "approved"
    return "rejected" if p.get("rejected") else "pending"


def pending(kb, rows):
    return [p for p in rows if state(kb, p) == "pending"]


# ------------------------------------------------------------------ proposing
def _names(kb, name, type_):
    """The name plus the aliases of the entity it resolves to, so 'IranIntl' in the quote counts."""
    found = kb.find_exact(name, type_) or kb.find_exact(name)
    names = {name}
    if len(found) == 1:
        names |= {found[0]["name"], *found[0]["aliases"]}
    return {norm(n) for n in names if norm(n)}


def _in(text, names):
    return any(f" {n} " in f" {text} " for n in names)


def _named(text, names, type_):
    """Is one of `names` in the normalised text? For a state, its adjective counts too ('Iranian' names Iran, 'Qatari'
    names Qatar): a quote such as 'an Iranian state-owned outlet' does state a tie to the state."""
    if _in(text, names):
        return True
    if type_ != "state":
        return False
    words = text.split()
    return any(len(n) >= 4 and " " not in n and any(w.startswith(n) and 0 < len(w) - len(n) <= 4 for w in words)
               for n in names)


def check(kb, item, raw, allowed=None):
    """A normalised proposal if `raw` is well formed and its quote is genuinely in the article, else None.
    `allowed` limits the predicates (default: every extractable one)."""
    try:
        p = {k: " ".join(str(raw.get(k, "")).split()) for k in FIELDS}
        quote = " ".join(str(raw.get("quote", "")).split())
    except AttributeError:
        return None
    if p["predicate"] not in (allowed or EXTRACTABLE) or p["status"] not in STATUSES:
        return None
    for k in ("subject_type", "object_type"):
        if p[k] not in ENTITY_TYPES:
            p[k] = "other"
    if allowed is not None and not {p["subject_type"], p["object_type"]} & set(RELEVANT_TYPES):
        return None
    if not p["subject"] or not p["object"] or norm(p["subject"]) == norm(p["object"]):
        return None
    q = norm(quote)
    if len(q.split()) < 4 or len(quote.split()) > 60:
        return None
    if not any(q in norm(t) for t in (item.text, item.text_en)):        # the quote must really be in the article
        return None
    subject_names = _names(kb, p["subject"], p["subject_type"])
    about = norm(getattr(item, "about", ""))      # the outlet a page is about: its own sentences need not repeat its name
    if not ((_named(q, subject_names, p["subject_type"]) or (about and about in subject_names))
            and _named(q, _names(kb, p["object"], p["object_type"]), p["object_type"])):
        return None                                                      # both parties must be named in it
    p.update(asserted_by=item.outlet, source_url=item.url if item.url.startswith(("http://", "https://")) else "",
             published=to_date(item.created_at), quote=quote)
    p["id"] = "p_" + _hash(claim_id(kb, p), norm(quote))
    return p


_OBJECT = re.compile(r"\{[^{}]*\}")


def _loose_object(chunk):
    """One object whose JSON is broken (typically a double quote inside the quote text): the plain fields are read
    one by one and the quote is everything between its opening quotation mark and the last one in the object.
    The quote is verified against the article afterwards, so a misread one is simply dropped."""
    simple = {}
    for key in ("i", "subject", "subject_type", "predicate", "object", "object_type", "status"):
        m = re.search(r'"%s"\s*:\s*(?:"([^"]*)"|(\d+))' % key, chunk)
        if m:
            simple[key] = m.group(1) if m.group(1) is not None else m.group(2)
    q = re.search(r'"quote"\s*:\s*"(.*)"\s*\}?\s*$', chunk, re.S)
    if q and simple.get("subject"):
        simple["quote"] = q.group(1)
        return simple
    return None


def salvage_rows(text):
    """Recover from a reply that is not valid JSON: the objects that can be read (a quote with an unescaped double quote
    breaks the whole list otherwise), or [{}] (nothing found) when the reply contains no claim at all, as when the model
    answers in plain words because an article states no tie. None when it holds a claim that cannot be read."""
    rows = []
    for chunk in _OBJECT.findall(text or ""):
        try:
            row = json.loads(chunk)
        except json.JSONDecodeError:
            row = _loose_object(chunk)
        if isinstance(row, dict) and row:
            rows.append(row)
    if rows:
        return rows
    return [{}] if '"subject"' not in (text or "") else None


def _ask(llm, prompt, tier, record=None):
    """The model's list of relations. An unreadable reply is asked for once more, more strictly; if that fails too, the
    start of the reply goes into the log, so the cause can be seen."""
    text = llm.complete(prompts.SYSTEM, prompt, tier, 3000)
    if record is not None:
        record.append(text)
    try:
        return parse_json_reply(text, salvage_rows)
    except ValueError:
        pass
    retry = (prompt + "\n\nYour previous reply was not valid JSON. Reply with ONLY a JSON list (exactly [] if "
             "nothing qualifies), and escape or avoid double quotes inside strings.")
    text = llm.complete(prompts.SYSTEM, retry, tier, 3000)
    if record is not None:
        record.append(text)
    try:
        return parse_json_reply(text, salvage_rows)
    except ValueError:
        log.warning("unreadable claim-extraction reply (%d characters), starting %r ... ending %r", len(text or ""),
                    (text or "")[:200], (text or "")[-120:])
        raise


def propose(llm, items, kb, cfg, day, failed=None, stats=None):
    """Ask the model for relations stated in the articles; return the verified, new proposals. The urls of articles in
    a batch whose reply could not be read at all are added to `failed` (when given), so a caller can try them again."""
    x = cfg.get("extraction", {})
    articles = [it for it in items if it.kind == "article" and len((it.en or "").split()) >= 6][: x.get("max_items", 40)]
    allowed = tuple(p for p in (x.get("predicates") or TIES) if p in EXTRACTABLE) or TIES
    size, found, seen = max(1, x.get("batch_size", 6)), [], set()
    for start in range(0, len(articles), size):
        batch = articles[start:start + size]
        block = "\n".join(f'<item i="{n}" outlet="{it.outlet.replace(chr(34), chr(39))}">'
                          f'{clip(it.en, x.get("max_item_chars", 1200))}</item>' for n, it in enumerate(batch))
        try:
            raws = _ask(llm, prompts.extract_claims(block, allowed), x.get("tier", "fast"),
                        stats.setdefault("replies", []) if stats is not None and stats.get("debug") else None)
        except Exception as e:
            log.warning("claim extraction failed for one batch: %s", e)
            if failed is not None:
                failed.extend(it.url for it in batch)
            continue
        for raw in raws if isinstance(raws, list) else []:
            try:
                item = batch[int(raw["i"])]
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if stats is not None and isinstance(raw, dict) and raw.get("subject"):
                stats["proposed"] = stats.get("proposed", 0) + 1
            p = check(kb, item, raw, allowed)
            if p and stats is not None:
                stats["passed"] = stats.get("passed", 0) + 1
            if p and p["id"] not in seen and claim_id(kb, p) not in kb.claims:
                p["day"] = day
                seen.add(p["id"])
                found.append(p)
    return found


def triple(kb, p):
    """What a proposal says, whoever said it: the same relation reported by ten outlets is one thing to review."""
    return (_entity_id(kb, p["subject"], p["subject_type"]), p["predicate"],
            _entity_id(kb, p["object"], p["object_type"]), p["status"])


MAX_ALSO = 20


def merge_repeats(kb, rows, new):
    """Fold proposals that repeat an already waiting relation into it (listing the extra outlets in `also_by`).
    Returns (the proposals that are really new, whether an existing row changed)."""
    waiting = {triple(kb, p): p for p in rows if state(kb, p) == "pending"}
    fresh, changed = [], False
    for p in new:
        key = triple(kb, p)
        first = waiting.get(key)
        if first is None:
            waiting[key] = p
            fresh.append(p)
            continue
        also = first.setdefault("also_by", [])
        if p["asserted_by"] != first["asserted_by"] and p["asserted_by"] not in also and len(also) < MAX_ALSO:
            also.append(p["asserted_by"])
            changed = True
    return fresh, changed


def run(llm, items, kb, root, cfg, day, failed=None, stats=None):
    """Propose from today's articles and add what is new to data/kb/proposals.jsonl. Returns how many were added."""
    rows = load(root)
    known = {p["id"] for p in rows}
    new, changed = merge_repeats(kb, rows, [p for p in propose(llm, items, kb, cfg, day, failed, stats)
                                            if p["id"] not in known])
    cap = cfg.get("extraction", {}).get("max_pending", 100)
    room = max(0, cap - len(pending(kb, rows)))
    new = new[:room]
    if new or changed:
        save(root, rows + new)
    return len(new)


def review_summary(kb, rows, limit=5):
    """What the report and the email show: how many proposals wait, and the newest few. None when none wait."""
    todo = sorted(pending(kb, rows), key=lambda p: (p["day"], p["id"]), reverse=True)
    return {"total": len(todo), "top": todo[:limit]} if todo else None


# ------------------------------------------------------------------- approving
def _pick(rows, ids):
    by_id = {p["id"]: p for p in rows}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise KBError(f"No proposal with id {', '.join(missing)}. List them with: python kb.py proposals")
    return [by_id[i] for i in ids]


def approve(kb, rows, ids):
    """Turn proposals into claims (adding any new entities). The caller saves the store. Returns the claim ids."""
    out = []
    for p in _pick(rows, ids):
        subject, _ = kb.upsert_entity(p["subject_type"], p["subject"], id_=_entity_id(kb, p["subject"], p["subject_type"]))
        object_, _ = kb.upsert_entity(p["object_type"], p["object"], id_=_entity_id(kb, p["object"], p["object_type"]))
        claim, _ = kb.add_claim(subject["id"], p["predicate"], object_["id"], status=p["status"],
                                asserted_by=p["asserted_by"], source_url=p["source_url"], published=to_date(p.get("published")),
                                note=f'Quote: "{p["quote"]}"', added_by="extraction")
        out.append(claim["id"])
    return out


def reject(root, rows, ids):
    for p in _pick(rows, ids):
        p["rejected"] = True
    save(root, rows)


# ------------------------------------------------------------------- rendering
def inbox_lines(kb, p):
    """The lines to paste into vault/inbox/claims.md to approve this proposal by hand."""
    clean = lambda s: " ".join(str(s).replace("|", "/").split())
    lines = []
    for name, type_ in ((p["subject"], p["subject_type"]), (p["object"], p["object_type"])):
        if not (kb.find_exact(name, type_) or kb.find_exact(name)):
            lines.append(f"- entity | {type_} | {clean(name)}")
    fields = [clean(p["subject"]), p["predicate"], clean(p["object"]), p["status"], clean(p["asserted_by"])]
    if p["source_url"]:
        fields.append(f"source={p['source_url']}")
    if to_date(p.get("published")):
        fields.append(f"published={to_date(p['published'])}")
    fields.append(f'note=Quote: "{clean(p["quote"])}"')
    lines.append("- " + " | ".join(fields))
    return lines


def render_note(kb, rows, limit=100):
    todo = sorted(pending(kb, rows), key=lambda p: (p["day"], p["id"]), reverse=True)
    lines = ["# Proposed claims", "",
             "Found in the day's articles by the AI, each with the exact words that state it (checked by code: the words "
             "occur in the article and both parties are named in them). **Nothing here is in the knowledge base until "
             "you approve it.** The AI can still misread what a sentence means, so read the quote.", "",
             "Approve with `python kb.py approve <id>` (or `--all`), reject with `python kb.py reject <id>`, or paste the "
             "lines below into `inbox/claims.md`. Generated; do not edit.", ""]
    if not todo:
        return "\n".join(lines + ["Nothing waiting."]) + "\n"
    lines += [f"{len(todo)} waiting" + (f" (showing {limit})" if len(todo) > limit else ""), ""]
    for p in todo[:limit]:
        link = f"[{p['asserted_by']}]({p['source_url']})" if p["source_url"] else p["asserted_by"]
        also = p.get("also_by") or []
        lines += [f"## {p['subject']} {p['predicate']} {p['object']} ({p['status']})", "",
                  f"> {p['quote']}", "", f"{link}, {to_date(p.get('published')) or p['day']} · id `{p['id']}`"
                  + (f" · also stated by {', '.join(also)}" if also else ""), "",
                  "```", *inbox_lines(kb, p), "```", ""]
    return "\n".join(lines).rstrip() + "\n"
