"""Look up who stands behind an outlet, from a source about the outlet itself.

News about a trending topic rarely says who owns or funds the outlet reporting it, so the daily extraction finds few
ties. This pass reads the opening of the outlet's Wikipedia article ("Press TV is an Iranian state-funded news
network ...") and hands it to the same claim-extraction agent as any other article: the model proposes ties with an
exact quote, code checks the quote is really in the text and that both parties are named in it, and the proposals
wait for your approval. Wikipedia is a secondary source; the proposal records it as the one asserting the claim, with
the link, so you can judge it and follow it to its own references.

Run by hand (`python kb.py research`); it is not part of the daily job.
"""
import json
import os
import re
import time
from datetime import date, datetime

import requests

from ..http import UA
from ..models import Item
from ..util import clip, log
from . import extract
from .schema import TIE_PREDICATES, norm

API = "https://en.wikipedia.org/w/api.php"
SKIP_DAYS = 90               # an outlet looked up recently is not looked up again until then
MAX_WAIT = 30.0              # the longest we wait when Wikipedia asks us to slow down
PAUSE = 1.0                  # seconds between Wikipedia requests: it rate-limits fast clients (HTTP 429)


class LookupFailed(Exception):
    """Wikipedia could not be reached or refused the request: not the same as 'no page for this outlet'."""


def _path(root):
    return os.path.join(root, "kb", "researched.json")


def _load(root):
    try:
        with open(_path(root), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(root, done):
    os.makedirs(os.path.dirname(_path(root)), exist_ok=True)
    with open(_path(root), "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(sorted(done.items())), f, ensure_ascii=False, indent=1)


def _matches(name, title):
    """The page is about the outlet if its title (without a '(disambiguation)' suffix, and ignoring a leading 'The')
    is the outlet's name or starts with it ('Al Jazeera' -> 'Al Jazeera English'), not merely contains it."""
    strip = lambda x: re.sub(r"^the ", "", norm(x))
    n, t = strip(name), strip(re.sub(r"\s*\(.*?\)\s*$", "", title))
    return bool(n) and (n == t or t.startswith(n + " "))


def _get(params):
    """One Wikipedia API call. Waits between calls, and when Wikipedia says 429 waits as long as it asks (up to
    MAX_WAIT seconds, twice) before giving up with LookupFailed."""
    for attempt in range(3):
        time.sleep(PAUSE)
        try:
            r = requests.get(API, params=params, headers={"User-Agent": UA}, timeout=20)
        except requests.RequestException as e:
            raise LookupFailed(f"Wikipedia could not be reached ({e})")
        if r.status_code == 429 and attempt < 2:
            try:
                wait = float(r.headers.get("Retry-After", ""))
            except ValueError:
                wait = 5.0 * (attempt + 1)
            log.info("Wikipedia asked us to slow down; waiting %.0f s", min(wait, MAX_WAIT))
            time.sleep(min(wait, MAX_WAIT))
            continue
        if r.status_code != 200:
            raise LookupFailed(f"Wikipedia answered HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise LookupFailed("Wikipedia did not return JSON")
    raise LookupFailed("Wikipedia kept answering 'too many requests'")


def intro(name, limit=1500):
    """(title, url, text) of the Wikipedia article about the outlet, or None when there is no clearly matching page.
    Raises LookupFailed when Wikipedia could not be asked, so a failure is never mistaken for 'no page'."""
    found = _get({"action": "query", "list": "search", "srsearch": f'"{name}"', "srlimit": 3, "format": "json"})
    titles = [h.get("title", "") for h in ((found or {}).get("query", {}).get("search") or [])]
    title = next((t for t in titles if _matches(name, t)), None)
    if not title:
        return None
    page = _get({"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1, "redirects": 1,
                 "titles": title, "format": "json"})
    pages = ((page or {}).get("query") or {}).get("pages") or {}
    text = " ".join(str(next(iter(pages.values()), {}).get("extract", "")).split())
    if len(text.split()) < 8:
        return None
    return title, "https://en.wikipedia.org/wiki/" + title.replace(" ", "_"), clip(text, limit)


def candidates(kb, cfg, root, limit=10, today=None):
    """Outlets worth looking up: the ones you named in config.yaml first, then the most covered in your saved reports,
    skipping those that already have a tie in the knowledge base or were looked up recently."""
    today = today or date.today()
    names = [str(x.get("name")) for key in ("news_sites", "news_feeds") for x in (cfg.get(key) or [])
             if isinstance(x, dict) and x.get("name")]
    counts = {}
    for path in sorted(os.listdir(os.path.join(root, "reports"))) if os.path.isdir(os.path.join(root, "reports")) else []:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", path):
            try:
                with open(os.path.join(root, "reports", path), encoding="utf-8") as f:
                    for t in json.load(f):
                        for o in ((t.get("rows") or {}).get("outlets") or []):
                            counts[o.get("name", "")] = counts.get(o.get("name", ""), 0) + int(o.get("n") or 0)
            except (OSError, ValueError, AttributeError):
                continue
    ordered = list(dict.fromkeys(names + [n for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]))
    done = _load(root)
    out = []
    for name in ordered:
        if not name:
            continue
        stamp = done.get(name)
        if stamp:
            try:
                if (today - datetime.strptime(stamp, "%Y-%m-%d").date()).days < SKIP_DAYS:
                    continue
            except ValueError:
                pass
        found = kb.find_exact(name, "outlet")
        if len(found) == 1 and any(c["predicate"] in TIE_PREDICATES and c["status"] != "denied"
                                   for c in kb.claims_of(found[0]["id"], "out")):
            continue
        out.append(name)
        if len(out) >= limit:
            break
    return out


def run(llm, kb, cfg, root, names, day, stats=None):
    """Look each outlet up, propose ties from what the page says, remember the lookups that worked. Returns
    (proposals added, [(name, wikipedia title, 'no page' or 'failed')])."""
    items, report, looked, names_by_url = [], [], [], {}
    for name in names:
        try:
            page = intro(name)
        except LookupFailed as e:
            log.warning("%s: %s", name, e)
            report.append((name, None, "failed"))
            continue
        looked.append(name)                                   # a clean 'no page' is remembered too
        report.append((name, page[0] if page else None, "" if page else "no page"))
        if page:
            title, url, text = page
            it = Item(id=url, kind="article", platform="news", outlet="Wikipedia", text=text, url=url)
            it.about = name                                   # the page is about this outlet
            items.append(it)
            names_by_url[url] = name
    added, failed = 0, []
    if items:
        scoped = dict(cfg, extraction=dict(cfg.get("extraction", {}), max_items=len(items), batch_size=3))
        added = extract.run(llm, items, kb, root, scoped, day, failed, stats)
    unread = {names_by_url[u] for u in failed if u in names_by_url}      # the AI's reply could not be read: retry later
    report = [(n, t, "failed" if n in unread else why) for n, t, why in report]
    done = _load(root)
    for name in looked:
        if name not in unread:
            done[name] = day
    _save(root, done)
    log.info("looked up %d outlet(s), %d proposal(s) added", len(items), added)
    return added, report
