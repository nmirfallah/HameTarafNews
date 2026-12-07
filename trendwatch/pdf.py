"""Turns the readable HTML report into a PDF with a headless browser (Chrome, Chromium or Edge).

A PDF opens everywhere, including the preview in Gmail and on a phone, which an .html attachment does not.
GitHub's Ubuntu runners already have Chrome. The browser is found automatically, or set CHROME_BIN to its path.
"""
import base64
import os
import re
import shutil
import subprocess
import tempfile

from .report import LOGO_FILE
from .util import log

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge")
WINDOWS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
           r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
           r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
# The look of the email: black page, red accents, white text. The report page colours itself from these CSS
# variables, so overriding them is enough; print-color-adjust makes the browser print the black background.
BRAND_CSS = ("<style>@page{size:A4;margin:12mm}*{-webkit-print-color-adjust:exact;print-color-adjust:exact}"
             ":root{--bg:#0a0a0a;--fg:#f2f2f2;--muted:#9a9a9a;--card:#151515;--line:#2c2c2c;--accent:#ff5560}"
             "html,body{background:#0a0a0a!important;color:#f2f2f2!important}main{max-width:none!important}"
             "h1{display:none}h2,h3{color:#fff}.rank{color:#e11d2e!important}a{color:#ff5560}"
             ".brand{text-align:center;border-bottom:3px solid #e11d2e;padding:0 0 12px;margin:0 0 14px}"
             ".brand img{width:170px;height:auto}.brand p{margin:6px 0 0;color:#9a9a9a}"
             "td,th,li,p{overflow-wrap:anywhere}details>summary{list-style:none}</style>")


class PdfError(Exception):
    """The PDF could not be made; the message says why."""


def find_browser(environ=None):
    environ = os.environ if environ is None else environ
    if environ.get("CHROME_BIN"):
        return environ["CHROME_BIN"]
    for name in NAMES:
        found = shutil.which(name)
        if found:
            return found
    for path in WINDOWS:
        if os.path.exists(path):
            return path
    raise PdfError("No Chrome, Chromium or Edge found to make the PDF. Install one, or set CHROME_BIN to its path.")


def logo_data_uri(path=LOGO_FILE):
    """The logo as a data: address, so the page has no file to find. None when there is no logo file."""
    try:
        with open(path, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return None


def printable(html, logo=None):
    """The report page in the brand look: every <details> open, black and red theme, and the logo on top."""
    html = re.sub(r"<details(?![^>]*\bopen)", "<details open", html)
    html = html.replace("</head>", BRAND_CSS + "</head>", 1) if "</head>" in html else BRAND_CSS + html
    if logo:
        mark = f"<div class='brand'><img src='{logo}' alt='HameTarafNews'></div>"
        html = html.replace("<h1>", mark + "<h1>", 1) if "<h1>" in html else html.replace("<main>", "<main>" + mark, 1)
    return html


def make_pdf(html_path, pdf_path, browser=None, run=subprocess.run, environ=None):
    """Write `pdf_path` from the HTML report. Returns the path."""
    browser = browser or find_browser(environ)
    env = os.environ if environ is None else environ
    with open(html_path, encoding="utf-8") as f:
        html = printable(f.read(), logo_data_uri())
    pdf_path = os.path.abspath(pdf_path)
    with tempfile.TemporaryDirectory() as tmp:
        page = os.path.join(tmp, "report.html")
        with open(page, "w", encoding="utf-8", newline="\n") as f:
            f.write(html)
        cmd = [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
               f"--user-data-dir={os.path.join(tmp, 'profile')}", f"--print-to-pdf={pdf_path}",
               "file:///" + page.replace(os.sep, "/").lstrip("/")]
        if env.get("GITHUB_ACTIONS"):
            cmd.insert(1, "--no-sandbox")          # the runner's container does not allow Chrome's sandbox
        try:
            done = run(cmd, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise PdfError(f"The browser could not be run: {e}") from None
    if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) < 1000:
        raise PdfError(f"The browser did not produce a PDF (exit code {getattr(done, 'returncode', '?')}): "
                       f"{(getattr(done, 'stderr', '') or '')[-300:]}")
    log.info("PDF written: %s (%d KB)", pdf_path, os.path.getsize(pdf_path) // 1024)
    return pdf_path
