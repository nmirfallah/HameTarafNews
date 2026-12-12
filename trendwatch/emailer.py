"""Email the daily report.

Standard library only (smtplib), so there is nothing extra to install and no third-party action ever
sees the credentials. Recipients are the website subscribers, the EMAIL_RECIPIENTS secret and an optional emails.yaml; SMTP credentials come from environment variables
(GitHub secrets in the workflow). Each recipient gets their own message, so addresses are never shared.
"""
import glob
import json
import os
import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

import yaml

from . import pdf as pdf_mod
from . import report as report_mod
from . import subscribers
from .util import log

ADDRESS = re.compile(r"^[^@\s,;<>()\[\]\"']+@[^@\s,;<>()\[\]\"']+\.[^@\s,;<>()\[\]\"']{2,}$")
DEFAULTS = {"enabled": True, "subject_prefix": "HameTarafNews", "topics_in_subject": 3, "attach": ["html"]}
ATTACHMENTS = {"html": ("text/html", ".html"), "markdown": ("text/markdown", ".md"),
               "pdf": ("application/pdf", ".pdf")}


class EmailError(Exception):
    """A problem the user can fix; the message says how."""


# ----------------------------------------------------------------------- settings
def load_settings(path):
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except FileNotFoundError:
        raw = {"attach": ["pdf"]}        # no file is normal now: recipients are the website subscribers and the optional secret
    except yaml.YAMLError as e:
        raise EmailError(f"{path} is not valid YAML: {e}")
    settings = {**DEFAULTS, **{k: v for k, v in raw.items() if k != "recipients"}}

    recipients, bad, seen = [], [], set()
    for entry in raw.get("recipients") or []:
        address = str(entry.get("address", "") if isinstance(entry, dict) else entry or "").strip()
        name = str(entry.get("name", "") if isinstance(entry, dict) else "").strip()
        if not address:
            continue
        if not ADDRESS.match(address):
            bad.append(address)
        elif address.lower() not in seen:
            seen.add(address.lower())
            recipients.append({"address": address, "name": re.sub(r"[\r\n]+", " ", name)})
    if bad:
        raise EmailError(f"These recipients in {path} do not look like email addresses: {', '.join(bad)}")

    attach = settings["attach"] or []
    unknown = [a for a in attach if a not in ATTACHMENTS]
    if unknown:
        raise EmailError(f"Unknown attach value(s) in {path}: {', '.join(map(str, unknown))} (use html, markdown and/or pdf)")
    settings["attach"], settings["recipients"] = list(attach), recipients
    return settings


def env_recipients(environ=None):
    """Extra recipients from the EMAIL_RECIPIENTS environment variable (a GitHub secret), separated by commas,
    semicolons or whitespace. They are added to emails.yaml's list, so addresses can stay out of the repository."""
    environ = os.environ if environ is None else environ
    found = [a for a in re.split(r"[,;\s]+", environ.get("EMAIL_RECIPIENTS") or "") if a]
    bad = [a for a in found if not ADDRESS.match(a)]
    if bad:
        raise EmailError("EMAIL_RECIPIENTS has entries that do not look like email addresses (check the secret): "
                         + ", ".join(f"entry {i}" for i, a in enumerate(found, 1) if a in bad))
    return [{"address": a, "name": ""} for a in found]


def smtp_settings(environ=None):
    """SMTP login details from the environment; raises with exact instructions when something is missing."""
    environ = os.environ if environ is None else environ
    user = environ.get("SMTP_USERNAME") or ""
    password = environ.get("SMTP_PASSWORD") or ""
    missing = [n for n, v in (("SMTP_USERNAME", user), ("SMTP_PASSWORD", password)) if not v]
    if missing:
        raise EmailError(
            f"Missing {' and '.join(missing)}. Add them as secrets (GitHub: Settings > Secrets and variables > "
            "Actions) or environment variables. For Gmail: SMTP_USERNAME is your full Gmail address and "
            "SMTP_PASSWORD is a 16-character app password (Google Account > Security > 2-Step Verification > App passwords).")
    port_text = environ.get("SMTP_PORT") or "587"
    if not port_text.isdigit():
        raise EmailError(f"SMTP_PORT must be a number (587 or 465), not {port_text!r}.")
    return {"host": environ.get("SMTP_HOST") or "smtp.gmail.com", "port": int(port_text), "user": user,
            "password": password, "sender": environ.get("MAIL_FROM") or user,
            "port_explicit": bool(environ.get("SMTP_PORT"))}


# ----------------------------------------------------------------------- the report to send
def find_report(data_dir, day=None):
    """The newest report (or the newest for `day`): its date and the files belonging to it."""
    pattern = os.path.join(data_dir, "reports", (f"{day}*" if day else "*") + ".json")
    files = sorted(glob.glob(pattern), key=os.path.getmtime)
    if not files:
        raise EmailError(f"No report found in {os.path.join(data_dir, 'reports')}"
                         + (f" for {day}" if day else "") + ". Run `python run.py` first.")
    stem = files[-1][:-len(".json")]
    return {"stem": stem, "day": re.match(r"\d{4}-\d{2}-\d{2}", os.path.basename(stem)).group(0)
            if re.match(r"\d{4}-\d{2}-\d{2}", os.path.basename(stem)) else (day or ""),
            "json": files[-1], "html": stem + ".html", "md": stem + ".md", "pdf": stem + ".pdf", "email_html": stem + ".email.html"}


PLAIN_LIMIT = 12000


def plain_summary(markdown, limit=PLAIN_LIMIT):
    """The plain-text part of the email: the start of the Markdown report, cut at a line break, then a pointer to the
    attachment. (The whole report is 150 KB or more, which is too much for the text version of an email.)"""
    if len(markdown) <= limit:
        return markdown
    cut = markdown[:limit]
    cut = cut[:cut.rfind("\n")] if "\n" in cut else cut
    return cut.rstrip() + "\n\n...\nFor full news, open the attached PDF."


def ensure_pdf(report):
    """True when report['pdf'] is a PDF of the current report: it is made, or made again when the HTML page is newer
    (so a PDF left over from an earlier run the same day is never sent). False when it cannot be made."""
    pdf_path, page = report["pdf"], report["html"]
    if not os.path.exists(page):
        return False
    if os.path.exists(pdf_path) and os.path.getmtime(pdf_path) >= os.path.getmtime(page):
        return True
    try:
        pdf_mod.make_pdf(page, pdf_path)
        return True
    except pdf_mod.PdfError as e:
        log.warning("could not make the PDF: %s", e)
        if os.path.exists(pdf_path):
            os.remove(pdf_path)                  # an out-of-date PDF must not be sent
        return False


def make_subject(prefix, day, results, how_many=3):
    titles = [re.sub(r"\s+", " ", str(r.get("topic", ""))).strip()[:60] for r in results][:max(how_many, 0)]
    subject = f"{prefix} {day}".strip() + (": " + ", ".join(t for t in titles if t) if any(titles) else "")
    return subject[:150]


def build_message(sender, recipient, subject, text, html, attachments=(), inline=()):
    """One message for one recipient. A recipient with an "unsubscribe" link (a website subscriber) also gets the link
    in a footer and in the List-Unsubscribe headers, which mail apps show as an Unsubscribe button."""
    unsubscribe = recipient.get("unsubscribe")
    if unsubscribe:
        text, html = subscribers.with_footer(text, html, unsubscribe)
    msg = EmailMessage()
    msg["Subject"] = re.sub(r"[\r\n]+", " ", subject)
    msg["From"] = sender
    msg["To"] = formataddr((recipient.get("name", ""), recipient["address"]))
    msg["Date"] = formatdate()
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
    if unsubscribe:
        msg["List-Unsubscribe"] = f"<{unsubscribe}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for cid, data, mime in inline:          # images the HTML refers to as src="cid:<cid>"
        maintype, subtype = mime.split("/")
        msg.get_payload()[-1].add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>")
    for filename, data, mime in attachments:
        maintype, subtype = mime.split("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def _read(path, binary=False):
    with open(path, "rb" if binary else "r", **({} if binary else {"encoding": "utf-8"})) as f:
        return f.read()


CONNECT_TIMEOUT = 20


def _ipv4_socket(host, port, timeout, source_address):
    address = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    return socket.create_connection((address, port), timeout, source_address)


def _plain_class(family):
    """smtplib.SMTP that connects over IPv4 only when asked, still verifying the certificate by host NAME."""
    class Plain(smtplib.SMTP):
        def _get_socket(self, host, port, timeout):
            if family == socket.AF_INET:
                return _ipv4_socket(host, port, timeout, self.source_address)
            return super()._get_socket(host, port, timeout)
    return Plain


def _ssl_class(family):
    class Secure(smtplib.SMTP_SSL):
        def _get_socket(self, host, port, timeout):
            if family == socket.AF_INET:
                raw = _ipv4_socket(host, port, timeout, self.source_address)
            else:
                raw = socket.create_connection((host, port), timeout, self.source_address)
            return self.context.wrap_socket(raw, server_hostname=self._host)
    return Secure


def default_connect(host, port, use_ssl, family=None):
    """Open the connection. `family=socket.AF_INET` forces IPv4, for networks where the IPv6 route is broken."""
    context = ssl.create_default_context()
    if use_ssl:
        cls = smtplib.SMTP_SSL if family is None else _ssl_class(family)
        return cls(host, port, timeout=CONNECT_TIMEOUT, context=context)
    server = (smtplib.SMTP if family is None else _plain_class(family))(host, port, timeout=CONNECT_TIMEOUT)
    server.ehlo()
    server.starttls(context=context)
    server.ehlo()
    return server


AUTH_HELP = ("The mail server rejected the login. For Gmail use the full address as SMTP_USERNAME and a 16-character "
             "APP PASSWORD (not your normal password) as SMTP_PASSWORD; 2-Step Verification must be on for Google to "
             "offer app passwords.")
DISCONNECT_HELP = ("The connection was opened but the server never answered or closed it before login. That is almost "
                   "always something between this computer and the mail server: antivirus email scanning (Avast, AVG, "
                   "Kaspersky, ESET and similar), a broken IPv6 route, "
                   "a firewall, VPN, proxy, or a network that blocks or intercepts SMTP. Run `python send_report.py "
                   "--diagnose` to see which step fails, try another network (a phone hotspot), or let GitHub Actions "
                   "send the email, since it is not behind your antivirus.")


def deliver(messages, smtp, connect=None):
    """Send every message over one connection. A failure while connecting is retried over IPv4 only (a broken IPv6
    route is a common cause of silent stalls) and then, unless the port was chosen with SMTP_PORT, on the other
    standard port (587, then 465). A failure after the connection is made is never retried, so nobody can receive the
    email twice. Returns the port that worked."""
    connect = connect or default_connect
    ports = [smtp["port"]] if smtp.get("port_explicit") else [587, 465]
    attempts = [(port, family) for port in ports for family in (None, socket.AF_INET)]
    failures = []
    for port, family in attempts:
        stage = "connecting"
        try:
            use_ssl = port == 465
            server = connect(smtp["host"], port, use_ssl) if family is None else connect(smtp["host"], port, use_ssl, family=family)
            stage = "logging in"
            server.login(smtp["user"], smtp["password"])
            stage = "sending"
            for message in messages:
                server.send_message(message)
            server.quit()
            if family is not None:
                log.info("the default connection stalled; sending worked over IPv4 only")
            return port
        except smtplib.SMTPAuthenticationError:
            raise EmailError(AUTH_HELP) from None
        except (smtplib.SMTPException, OSError) as e:
            failures.append((port, family, stage, e))
            if stage == "connecting":
                continue            # another route may work
            break
    where = "; ".join(f"{smtp['host']}:{p}{' (IPv4 only)' if f else ''} failed while {st}: {type(e).__name__}: {e}"
                      for p, f, st, e in failures)
    message = f"Could not send the email. {where}."
    last = failures[-1]
    if last[2] == "connecting" and isinstance(last[3], (smtplib.SMTPServerDisconnected, ConnectionError, TimeoutError)):
        message += "\n" + DISCONNECT_HELP
    raise EmailError(message) from None


# ------------------------------------------------------------- finding out what is blocking
def _make(host, port, use_ssl):
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=10, context=ssl.create_default_context())
    return smtplib.SMTP(host, port, timeout=10)


def probe_port(host, port, make=None):
    """Walk one port through connect, greeting, EHLO and (on 587) STARTTLS, without logging in."""
    use_ssl = port == 465
    steps = []

    def fail(step, e):
        return {"port": port, "ok": False, "failed_at": step, "error": f"{type(e).__name__}: {e}", "steps": steps}

    try:
        server = (make or _make)(host, port, use_ssl)
        steps.append("connected and received the server greeting")
    except (smtplib.SMTPException, OSError) as e:
        return fail("connecting / greeting", e)
    try:
        server.ehlo()
        steps.append("EHLO accepted")
        if use_ssl:
            steps.append("encrypted from the start (SSL)")
        else:
            if not server.has_extn("starttls"):
                return {"port": port, "ok": False, "failed_at": "STARTTLS", "error": "the server does not offer STARTTLS",
                        "steps": steps}
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            steps.append("STARTTLS upgraded the connection to encrypted")
        server.quit()
    except (smtplib.SMTPException, OSError) as e:
        return fail("EHLO" if len(steps) == 1 else "STARTTLS", e)
    return {"port": port, "ok": True, "failed_at": None, "error": "", "steps": steps}


class RealNet:
    """The real network operations used by the address-level check (replaced by a fake in tests)."""

    def addresses(self, host, port):
        seen, out = set(), []
        for family, _, _, _, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            if (family, sockaddr[0]) not in seen:
                seen.add((family, sockaddr[0]))
                out.append((family, sockaddr))
        return out

    def connect(self, family, sockaddr, timeout):
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(sockaddr)
        except OSError:
            sock.close()
            raise
        return sock

    def wrap(self, sock, host):
        return ssl.create_default_context().wrap_socket(sock, server_hostname=host)

    def read_greeting(self, sock, timeout):
        sock.settimeout(timeout)
        data = sock.recv(256)
        if not data:
            raise ConnectionError("the server closed the connection without sending a greeting")
        return data.decode("ascii", "replace").strip()

    def close(self, sock):
        try:
            sock.close()
        except OSError:
            pass


def probe_address(host, port, family, sockaddr, use_ssl, net, timeout=8):
    """One IP address of the server: can a TCP connection be made, and does the greeting arrive?"""
    result = {"family": "IPv6" if family == socket.AF_INET6 else "IPv4", "address": sockaddr[0], "tcp": None,
              "greeting": None, "error": "", "stage": ""}
    start = time.monotonic()
    try:
        sock = net.connect(family, sockaddr, timeout)
    except OSError as e:
        result.update(error=f"{type(e).__name__}: {e}", stage="tcp")
        return result
    result["tcp"] = round(time.monotonic() - start, 2)
    try:
        if use_ssl:
            sock = net.wrap(sock, host)
        result["greeting"] = net.read_greeting(sock, timeout)
    except OSError as e:
        result.update(error=f"{type(e).__name__}: {e}", stage="greeting")
    finally:
        net.close(sock)
    return result


def _address_lines(results):
    lines = []
    for r in results:
        head = f"  {r['family']} {r['address']}: "
        if r["stage"] == "tcp":
            lines.append(head + f"could not connect ({r['error']})")
        elif r["stage"] == "greeting":
            lines.append(head + f"connected in {r['tcp']}s, but then: {r['error']}")
        else:
            lines.append(head + f"connected in {r['tcp']}s and the server answered: {r['greeting'][:60]}")
    return lines


def _verdict(addr_by_port, probes):
    """The conclusion, from the strongest evidence available."""
    flat = [r for rs in addr_by_port.values() for r in rs]
    if flat:
        if all(r["stage"] == "tcp" for r in flat):
            return ("No connection can be made at all. A firewall, VPN, ISP or corporate network is blocking outgoing mail "
                    "ports. Try another network, for example a phone hotspot.")
        answered = [r for r in flat if not r["stage"]]
        v4_ok = any(r["family"] == "IPv4" for r in answered)
        v6_bad = any(r["family"] == "IPv6" and r["stage"] for r in flat)
        if answered and v4_ok and v6_bad:
            return ("IPv4 works but IPv6 does not: connections over IPv6 are accepted and then nothing comes back, so a "
                    "normal connection that picks IPv6 stalls. HameTarafNews now retries over IPv4 only automatically, so "
                    "sending should work. You can also fix it at the source by turning off IPv6 for your network adapter.")
        if not answered:
            errors = " ".join(r["error"].lower() for r in flat if r["stage"] == "greeting")
            if "timed out" in errors:
                return ("Connections are accepted but nothing ever comes back, not even the server's greeting, on every "
                        "address and both ports. Something is silently stalling mail traffic: antivirus email scanning (turn "
                        "off its mail/e-mail shield or add python.exe as an exception), a VPN or proxy, or a network that "
                        "filters SMTP. Try another network, for example a phone hotspot.")
            return ("Connections open and are then closed straight away. That is typical of antivirus email scanning (turn "
                    "off its mail/e-mail shield or add python.exe as an exception), a proxy or VPN, or a network that "
                    "intercepts SMTP. Try another network, for example a phone hotspot.")
    return None


def diagnose(host="smtp.gmail.com", ports=(587, 465), make=None, net=None):
    """A readable report on whether this computer can reach the mail server, port by port, plus advice. With `net`
    it also tests every IP address (IPv4 and IPv6) of the server separately."""
    results = []
    addr_by_port, lines = {}, [f"Checking the connection to {host} (no login is attempted):", ""]
    for p in ports:
        lines.append(f"Port {p} ({'SSL' if p == 465 else 'STARTTLS'}):")
        if net is not None:
            try:
                addresses = net.addresses(host, p)[:4]
                addr_by_port[p] = [probe_address(host, p, f, sa, p == 465, net) for f, sa in addresses]
                lines += _address_lines(addr_by_port[p])
            except OSError as e:
                lines.append(f"  could not look up {host}: {type(e).__name__}: {e}")
                addr_by_port[p] = []
        r = probe_port(host, p, make)
        results.append(r)
        lines += [f"  ok      {step}" for step in r["steps"]]
        if not r["ok"]:
            lines.append(f"  FAILED  at {r['failed_at']}: {r['error']}")
        lines.append("")
    working = [r["port"] for r in results if r["ok"]]
    failed = [r for r in results if not r["ok"]]
    if net is not None and not any(addr_by_port.values()):
        lines.append(f"The name {host} cannot be looked up. Check your internet connection and DNS settings.")
    elif not failed:
        lines.append("Both ports work from here. If sending still fails, the cause is the login: use the full Gmail "
                     "address and a 16-character app password (a login problem gives a login error, not a disconnect).")
    elif not working:
        verdict = _verdict(addr_by_port, results) if net is not None else None
        if verdict:
            lines.append(verdict)
        else:
            errors = " ".join(r["error"] for r in failed).lower()
            if "smtpserverdisconnected" in errors and "timed out" in errors:
                lines.append("Connections are made but the server never answers (they time out). Typical causes: antivirus "
                             "email scanning (turn off its mail/e-mail shield or add python.exe as an exception), a "
                             "proxy or VPN, a broken IPv6 route, or a network that filters SMTP. Try another network, for "
                             "example a phone hotspot.")
            elif "disconnected" in errors or "closed" in errors:
                lines.append("The connection opens and is then closed straight away. Typical causes: antivirus email "
                             "scanning (turn off its mail/e-mail shield or add python.exe as an exception), a proxy or VPN, "
                             "or a network that intercepts SMTP. Try another network, for example a phone hotspot.")
            else:
                lines.append("The connections cannot be made at all. A firewall, VPN, ISP or corporate network is blocking "
                             "outgoing mail ports. Try another network, for example a phone hotspot.")
        lines.append("GitHub Actions is not behind your antivirus or network, so the daily workflow can still send the email.")
    else:
        port = working[0]
        lines.append(f"Port {port} works but the other one does not. Use the working port:")
        lines.append(f'  PowerShell:  $env:SMTP_PORT = "{port}"      (GitHub secret: SMTP_PORT = {port})')
    return "\n".join(lines)


def _with_subscribers(recipients, environ, client=None):
    """The people who signed up on the website, added to the fixed list. If the sign-up service cannot be reached the
    report still goes to everyone else: a problem there must not cost the others their email."""
    try:
        client = client or subscribers.Client.from_env(environ)
        known = {r["address"].lower() for r in recipients}
        extra = [r for r in subscribers.recipients(client) if r["address"].lower() not in known]
    except subscribers.SignupError as e:
        log.warning("website subscribers not included: %s", e)
        return recipients
    log.info("%d website subscriber(s) included", len(extra))
    return recipients + extra


def send_report(data_dir, settings_path, environ=None, day=None, to=None, dry_run=False, connect=None):
    """Email the newest report to the website subscribers, the EMAIL_RECIPIENTS secret and emails.yaml, if present (or just `to`). Returns a summary dict."""
    settings = load_settings(settings_path)
    if not settings["enabled"] and not to:
        return {"sent": 0, "skipped": f"emails are switched off in {settings_path} (enabled: false)"}
    if to:
        recipients = [{"address": to, "name": ""}]
    else:
        recipients, seen = [], set()
        for r in settings["recipients"] + env_recipients(environ):
            if r["address"].lower() not in seen:
                seen.add(r["address"].lower())
                recipients.append(r)
    if to and not ADDRESS.match(to):
        raise EmailError(f"{to!r} does not look like an email address.")
    if not to and subscribers.configured(environ):
        recipients = _with_subscribers(recipients, environ)
    if not recipients:
        raise EmailError(f"No recipients: nobody has subscribed on the website, and {settings_path} and the EMAIL_RECIPIENTS secret are empty or missing.")

    report = find_report(data_dir, day)
    results = json.loads(_read(report["json"])) if os.path.exists(report["json"]) else []
    text = plain_summary(_read(report["md"])) if os.path.exists(report["md"]) else "Open the attached report."
    html_path = report["email_html"] if os.path.exists(report["email_html"]) else report["html"]
    if not os.path.exists(html_path):
        raise EmailError(f"The report files for {report['day']} are incomplete (no HTML found next to {report['json']}).")
    html = report_mod.fit_email_html(_read(html_path))      # a saved body is trimmed again with the current limit
    inline = []
    if f"cid:{report_mod.LOGO_CID}" in html and os.path.exists(report_mod.LOGO_FILE):
        inline.append((report_mod.LOGO_CID, _read(report_mod.LOGO_FILE, binary=True), "image/png"))
    subject = make_subject(settings["subject_prefix"], report["day"], results, settings["topics_in_subject"])

    attachments = []
    for kind in settings["attach"]:
        mime, ext = ATTACHMENTS[kind]
        source = {"html": report["html"], "markdown": report["md"], "pdf": report["pdf"]}[kind]
        if kind == "pdf" and not ensure_pdf(report):          # no browser to make it: send the readable page instead
            log.warning("no PDF for %s; attaching the HTML report instead", report["day"])
            kind, source = "html", report["html"]
            mime, ext = ATTACHMENTS[kind]
        if os.path.exists(source):
            attachments.append((f"HameTarafNews-{report['day']}{ext}", _read(source, binary=True), mime))

    if dry_run:     # no credentials needed: build the message and save a preview you can open
        sender = (environ if environ is not None else os.environ).get("MAIL_FROM") or "HameTarafNews@example.invalid"
        message = build_message(sender, recipients[0], subject, text, html, attachments, inline)
        os.makedirs(data_dir, exist_ok=True)
        preview = os.path.join(data_dir, "email-preview.html")
        with open(preview, "w", encoding="utf-8") as f:
            f.write(html)
        with open(os.path.join(data_dir, "email-preview.eml"), "wb") as f:
            f.write(bytes(message))
        return {"sent": 0, "dry_run": True, "subject": subject, "recipients": [r["address"] for r in recipients],
                "attachments": [a[0] for a in attachments], "preview": preview, "report": report["stem"]}

    smtp = smtp_settings(environ)
    messages = [build_message(smtp["sender"], r, subject, text, html, attachments, inline) for r in recipients]
    port = deliver(messages, smtp, connect)
    log.info("emailed %d recipient(s) via port %s: %s", len(messages), port, subject)
    return {"sent": len(messages), "port": port, "subject": subject, "recipients": [r["address"] for r in recipients],
            "attachments": [a[0] for a in attachments], "report": report["stem"]}
