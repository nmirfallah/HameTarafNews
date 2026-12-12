"""People who signed up on the website.

The sign-up service (signup/worker.js on Cloudflare) stores them. This module is the Python side: it fetches the
confirmed subscribers for the daily email, sends the "please confirm" emails, and adds the unsubscribe link and
headers to every message a subscriber receives.

Addresses must never appear in logs: this repository is public and so are its Actions logs. Use `mask()` for anything
printed.
"""
import html
import os

import requests

from .util import log

TIMEOUT = 20
CONFIRM_SUBJECT = "Confirm your HameTarafNews subscription"
UNSUBSCRIBE_SUBJECT = "Unsubscribe from HameTarafNews"


class SignupError(Exception):
    """The sign-up service could not be reached or refused the request."""


def mask(address):
    """j***@gmail.com: enough to recognise an address, never the whole of it."""
    name, _, domain = str(address).partition("@")
    return f"{name[:1]}***@{domain}" if domain else "***"


def configured(environ=None):
    environ = os.environ if environ is None else environ
    return bool(environ.get("SIGNUP_URL") and environ.get("SIGNUP_ADMIN_TOKEN"))


class Client:
    def __init__(self, base_url, admin_token, session=None):
        self.base = base_url.rstrip("/")
        self.session = session or requests
        self.headers = {"Authorization": f"Bearer {admin_token}"}

    @classmethod
    def from_env(cls, environ=None, session=None):
        environ = os.environ if environ is None else environ
        if not configured(environ):
            raise SignupError("SIGNUP_URL and SIGNUP_ADMIN_TOKEN are not set.")
        return cls(environ["SIGNUP_URL"], environ["SIGNUP_ADMIN_TOKEN"], session)

    def _call(self, method, path, **kwargs):
        try:
            resp = getattr(self.session, method)(self.base + path, headers=self.headers, timeout=TIMEOUT, **kwargs)
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            raise SignupError(f"the sign-up service did not answer {path}: {type(e).__name__}") from None   # no URL, no body

    def pending(self):
        """Sign-ups waiting for a confirmation email: [{"email", "token"}]."""
        return self._call("get", "/admin/pending").get("pending", [])

    def mark_sent(self, emails):
        self._call("post", "/admin/sent", json={"emails": list(emails)})

    def subscribers(self):
        """Confirmed subscribers: [{"email", "token"}]."""
        return self._call("get", "/admin/subscribers").get("subscribers", [])

    def link(self, kind, token):
        return f"{self.base}/{kind}?t={token}"


def recipients(client):
    """Confirmed subscribers as emailer recipients, each with their own unsubscribe link."""
    return [{"address": s["email"], "name": "", "unsubscribe": client.link("unsubscribe", s["token"])}
            for s in client.subscribers() if s.get("email") and s.get("token")]


# ---------------------------------------------------------------------- the emails
def confirmation_texts(confirm_url):
    text = ("Someone (hopefully you) asked to get the HameTarafNews daily report by email.\n\n"
            f"Confirm your address here:\n{confirm_url}\n\n"
            "If this was not you, ignore this email and nothing will be sent to you.")
    page = ("<div style='background:#0a0a0a;padding:28px 12px;font-family:system-ui,Segoe UI,sans-serif'>"
            "<div style='max-width:520px;margin:0 auto;background:#1a1a1a;border-radius:12px;padding:26px;color:#f2f2f2'>"
            "<h2 style='margin:0 0 12px;font-family:Georgia,serif'>Confirm your subscription</h2>"
            "<p style='line-height:1.5'>Someone (hopefully you) asked to get the HameTarafNews daily report by email.</p>"
            f"<p><a href='{html.escape(confirm_url, quote=True)}' style='display:inline-block;background:#c8102e;color:#fff;"
            "padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600'>Confirm my address</a></p>"
            "<p style='color:#a8a8a8;font-size:14px'>If this was not you, ignore this email and nothing will be sent to you.</p>"
            "</div></div>")
    return text, page


def unsubscribe_texts(unsubscribe_url):
    """The reply to "send me a link to unsubscribe" typed on the website."""
    text = ("Someone (hopefully you) asked to stop the HameTarafNews daily report.\n\n"
            f"Unsubscribe here:\n{unsubscribe_url}\n\n"
            "If this was not you, ignore this email and nothing changes.")
    page = ("<div style='background:#0a0a0a;padding:28px 12px;font-family:system-ui,Segoe UI,sans-serif'>"
            "<div style='max-width:520px;margin:0 auto;background:#1a1a1a;border-radius:12px;padding:26px;color:#f2f2f2'>"
            "<h2 style='margin:0 0 12px;font-family:Georgia,serif'>Unsubscribe</h2>"
            "<p style='line-height:1.5'>Someone (hopefully you) asked to stop the HameTarafNews daily report.</p>"
            f"<p><a href='{html.escape(unsubscribe_url, quote=True)}' style='display:inline-block;background:#c8102e;color:#fff;"
            "padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600'>Unsubscribe me</a></p>"
            "<p style='color:#a8a8a8;font-size:14px'>If this was not you, ignore this email and nothing changes.</p>"
            "</div></div>")
    return text, page


def footer(unsubscribe_url):
    """(text, html) appended to the newsletter a subscriber receives."""
    text = f"\n\n--\nYou get this because you subscribed on the HameTarafNews website.\nUnsubscribe: {unsubscribe_url}\n"
    page = ("<div style='max-width:720px;margin:18px auto;padding:12px;color:#777;font:13px system-ui,sans-serif;"
            "text-align:center'>You get this because you subscribed on the HameTarafNews website. "
            f"<a href='{html.escape(unsubscribe_url, quote=True)}' style='color:#777'>Unsubscribe</a></div>")
    return text, page


def with_footer(text, page, unsubscribe_url):
    t, h = footer(unsubscribe_url)
    body_end = page.rfind("</body>")
    page = page[:body_end] + h + page[body_end:] if body_end != -1 else page + h
    return text + t, page


def send_confirmations(environ=None, client=None, connect=None):
    """Send the emails people are waiting for: a confirmation to each pending sign-up, and an unsubscribe link to each
    subscriber who asked for one on the website. Returns how many were sent (addresses are not logged)."""
    from . import emailer
    environ = os.environ if environ is None else environ
    client = client or Client.from_env(environ)
    waiting = client.pending()
    if not waiting:
        return 0
    smtp = emailer.smtp_settings(environ)
    messages, emails = [], []
    for entry in waiting:
        if not emailer.ADDRESS.match(entry.get("email", "")):
            continue
        if entry.get("status") == "confirmed":          # a subscriber who asked for a link to leave
            subject, (text, page) = UNSUBSCRIBE_SUBJECT, unsubscribe_texts(client.link("unsubscribe", entry["token"]))
        else:
            subject, (text, page) = CONFIRM_SUBJECT, confirmation_texts(client.link("confirm", entry["token"]))
        messages.append(emailer.build_message(smtp["sender"], {"address": entry["email"], "name": ""}, subject, text, page))
        emails.append(entry["email"])
    if messages:
        emailer.deliver(messages, smtp, connect)
        client.mark_sent(emails)                 # only after the mail server accepted them: a failure is retried
    log.info("sent %d sign-up email(s)", len(messages))
    return len(messages)
