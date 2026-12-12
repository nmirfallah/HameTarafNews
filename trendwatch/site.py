"""The public website: the latest report, an archive of past ones, an About page, an RSS feed and a sign-up box.

It is plain static files built from data/reports/ (no server, no JavaScript needed), so GitHub Pages can host it for
free. The daily workflow rebuilds it after each report. The sign-up form posts to `site.subscribe_url` (the small
sign-up service in signup/); until that is set the page says sign-up is not open yet.
"""
import html
import json
import os
import re
import shutil
from datetime import datetime, timezone
from email.utils import format_datetime

REPORT_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-([a-z0-9-]+))?\.html$")
LOGO_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "logo", "logo-site.png")
DEFAULTS = {
    "title": "HameTarafNews",
    "tagline": "Every news, from every side",
    "url": "https://nmirfallah.github.io/HameTarafNews/",
    "subscribe_url": "",       # where the sign-up form posts to; empty = sign-up not open yet
    "since": "",               # publish only reports from this date (YYYY-MM-DD) on; empty = all
    "latest_topics": 6,        # topics shown on the home page
    "archive_on_home": 7,      # past reports listed on the home page
}

CSS = """
:root{--bg:#0a0a0a;--fg:#f2f2f2;--muted:#a8a8a8;--card:#1a1a1a;--line:#2e2e2e;--red:#ff5468;--redbg:#c8102e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--red)}a:hover{color:#fff}
.wrap{max-width:820px;margin:0 auto;padding:0 18px}
header.top{display:flex;align-items:center;gap:14px;padding:18px 0;border-bottom:1px solid var(--line)}
header.top img{width:44px;height:44px}header.top .brand{font:700 20px Georgia,Cambria,serif;color:#fff;text-decoration:none}
header.top nav{margin-left:auto;display:flex;gap:18px;font-size:.95em}header.top nav a{color:var(--muted);text-decoration:none}
header.top nav a:hover{color:#fff}
h1{font:700 38px/1.15 Georgia,Cambria,serif;margin:34px 0 8px}h2{font:700 24px Georgia,Cambria,serif;margin:38px 0 12px}
.lead{color:var(--muted);font-size:1.12em;margin:0 0 22px}.muted{color:var(--muted)}.fine{color:var(--muted);font-size:.85em;margin:8px 0 0}
.hero{display:flex;gap:28px;align-items:center;padding:26px 0 8px}.hero img{width:170px;height:170px;flex:none}
.sub{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:22px 0}
.sub .row{display:flex;gap:10px;flex-wrap:wrap}
.sub input[type=email]{flex:1 1 240px;padding:11px 12px;border-radius:8px;border:1px solid #444;background:#0a0a0a;color:#fff;font:inherit}
.sub button,.btn{padding:11px 18px;border-radius:8px;border:0;background:var(--redbg);color:#fff;font:600 1em system-ui;cursor:pointer;text-decoration:none;display:inline-block}
.sub button:hover,.btn:hover{background:#e0213f;color:#fff}.hp{position:absolute;left:-5000px;height:0;overflow:hidden}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:12px 0}
.card h3{margin:0 0 4px;font:700 19px Georgia,Cambria,serif}.card p{margin:4px 0}
.chip{display:inline-block;font-size:.78em;padding:2px 9px;border-radius:99px;border:1px solid #555;color:var(--muted);margin-top:4px}
ul.list{list-style:none;padding:0;margin:0}ul.list li{padding:10px 0;border-bottom:1px solid var(--line)}
ul.list .d{font-weight:600}ul.list .t{color:var(--muted);font-size:.92em;display:block}
footer{margin:56px 0 40px;padding-top:18px;border-top:1px solid var(--line);color:var(--muted);font-size:.88em}
.bar{background:#000;border-bottom:1px solid #2e2e2e;padding:10px 16px;font:14px system-ui,sans-serif;display:flex;gap:16px;flex-wrap:wrap}
.bar a{color:#ff5468;text-decoration:none}.bar a:hover{color:#fff}
@media(max-width:560px){.hero{flex-direction:column;align-items:flex-start}h1{font-size:30px}}
"""


def _e(x):
    return html.escape(str(x if x is not None else ""), quote=True)


def settings(cfg):
    out = dict(DEFAULTS)
    out.update({k: v for k, v in ((cfg or {}).get("site") or {}).items() if v is not None})
    out["url"] = str(out["url"]).rstrip("/") + "/"
    if not out.get("unsubscribe_url") and out["subscribe_url"]:         # the same Worker, another address
        out["unsubscribe_url"] = re.sub(r"/subscribe/?$", "", out["subscribe_url"]) + "/unsubscribe-request"
    out.setdefault("unsubscribe_url", "")
    return out


def list_reports(data_dir, since=""):
    """Every saved HTML report, newest first. Subject reports (2026-11-06-iran) are listed after the daily one."""
    folder = os.path.join(data_dir, "reports")
    found = []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        m = REPORT_FILE.match(name)
        if not m or name.endswith(".email.html") or (since and m.group(1) < since):
            continue
        stem = name[:-5]
        found.append({"stem": stem, "day": m.group(1), "subject": (m.group(2) or "").replace("-", " "),
                      "path": os.path.join(folder, name), **_summary(os.path.join(folder, stem + ".json"))})
    found.sort(key=lambda r: (r["day"], not r["subject"], r["subject"]), reverse=True)   # a day's full report first
    return found


def _summary(json_path):
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
        topics = []
        for t in sorted((x for x in data if isinstance(x, dict) and x.get("topic")), key=lambda x: x.get("rank") or 999):
            topics.append({"title": str(t["topic"]), "summary": str(t.get("summary") or ""),
                           "verdict": str((t.get("divide") or {}).get("verdict") or "")})
        return {"topics": topics}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"topics": []}


def _label(report):
    return f"{report['day']} · {report['subject']}" if report["subject"] else report["day"]


def _page(cfg, title, body, root=""):
    site = settings(cfg)
    logo = f"<img src='{root}assets/logo.png' alt='' width='44' height='44'>"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{_e(title)}</title><meta name='description' content='{_e(site['tagline'])}'>"
        f"<link rel='alternate' type='application/rss+xml' title='{_e(site['title'])}' href='{root}feed.xml'>"
        f"<style>{CSS}</style></head><body><div class='wrap'>"
        f"<header class='top'>{logo}<a class='brand' href='{root}index.html'>{_e(site['title'])}</a>"
        f"<nav><a href='{root}archive.html'>Archive</a><a href='{root}about.html'>About</a>"
        f"<a href='{root}index.html#subscribe'>Subscribe</a></nav></header>{body}"
        f"<footer>Summaries are written by an AI from headlines and short snippets and can be wrong. They describe what "
        f"each group of sources says, not what is true. <a href='{root}about.html'>About this project</a> · "
        f"<a href='{root}unsubscribe.html'>Unsubscribe</a></footer>"
        "</div></body></html>")


def subscribe_box(cfg):
    site = settings(cfg)
    if not site["subscribe_url"]:
        return ("<div class='sub' id='subscribe'><strong>Get the report by email</strong>"
                "<p class='fine'>E-mail sign-up is not open yet. Subscribe to the "
                "<a href='feed.xml'>RSS feed</a> meanwhile.</p></div>")
    return (
        "<form class='sub' id='subscribe' method='post' action='" + _e(site["subscribe_url"]) + "'>"
        "<strong>Get the report by email</strong>"
        "<p class='fine' style='margin:2px 0 12px'>One email each weekday. Confirm your address once, unsubscribe any time.</p>"
        "<div class='row'><input type='email' name='email' required autocomplete='email' "
        "placeholder='you@example.com' aria-label='Your email address'>"
        "<input class='hp' type='text' name='website' tabindex='-1' autocomplete='off' aria-hidden='true'>"
        "<button type='submit'>Subscribe</button></div>"
        "<p class='fine'>We store only your address, to send this report. See <a href='about.html#privacy'>privacy</a>.</p>"
        "</form>")


def _topic_cards(topics, limit):
    cards = []
    for t in topics[:limit]:
        chip = f"<span class='chip'>divide: {_e(t['verdict'])}</span>" if t["verdict"] else ""
        cards.append(f"<div class='card'><h3>{_e(t['title'])}</h3><p class='muted'>{_e(t['summary'])}</p>{chip}</div>")
    return "".join(cards)


def _archive_list(reports, root=""):
    if not reports:
        return "<p class='muted'>No reports yet.</p>"
    rows = []
    for r in reports:
        titles = "; ".join(t["title"] for t in r["topics"][:4])
        rows.append(f"<li><a class='d' href='{root}reports/{_e(r['stem'])}.html'>{_e(_label(r))}</a>"
                    f"<span class='t'>{_e(titles)}</span></li>")
    return "<ul class='list'>" + "".join(rows) + "</ul>"


def home(cfg, reports):
    site = settings(cfg)
    body = (f"<div class='hero'><img src='assets/logo.png' alt='HameTarafNews logo'><div>"
            f"<h1>{_e(site['tagline'])}</h1>"
            "<p class='lead'>Every weekday: what the news says about the day's biggest stories in different countries "
            "and political camps, how their framing differs, and who is behind each outlet. With links to every source.</p>"
            "</div></div>" + subscribe_box(cfg))
    if reports:
        latest = reports[0]
        body += (f"<h2>Latest report: {_e(_label(latest))}</h2>" + _topic_cards(latest["topics"], site["latest_topics"])
                 + f"<p><a class='btn' href='reports/{_e(latest['stem'])}.html'>Read the full report</a></p>")
        older = reports[1:1 + site["archive_on_home"]]
        if older:
            body += "<h2>Earlier reports</h2>" + _archive_list(older) + "<p><a href='archive.html'>All reports</a></p>"
    else:
        body += "<p class='muted'>The first report will appear here.</p>"
    return _page(cfg, f"{site['title']}: {site['tagline']}", body)


def archive(cfg, reports):
    return _page(cfg, f"Archive | {settings(cfg)['title']}", "<h1>Archive</h1>" + _archive_list(reports))


def about(cfg):
    site = settings(cfg)
    body = f"""<h1>About</h1>
<p class='lead'>{_e(site['title'])} shows how the same story is told by different countries and political camps.</p>
<h2>What it does</h2>
<p>Each weekday it finds the day's trending stories, gathers headlines from outlets in different countries and
languages, translates them to English, and compares how each group frames the story. It also tracks who owns,
funds or answers to whom, with the source for every tie.</p>
<h2>What it does not do</h2>
<ul><li>It describes framing. It never says which side is right.</li>
<li>It reads headlines and short snippets, not full articles.</li>
<li>Summaries and labels are written by an AI and can be wrong. Outlet left/right leanings are estimates unless marked.</li>
<li>Every claim links to the sources, and the citation check marks sentences it could not match to an article.</li></ul>
<h2>How the AI is kept honest</h2>
<p>A second model checks each sentence of a summary against the articles and must quote them. Code verifies the quote
is really there. Ties between outlets and owners are proposed with an exact quote and approved by a person.</p>
<h2 id='privacy'>Privacy</h2>
<p>If you subscribe, only your email address is stored, to send you the daily report. You confirm it once by email and
every email has an unsubscribe link, which deletes your address. Nothing is sold or shared.</p>
<h2>Sources and attribution</h2>
<p>Headlines and short snippets are quoted with a link to the original publisher. Please read the original before
relying on anything here.</p>
<p>The code and the data are open: <a href='https://github.com/nmirfallah/HameTarafNews'>github.com/nmirfallah/HameTarafNews</a>.</p>"""
    return _page(cfg, f"About | {site['title']}", body)


def unsubscribe_page(cfg):
    site = settings(cfg)
    if site["unsubscribe_url"]:
        form = ("<form class='sub' method='post' action='" + _e(site["unsubscribe_url"]) + "'>"
                "<div class='row'><input type='email' name='email' required autocomplete='email' "
                "placeholder='you@example.com' aria-label='Your email address'>"
                "<input class='hp' type='text' name='website' tabindex='-1' autocomplete='off' aria-hidden='true'>"
                "<button type='submit'>Send me an unsubscribe link</button></div>"
                "<p class='fine'>We email a link to that address. Typing an address here never unsubscribes anyone by itself.</p></form>")
    else:
        form = "<p class='muted'>E-mail sign-up is not open yet, so there is nothing to unsubscribe from.</p>"
    body = ("<h1>Unsubscribe</h1><p class='lead'>Every report email has an unsubscribe link at the bottom, and Gmail and "
            "Apple Mail show an Unsubscribe button next to the sender. Lost the email? Enter your address and we will send "
            "you a new link.</p>" + form)
    return _page(cfg, f"Unsubscribe | {site['title']}", body)


def unsubscribe_sent(cfg):
    body = ("<h1>Check your email</h1><p class='lead'>If that address is subscribed, we have sent it a link to "
            "unsubscribe. It can take a few minutes, and may land in spam.</p>"
            "<p><a class='btn' href='index.html'>Back to the site</a></p>")
    return _page(cfg, f"Check your email | {settings(cfg)['title']}", body)


def check_email(cfg):
    body = ("<h1>Check your email</h1><p class='lead'>If that address can receive the report, we have sent a message to "
            "confirm it. Press the button in it to finish subscribing. It can take a few minutes, and may land in "
            "spam the first time.</p><p><a class='btn' href='index.html'>Back to the site</a></p>")
    return _page(cfg, f"Check your email | {settings(cfg)['title']}", body)


def feed(cfg, reports):
    site = settings(cfg)
    items = []
    for r in reports[:30]:
        when = format_datetime(datetime.strptime(r["day"], "%Y-%m-%d").replace(hour=14, tzinfo=timezone.utc))
        link = f"{site['url']}reports/{r['stem']}.html"
        desc = "; ".join(t["title"] for t in r["topics"][:6]) or "Daily report"
        items.append(f"<item><title>{_e(site['title'])}: {_e(_label(r))}</title><link>{_e(link)}</link>"
                     f"<guid isPermaLink='true'>{_e(link)}</guid><pubDate>{when}</pubDate>"
                     f"<description>{_e(desc)}</description></item>")
    return ("<?xml version='1.0' encoding='utf-8'?><rss version='2.0'><channel>"
            f"<title>{_e(site['title'])}</title><link>{_e(site['url'])}</link>"
            f"<description>{_e(site['tagline'])}</description><language>en</language>" + "".join(items)
            + "</channel></rss>")


def with_bar(report_html):
    """A slim black bar back to the site, inserted at the top of a saved report page."""
    bar = ("<div class='bar'><style>.bar{background:#000;border-bottom:1px solid #2e2e2e;padding:10px 16px;font:14px "
           "system-ui,sans-serif;display:flex;gap:16px;flex-wrap:wrap}.bar a{color:#ff5468;text-decoration:none}</style>"
           "<a href='../index.html'>&larr; HameTarafNews</a><a href='../archive.html'>Archive</a>"
           "<a href='../index.html#subscribe'>Subscribe by email</a><a href='../unsubscribe.html'>Unsubscribe</a></div>")
    return report_html.replace("<body>", "<body>" + bar, 1) if "<body>" in report_html else bar + report_html


def build(data_dir, out_dir, cfg=None):
    """Write the whole site into out_dir (emptied first). Returns what was published."""
    site = settings(cfg)
    reports = list_reports(data_dir, site["since"])
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(os.path.join(out_dir, "reports"))
    os.makedirs(os.path.join(out_dir, "assets"))

    def write(name, text):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    for r in reports:
        with open(r["path"], encoding="utf-8") as f:
            write(f"reports/{r['stem']}.html", with_bar(f.read()))
    write("index.html", home(cfg, reports))
    write("archive.html", archive(cfg, reports))
    write("about.html", about(cfg))
    write("check-email.html", check_email(cfg))
    write("unsubscribe.html", unsubscribe_page(cfg))
    write("unsubscribe-sent.html", unsubscribe_sent(cfg))
    write("feed.xml", feed(cfg, reports))
    write(".nojekyll", "")
    if os.path.exists(LOGO_SOURCE):
        shutil.copyfile(LOGO_SOURCE, os.path.join(out_dir, "assets", "logo.png"))
    return {"reports": len(reports), "latest": reports[0]["stem"] if reports else None, "out_dir": out_dir}
