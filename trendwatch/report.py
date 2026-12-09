"""Report rendering: Markdown (for GitHub) and a self-contained HTML page (for your browser)."""
import html as _html
import os
import re

from . import citations as _citations
from .llm.usage import lines as usage_lines

NOTE = ("Summaries and labels are written by an AI from headlines and short snippets. They describe "
        "what each group of sources says, not what is true, and they can be wrong. "
        "Left/right labels are your own ratings where you set them; otherwise they are an AI estimate of "
        "the outlet's usual editorial line and are marked as such. "
        "Items in other languages are machine-translated into English, and quotes from them are translations. "
        "Open the linked sources before relying on any of it.")


def _counts(n_signals, n_outlets):
    return f"{n_signals} signals" + (f", {n_outlets} outlets" if n_outlets else "")


def _trend_line(res):
    if res.get("platforms"):
        return f"Trending on {', '.join(res['platforms'])} ({_counts(res['n_signals'], res.get('n_outlets'))})"
    if res.get("watchlist"):
        return "Watchlist topic (no trend signals today)"
    return "Subject chosen manually"


def _rows_md(rows, kind):
    if not rows:
        return "_No data yet._\n"
    out = [f"| {kind} | Items | Label | Confidence | Reference rating |", "|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['name']} | {r['n']} | {r['label']} | {r['confidence']} | {r['reference'] or ''} |")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ Markdown
def _focus_md(focus):
    if not focus:
        return []
    if not focus["items"]:
        return [f"### What {focus['source']} reported", "", f"_Nothing on this topic in the items fetched from {focus['source']}._", ""]
    lines = [f"### What {focus['source']} reported", ""]
    for r in focus["items"]:
        text = r["english"] or r["original"]
        link = f"[{text}]({r['url']})" if str(r.get("url", "")).startswith(("http://", "https://")) else text
        extra = f" ({r['lang_name']}; original: {r['original']})" if r["lang"] != "en" else ""
        lines.append(f"- {link}{extra}")
        lines += [f"  - CHECK: {f}" for f in r.get("flags", [])]
    lines.append("")
    return lines


def _focus_summary_md(info):
    if not info:
        return []
    langs = ", ".join(f"{k} {v}" for k, v in info["languages"].items())
    return [f"## Focus source: {info['name']}", "", f"Found via: {info['found_via']}.",
            f"{info['n_items']} items fetched ({langs}); the translation checks flagged {info['flagged']}; "
            f"it appears in {info['topics_covered']} of {info['topics_total']} analysed topics.", ""]


FLAG = "⚠"


def _flagged(verdict):
    return verdict in ("partial", "unsupported")


def _cited(sentences, fallback, fmt_link, flag_fmt=lambda t: t):
    """The text of a narrative section with each sentence followed by the article(s) behind it, and a warning mark on
    sentences the check could not back up. Without a check (sentences empty) the plain text is used."""
    if not sentences:
        return None
    parts = []
    for s in sentences:
        text = s["text"]
        tags = [fmt_link(l["outlet"], l["url"]) for l in s.get("links", [])[:2]]
        if tags:
            text += " [" + ", ".join(tags) + "]"
        if _flagged(s["verdict"]):
            text += " " + flag_fmt(FLAG + (" only partly supported" if s["verdict"] == "partial" else " not supported"))
        parts.append(text)
    return " ".join(parts)


def _conflict_note(nar, i):
    checks = nar.get("conflict_checks") or []
    return checks[i]["verdict"] if i < len(checks) else ""


def _citation_note(nar):
    return _citations.summary_line(nar.get("citations"))


def render_topic(res):
    lines = [f"## #{res.get('rank', '?')} {res['topic']}", "", f"_{_trend_line(res)}_", ""]
    nar = res.get("narratives")
    if res.get("summary") and not (nar and nar.get("common")):  # the main story replaces the one-liner
        lines += [res["summary"], ""]
    lines += _focus_md(res.get("focus"))

    if nar and (nar["groups"] or nar.get("common")):
        if nar.get("common"):
            cited = _cited(nar.get("common_sentences"), nar["common"], lambda o, u: f"[{o}]({u})" if u else o)
            lines += ["### The main story", "", cited or nar["common"]]
            if nar.get("common_links") and not cited:
                lines.append("Sources: " + ", ".join(f"[{l['outlet']}]({l['url']})" for l in nar["common_links"]))
            lines.append("")
        distinct = [g for g in nar["groups"] if g.get("distinct")]
        similar = [g for g in nar["groups"] if not g.get("distinct")]
        if distinct:
            lines += ["### How each side differs", ""]
            for g in distinct:
                lines.append(f"**{g['group']}** ({g['n_items']} items; {', '.join(g['outlets'])})  ")
                cited = _cited(g.get("sentences"), g["distinct"], lambda o, u: f"[{o}]({u})" if u else o)
                lines.append(cited or g["distinct"])
                if g.get("languages"):
                    lines.append("Translated from: " + ", ".join(g["languages"]))
                if g.get("outlet_notes"):
                    lines.append("Outlet leanings: " + "; ".join(g["outlet_notes"]))
                if g["links"] and not cited:
                    lines.append("Sources: " + ", ".join(f"[{l['outlet']}]({l['url']})" for l in g["links"]))
                lines.append("")
        if similar:
            lines += ["Reported much the same as the main story: " + ", ".join(g["group"] for g in similar), ""]
        if nar.get("conflicts"):
            lines += ["### Points of disagreement", ""] + [
                f"- {c}" + (f" {FLAG} not supported by the articles" if _flagged(_conflict_note(nar, i)) else "")
                for i, c in enumerate(nar["conflicts"])] + [""]
        if _citation_note(nar):
            lines += [f"_{_citation_note(nar)}_", ""]
        if nar.get("unclassified"):
            lines += [f"_{nar['unclassified']} items came from outlets whose origin is unknown "
                      "and are not attributed to any side._", ""]
    else:
        lines += [f"_Not enough attributable coverage to summarise by source group "
                  f"({res['n_items']} items collected)._", ""]

    d = res.get("divide")
    if d:
        lines += ["### Analysis details", f"**Divide verdict: {d['verdict']}**"]
        if "kappa" in d:
            lines.append(f"(labeller agreement kappa {d['kappa']}; "
                         f"{d['n_framed']}/{d['n_items']} items took a clear framing)")
        elif d.get("note"):
            lines.append(d["note"])
        lines.append("")
    fr = res.get("framings", {}).get("framings", [])
    if fr and (d or {}).get("shares"):
        lines += ["| Framing | Meaning | Share of framed items |", "|---|---|---|"]
        for f in fr:
            lines.append(f"| {f['label']} | {f['description']} | {d['shares'].get(f['id'], 0):.0%} |")
        lines.append("")
    if res.get("narrative"):
        lines += [res["narrative"].strip(), ""]
    if res.get("rows"):
        lines += ["**Outlets**", "", _rows_md(res["rows"]["outlets"], "Outlet"),
                  "**Accounts**", "", _rows_md(res["rows"]["accounts"], "Account")]
        quotes = [(r["name"], e) for k in ("outlets", "accounts") for r in res["rows"][k]
                  for e in r["evidence"]]
        for name, e in quotes[:8]:
            lines.append(f"- **{name}**: “{e['quote']}” ({e['url']})")
        lines.append("")
    return "\n".join(lines)


def _also_md(entry):
    lines = [f"### #{entry.get('rank', '?')} {entry['topic']}",
             f"_Trending on {', '.join(entry.get('platforms') or [])} "
             f"({_counts(entry.get('n_signals', 0), entry.get('n_outlets'))})_", ""]
    if entry.get("summary"):
        lines += [entry["summary"], ""]
    for sig in entry.get("signals") or []:
        url = sig.get("url") or ""
        lines.append(f"- [{sig['name']}]({url})" if url.startswith(("http://", "https://")) else f"- {sig['name']}")
    lines.append("")
    return "\n".join(lines)


def _ranked_titles(results, also):
    rows = [(r.get("rank") or 10 ** 6, r["topic"], "") for r in results]
    rows += [(a.get("rank") or 10 ** 6, a["topic"], " (headlines only)") for a in also]
    return sorted(rows, key=lambda row: row[0])


def render(day, results, also=(), focus=None, usage=None, review=None):
    head = [f"# HameTarafNews report {day}", "", f"_{NOTE}_", "", "## Trending now", ""]
    head += [f"{rank}. {title}{tag}" for rank, title, tag in _ranked_titles(results, also)] + [""]
    head += _focus_summary_md(focus)
    out = head + [render_topic(r) for r in results]
    if also:
        out += ["## Also trending (headlines only)", "",
                "_Not analysed in depth. Raise `discovery.topics_per_day` in config.yaml, or set it to 0, to "
                "analyse more of them._", ""] + [_also_md(a) for a in also]
    if review:
        out += ["", "## Claims waiting for your review", "", _review_intro(review), ""]
        for p in review["top"]:
            out += [f"- **{_review_title(p)}**: \"{p['quote']}\" ({_review_src_md(p)}, id `{p['id']}`)"]
    if usage and usage.get("models"):
        out += ["", "## AI usage of this run", ""] + [f"- {x}" for x in usage_lines(usage)]
    return "\n".join(out)


# ---------------------------------------------------------------------- HTML
def _e(x):
    return _html.escape(str(x if x is not None else ""), quote=True)


def _safe_url(u):
    return u if isinstance(u, str) and u.startswith(("http://", "https://")) else ""


def _link(label, url):
    u = _safe_url(url)
    return f'<a href="{_e(u)}" target="_blank" rel="noopener noreferrer">{_e(label)}</a>' if u else _e(label)


def _rows_html(rows, kind):
    if not rows:
        return "<p class='muted'>No data yet.</p>"
    body = "".join(
        f"<tr><td>{_e(r['name'])}</td><td>{_e(r['n'])}</td><td>{_e(r['label'])}</td>"
        f"<td>{_e(r['confidence'])}</td><td>{_e(r['reference'])}</td></tr>" for r in rows)
    return (f"<div class='scroll'><table><tr><th>{_e(kind)}</th><th>Items</th><th>Label</th>"
            f"<th>Confidence</th><th>Reference</th></tr>{body}</table></div>")


def _focus_html(focus):
    if not focus:
        return ""
    name = _e(focus["source"])
    if not focus["items"]:
        return f"<h3>What {name} reported</h3><p class='muted'>Nothing on this topic in the items fetched.</p>"
    rows = []
    for r in focus["items"]:
        marks = "".join(f"<div class='flag'>CHECK: {_e(f)}</div>" for f in r.get("flags", []))
        english = r["english"] or ("" if r["lang"] != "en" else r["original"])
        rows.append(f"<tr><td>{_e(r['lang_name'])}</td><td dir='auto' lang='{_e(r['lang'])}'>{_e(r['original'])}</td>"
                    f"<td>{_link(english or r['original'], r.get('url'))}</td><td>{marks}</td></tr>")
    return (f"<h3>What {name} reported</h3><div class='scroll'><table><tr><th>Language</th><th>Original</th>"
            f"<th>English</th><th>Checks</th></tr>{''.join(rows)}</table></div>")


def _flag_html(verdict, text="", style="color:#ff8a8a"):
    if not _flagged(verdict):
        return ""
    label = text or (FLAG + (" only partly supported" if verdict == "partial" else " not supported"))
    if text:
        label = FLAG + " " + text
    return f" <span style=\"{style}\">{_e(label)}</span>"


def _cited_html(sentences, link_fn, flag_style="color:#ff8a8a"):
    """HTML version of _cited: escaped sentences, each followed by its source link(s) and, if the check could not back it
    up, a warning. None when there was no check."""
    if not sentences:
        return None
    parts = []
    for s in sentences:
        text = _e(s["text"])
        tags = [link_fn(l["outlet"], l["url"]) for l in s.get("links", [])[:2]]
        if tags:
            text += " [" + ", ".join(tags) + "]"
        text += _flag_html(s["verdict"], style=flag_style)
        parts.append(text)
    return " ".join(parts)


def _topic_html(res):
    h = [f"<section class='topic'><h2><span class='rank'>#{_e(res.get('rank', '?'))}</span> "
         f"{_e(res['topic'])}</h2><p class='muted'>{_e(_trend_line(res))}</p>"]
    nar = res.get("narratives")
    if res.get("summary") and not (nar and nar.get("common")):  # the main story replaces the one-liner
        h.append(f"<p>{_e(res['summary'])}</p>")
    h.append(_focus_html(res.get("focus")))

    if nar and (nar["groups"] or nar.get("common")):
        if nar.get("common"):
            links = " · ".join(_link(l["outlet"], l["url"]) for l in nar.get("common_links", []))
            cited = _cited_html(nar.get("common_sentences"), _link)
            h.append("<h3>The main story</h3><div class='story'>"
                     f"<p>{cited or _e(nar['common'])}</p>"
                     + (f"<p class='src'>Sources: {links}</p>" if links and not cited else "") + "</div>")
        distinct = [g for g in nar["groups"] if g.get("distinct")]
        similar = [g for g in nar["groups"] if not g.get("distinct")]
        if distinct:
            h.append("<h3>How each side differs</h3>")
        for g in distinct:
            links = " · ".join(_link(l["outlet"], l["url"]) for l in g["links"])
            cited = _cited_html(g.get("sentences"), _link)
            h.append(
                f"<div class='side'><div class='side-name'>{_e(g['group'])} "
                f"<span class='muted'>({_e(g['n_items'])} items: {_e(', '.join(g['outlets']))})</span></div>"
                f"<p>{cited or _e(g['distinct'])}</p>"
                + (f"<p class='src'>Translated from: {_e(', '.join(g['languages']))}</p>"
                   if g.get("languages") else "")
                + (f"<p class='src'>Outlet leanings: {_e('; '.join(g['outlet_notes']))}</p>"
                   if g.get("outlet_notes") else "")
                + (f"<p class='src'>Sources: {links}</p>" if links and not cited else "") + "</div>")
        if similar:
            h.append("<p class='muted'>Reported much the same as the main story: "
                     f"{_e(', '.join(g['group'] for g in similar))}</p>")
        if nar.get("conflicts"):
            h.append("<h3>Points of disagreement</h3><ul class='diff'>"
                     + "".join(f"<li>{_e(c)}{_flag_html(_conflict_note(nar, i), 'not supported by the articles')}</li>"
                               for i, c in enumerate(nar["conflicts"])) + "</ul>")
        if _citation_note(nar):
            h.append(f"<p class='muted'>{_e(_citation_note(nar))}</p>")
        if nar.get("unclassified"):
            h.append(f"<p class='muted'>{_e(nar['unclassified'])} items came from outlets whose origin "
                     "is unknown and are not attributed to any side.</p>")
    else:
        h.append(f"<p class='muted'>Not enough attributable coverage to summarise by source group "
                 f"({_e(res['n_items'])} items collected).</p>")

    d = res.get("divide")
    inner = []
    if d:
        detail = (f"labeller agreement kappa {d['kappa']}; {d['n_framed']}/{d['n_items']} items took a "
                  f"clear framing") if "kappa" in d else d.get("note", "")
        inner.append(f"<p><strong>Divide verdict: {_e(d['verdict'])}</strong> "
                     f"<span class='muted'>{_e(detail)}</span></p>")
    fr = res.get("framings", {}).get("framings", [])
    if fr and (d or {}).get("shares"):
        rows = "".join(f"<tr><td>{_e(f['label'])}</td><td>{_e(f['description'])}</td>"
                       f"<td>{d['shares'].get(f['id'], 0):.0%}</td></tr>" for f in fr)
        inner.append("<div class='scroll'><table><tr><th>Framing</th><th>Meaning</th>"
                     f"<th>Share of framed items</th></tr>{rows}</table></div>")
    if res.get("narrative"):
        inner.append(f"<p>{_e(res['narrative'].strip())}</p>")
    if res.get("rows"):
        inner += ["<h4>Outlets</h4>", _rows_html(res["rows"]["outlets"], "Outlet"),
                  "<h4>Accounts</h4>", _rows_html(res["rows"]["accounts"], "Account")]
        quotes = [(r["name"], e) for k in ("outlets", "accounts") for r in res["rows"][k]
                  for e in r["evidence"]]
        if quotes:
            inner.append("<h4>Evidence</h4><ul>" + "".join(
                f"<li><strong>{_e(n)}</strong>: “{_e(e['quote'])}” {_link('source', e['url'])}</li>"
                for n, e in quotes[:8]) + "</ul>")
    if inner:
        h.append("<details><summary>Analysis details</summary>" + "".join(inner) + "</details>")
    h.append("</section>")
    return "".join(h)


CSS = """
:root{--bg:#fff;--fg:#1c1c1e;--muted:#6b6b70;--card:#f5f5f7;--line:#d8d8dd;--accent:#0b5fff}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--fg:#ececef;--muted:#9a9aa2;--card:#1e1e22;--line:#34343a;--accent:#6ea2ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 64px}
h1{margin:0 0 4px}h2{margin:0 0 4px}h3{margin:20px 0 8px}h4{margin:16px 0 6px}
.muted{color:var(--muted);font-size:.92em}.note{color:var(--muted);font-size:.9em;margin:8px 0 20px}
.rank{color:var(--accent)}ol.toc{padding-left:22px}
.topic{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:20px 0}
.side{border-left:4px solid var(--accent);padding:2px 0 2px 14px;margin:14px 0}
.side-name{font-weight:600}.side p{margin:4px 0}.src{font-size:.9em}
.diff{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px 12px 10px 30px}
.flag{color:#b45309}
.story{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:2px 14px}
a{color:var(--accent)}details{margin-top:16px}summary{cursor:pointer;font-weight:600}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.92em}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
"""


def _also_html(entry):
    items = []
    for sig in entry.get("signals") or []:
        items.append(f"<li>{_link(sig['name'], sig.get('url'))}</li>")
    return (f"<section class='topic'><h3><span class='rank'>#{_e(entry.get('rank', '?'))}</span> "
            f"{_e(entry['topic'])}</h3><p class='muted'>Trending on {_e(', '.join(entry.get('platforms') or []))} "
            f"({_e(_counts(entry.get('n_signals', 0), entry.get('n_outlets')))})</p>"
            + (f"<p>{_e(entry['summary'])}</p>" if entry.get("summary") else "")
            + (f"<ul>{''.join(items)}</ul>" if items else "") + "</section>")


def _focus_summary_html(info):
    if not info:
        return ""
    langs = ", ".join(f"{k} {v}" for k, v in info["languages"].items())
    return (f"<h2>Focus source: {_e(info['name'])}</h2><p class='muted'>Found via: {_e(info['found_via'])}.</p>"
            f"<p>{_e(info['n_items'])} items fetched ({_e(langs)}); the translation checks flagged "
            f"{_e(info['flagged'])}; it appears in {_e(info['topics_covered'])} of {_e(info['topics_total'])} "
            "analysed topics.</p>")


def render_html(day, results, also=(), focus=None, usage=None, review=None):
    toc = "".join(f"<li value='{_e(rank)}'>{_e(title)}<span class='muted'>{_e(tag)}</span></li>"
                  for rank, title, tag in _ranked_titles(results, also))
    more = ""
    if also:
        more = ("<h2>Also trending (headlines only)</h2><p class='muted'>Not analysed in depth. Raise "
                "<code>discovery.topics_per_day</code> in config.yaml, or set it to 0, to analyse more of them.</p>"
                + "".join(_also_html(a) for a in also))
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>HameTarafNews {_e(day)}</title><style>{CSS}</style></head><body><main>"
            f"<h1>HameTarafNews</h1><p class='muted'>{_e(day)}</p><p class='note'>{_e(NOTE)}</p>"
            f"<h3>Trending now</h3><ol class='toc'>{toc}</ol>"
            + _focus_summary_html(focus) + "".join(_topic_html(r) for r in results) + more
            + _review_html(review) + _usage_html(usage) + "</main></body></html>")


def _review_title(p):
    return f"{p['subject']} {p['predicate']} {p['object']} ({p['status']})"


def _review_intro(review):
    more = review["total"] - len(review["top"])
    return (f"{review['total']} claim(s) proposed by the AI from today's articles, none added yet. "
            "Approve with `python kb.py approve <id>`; the full list is in vault/generated/_proposed-claims.md."
            + (f" Showing {len(review['top'])}; {more} more are waiting." if more > 0 else ""))


def _review_src_md(p):
    return f"[{p['asserted_by']}]({p['source_url']})" if p.get("source_url") else p["asserted_by"]


def _review_html(review):
    if not review:
        return ""
    items = "".join(f"<li><strong>{_e(_review_title(p))}</strong>: &ldquo;{_e(p['quote'])}&rdquo; "
                    f"<span class='muted'>({_a_plain(p)}, id <code>{_e(p['id'])}</code>)</span></li>"
                    for p in review["top"])
    return f"<h2>Claims waiting for your review</h2><p class='muted'>{_e(_review_intro(review))}</p><ul>{items}</ul>"


def _a_plain(p):
    return (f"<a href='{_e(p['source_url'])}'>{_e(p['asserted_by'])}</a>" if p.get("source_url")
            else _e(p["asserted_by"]))


def _usage_html(usage):
    if not usage or not usage.get("models"):
        return ""
    return ("<h2>AI usage of this run</h2><ul class='muted'>"
            + "".join(f"<li>{_e(x)}</li>" for x in usage_lines(usage)) + "</ul>")


# --------------------------------------------------------------------- email body
# Email clients drop <style> blocks, CSS variables and <details>, so this version uses inline styles only and
# shows everything expanded. The full report is attached to the email. Black background, red accents, white text.
# Gmail cuts a message off at about 102 KB. The limit counts the encoded message, which is bigger than the HTML, so
# the email is kept a little under it.
EMAIL_CLIP_BYTES = 90_000
_FONT = "font-family:-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
_BG = "#0a0a0a"
_CARD = "#151515"
_LINE = "#2c2c2c"
_TEXT = "#f2f2f2"
_RED = "#e11d2e"
_RED_LIGHT = "#ff5560"            # red links and highlights that stay readable on black
_MUTED = "color:#9a9a9a"
_H3 = f"font-size:12px;letter-spacing:1.5px;text-transform:uppercase;color:{_RED_LIGHT};margin:14px 0 6px"


def _a(label, url):
    u = _safe_url(url)
    return (f'<a href="{_e(u)}" style="color:{_RED_LIGHT};text-decoration:underline">{_e(label)}</a>'
            if u else _e(label))


def _links_email(links):
    return f' <span style="color:{_RED}">&middot;</span> '.join(_a(l["outlet"], l["url"]) for l in links)


def _topic_email(res):
    out = [f'<div style="background:{_CARD};border:1px solid {_LINE};border-top:3px solid {_RED};border-radius:8px;'
           'padding:16px 18px;margin:0 0 18px">',
           f'<h2 style="font-size:19px;line-height:1.3;margin:0 0 4px;color:#ffffff"><span style="color:{_RED}">'
           f'#{_e(res.get("rank", "?"))}</span> {_e(res["topic"])}</h2>',
           f'<p style="{_MUTED};font-size:13px;margin:0 0 10px">{_e(_trend_line(res))}</p>']
    focus = res.get("focus")
    if focus:
        if focus["items"]:
            lines = "".join(
                f'<li style="margin:0 0 4px">{_a(r["english"] or r["original"], r.get("url"))}'
                + (f' <span style="{_MUTED}">({_e(r["lang_name"])}; original: {_e(r["original"])})</span>'
                   if r["lang"] != "en" else "") + "</li>" for r in focus["items"])
            out.append(f'<h3 style="{_H3}">What {_e(focus["source"])} reported</h3>'
                       f'<ul style="margin:0 0 8px;padding-left:20px">{lines}</ul>')
        else:
            out.append(f'<p style="{_MUTED}">Nothing from {_e(focus["source"])} on this topic.</p>')

    nar = res.get("narratives")
    if nar and (nar["groups"] or nar.get("common")):
        if nar.get("common"):
            cited = _cited_html(nar.get("common_sentences"), _a, "color:#ff8a8a")
            out.append(f'<h3 style="{_H3}">The main story</h3>'
                       f'<p style="margin:0 0 6px;line-height:1.55">{cited or _e(nar["common"])}</p>')
            if nar.get("common_links") and not cited:
                out.append(f'<p style="font-size:13px;margin:0 0 8px">Sources: {_links_email(nar["common_links"])}</p>')
        distinct = [g for g in nar["groups"] if g.get("distinct")]
        similar = [g for g in nar["groups"] if not g.get("distinct")]
        if distinct:
            out.append(f'<h3 style="{_H3}">How each side differs</h3>')
        for g in distinct:
            extra = []
            if g.get("languages"):
                extra.append("Translated from: " + ", ".join(g["languages"]))
            if g.get("outlet_notes"):
                extra.append("Outlet leanings: " + "; ".join(g["outlet_notes"]))
            cited = _cited_html(g.get("sentences"), _a, "color:#ff8a8a")
            if g["links"] and not cited:
                extra.append("Sources: " + _links_email(g["links"]))
            out.append(f'<div style="border-left:4px solid {_RED};background:#101010;padding:8px 0 8px 12px;'
                       'margin:0 0 10px">'
                       f'<div style="font-weight:600;color:#ffffff">{_e(g["group"])} <span style="{_MUTED};'
                       f'font-weight:400">({_e(g["n_items"])} items)</span></div>'
                       f'<p style="margin:3px 0;line-height:1.55">{cited or _e(g["distinct"])}</p>'
                       + "".join(f'<p style="{_MUTED};font-size:12px;margin:2px 0">{x}</p>'
                                 for x in ([_e(e) for e in extra if not e.startswith("Sources")]
                                           + [e for e in extra if e.startswith("Sources")])) + "</div>")
        if similar:
            out.append(f'<p style="{_MUTED};font-size:13px">Reported much the same as the main story: '
                       f'{_e(", ".join(g["group"] for g in similar))}</p>')
        if nar.get("conflicts"):
            out.append(f'<h3 style="{_H3}">Points of disagreement</h3>'
                       '<ul style="margin:0 0 8px;padding-left:20px">'
                       + "".join(f'<li style="margin:0 0 4px">{_e(c)}{_flag_html(_conflict_note(nar, i), "not supported by the articles")}</li>'
                                 for i, c in enumerate(nar["conflicts"])) + "</ul>")
        if _citation_note(nar):
            out.append(f'<p style="{_MUTED};font-size:12px;margin:0 0 8px">{_e(_citation_note(nar))}</p>')
    else:
        out.append(f'<p style="{_MUTED}">Not enough attributable coverage to summarise by source group '
                   f'({_e(res["n_items"])} items collected).</p>')
    d = res.get("divide")
    if d:
        out.append(f'<p style="{_MUTED};font-size:12px;margin:8px 0 0;border-top:1px solid {_LINE};'
                   f'padding-top:8px">Divide verdict: {_e(d["verdict"])}. Full tables are in the attached report.</p>')
    out.append("</div>")
    return "".join(out)


LOGO_CID = "hametaraf-logo"
LOGO_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "logo", "logo-email.png")


def _masthead(day, logo):
    """The header: the logo (it already contains the name) when there is one, else the name as text."""
    title = (f'<img src="{_e(logo)}" alt="HameTarafNews" width="240" style="display:block;border:0;width:240px;'
             'max-width:100%;height:auto;margin:0 0 10px">' if logo else
             '<h1 style="font-size:26px;letter-spacing:.5px;margin:0 0 2px;color:#ffffff">HameTarafNews</h1>')
    return (f'<div style="border-top:6px solid {_RED};padding:22px 0 14px;border-bottom:1px solid {_LINE};'
            f'margin:0 0 18px">{title}'
            f'<p style="margin:0;color:{_RED_LIGHT};font-size:13px;letter-spacing:1.5px;text-transform:uppercase">'
            f'News from each side &middot; {_e(day)}</p></div>')


def render_email_html(day, results, also=(), focus=None, logo=None, usage=None, review=None):
    toc = "".join(f'<li value="{_e(rank)}" style="margin:0 0 4px">{_e(title)}'
                  f'<span style="{_MUTED}">{_e(tag)}</span></li>' for rank, title, tag in _ranked_titles(results, also))
    parts = [f'<div style="{_FONT};max-width:680px;margin:0 auto;padding:0 16px 24px;color:{_TEXT};font-size:15px;'
             f'background:{_BG}">',
             _masthead(day, logo),
             f'<p style="{_MUTED};font-size:12px;margin:0 0 16px">{_e(NOTE)}</p>',
             f'<h2 style="{_H3};margin-top:0">Trending now</h2>'
             f'<ol style="margin:0 0 20px;padding-left:26px;color:{_RED_LIGHT}">'
             + toc.replace('style="margin:0 0 4px">', f'style="margin:0 0 4px;color:{_TEXT}">') + "</ol>"]
    if focus:
        langs = ", ".join(f"{k} {v}" for k, v in focus["languages"].items())
        parts.append(f'<p style="margin:0 0 16px"><strong style="color:#ffffff">Focus source: {_e(focus["name"])}.'
                     f'</strong> {_e(focus["n_items"])} items fetched ({_e(langs)}); it appears in '
                     f'{_e(focus["topics_covered"])} of {_e(focus["topics_total"])} analysed topics.</p>')
    topics = [_topic_email(r) for r in results]
    tail = []
    if also:
        tail.append(f'<h2 style="{_H3};margin-top:22px">Also trending (headlines only)</h2>')
        for a in also:
            heads = "".join(f'<li style="margin:0 0 2px">{_a(s["name"], s.get("url"))}</li>'
                            for s in (a.get("signals") or [])[:3])
            tail.append(f'<div style="margin:0 0 14px;padding:0 0 10px;border-bottom:1px solid {_LINE}">'
                        f'<div style="font-weight:600;color:#ffffff"><span style="color:{_RED}">'
                        f'#{_e(a.get("rank", "?"))}</span> {_e(a["topic"])} <span style="{_MUTED};font-weight:400;'
                        f'font-size:13px">({_e(_counts(a.get("n_signals", 0), a.get("n_outlets")))})</span></div>'
                        + (f'<ul style="margin:3px 0 0;padding-left:20px">{heads}</ul>' if heads else "") + "</div>")
    if review:
        tail.append(f'<h2 style="{_H3};margin-top:22px">Claims waiting for your review: {_e(review["total"])}</h2>'
                    f'<p style="{_MUTED};font-size:13px;margin:0 0 8px">{_e(_review_intro(review))}</p>')
        for p in review["top"]:
            tail.append(f'<div style="background:{_CARD};border:1px solid {_LINE};border-left:3px solid {_RED};'
                        f'border-radius:8px;padding:10px 14px;margin:0 0 8px;font-size:14px">'
                        f'<div style="font-weight:600;color:#ffffff">{_e(_review_title(p))}</div>'
                        f'<div style="margin:4px 0;color:{_TEXT}">&ldquo;{_e(p["quote"])}&rdquo;</div>'
                        f'<div style="{_MUTED};font-size:12px">{_a(p["asserted_by"], p.get("source_url"))} '
                        f'&middot; id {_e(p["id"])}</div></div>')
    if usage and usage.get("models"):
        tail.append(f'<h2 style="{_H3};margin-top:22px">AI usage of this run</h2>'
                    f'<div style="background:{_CARD};border:1px solid {_LINE};border-radius:8px;padding:10px 14px;'
                    f'font-size:13px;line-height:1.6;{_MUTED}">'
                    + "<br>".join(_e(x) for x in usage_lines(usage)) + "</div>")

    def page(items):
        return ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, '
                f'initial-scale=1"><meta name="color-scheme" content="dark"><title>HameTarafNews {_e(day)}</title></head>'
                f'<body bgcolor="{_BG}" style="margin:0;background:{_BG}">' + "".join(items) + "</body></html>")

    marked = [f"<!--topic-->{t}<!--/topic-->" for t in topics]
    return fit_email_html(page(parts + marked + tail + [f"<!--closing-->{_closing(0)}<!--/closing-->"]))


def _closing(hidden):
    """The last section of the email: a plain line, or, when topics were left out, the pointer to the attachment."""
    if not hidden:
        return (f'<p style="{_MUTED};font-size:12px;margin-top:20px;border-top:3px solid {_RED};padding-top:10px">'
                'The full report with tables is attached.</p></div>')
    more = f"{hidden} more analysed topic{'s' if hidden != 1 else ''}, plus the full tables and sources"
    return (f'<div style="margin-top:22px;border-top:3px solid {_RED};padding:14px 16px;background:{_CARD};'
            f'border-radius:0 0 8px 8px"><div style="font-size:17px;font-weight:700;color:#ffffff">For full news, '
            f'click on the PDF attached</div><div style="{_MUTED};font-size:13px;margin-top:4px">'
            f'{more}, are in the attached report. They are left out here so this email is not cut off.</div></div></div>')


_TOPIC = re.compile(r"<!--topic-->.*?<!--/topic-->", re.S)
_CLOSING = re.compile(r"<!--closing-->.*?<!--/closing-->", re.S)


def fit_email_html(html, limit=None):
    """Keep an email body under Gmail's cut-off. Topics (marked in the HTML) are dropped from the end, never the first,
    until it fits, and the closing section then points to the attached report. Safe to run again on a saved body, so a
    resend picks up the current limit; a body that already fits, or has no markers, is returned unchanged."""
    limit = EMAIL_CLIP_BYTES if limit is None else limit
    size = lambda h: len(h.encode("utf-8"))
    blocks = list(_TOPIC.finditer(html))
    if size(html) <= limit or len(blocks) < 2 or not _CLOSING.search(html):
        return html
    for hidden in range(1, len(blocks)):
        keep = blocks[:len(blocks) - hidden]
        cut = html[:blocks[len(keep)].start()] + html[blocks[-1].end():]       # the dropped topics sit side by side
        cut = _CLOSING.sub(lambda m: f"<!--closing-->{_closing(hidden)}<!--/closing-->", cut, count=1)
        if size(cut) <= limit or hidden == len(blocks) - 1:
            return cut
    return html
