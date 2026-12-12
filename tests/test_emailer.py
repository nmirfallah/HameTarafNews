import email
import json
import os
import smtplib
import socket
import tempfile
import unittest
import unittest.mock
from email import policy

import helpers
from trendwatch import emailer
from trendwatch.emailer import EmailError

ENV = {"SMTP_USERNAME": "sender@gmail.com", "SMTP_PASSWORD": "abcd efgh ijkl mnop"}


def write(path, text="", binary=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
        f.write(text)


class FakeServer:
    def __init__(self, log, fail_login=None, fail_send=None):
        self.log, self.fail_login, self.fail_send = log, fail_login, fail_send

    def login(self, user, password):
        self.log.append(("login", user, password))
        if self.fail_login:
            raise self.fail_login

    def send_message(self, message):
        if self.fail_send:
            raise self.fail_send
        self.log.append(("send", message))

    def quit(self):
        self.log.append(("quit",))


def fake_connect(log, **kw):
    def connect(host, port, use_ssl, family=None):
        log.append(("connect", host, port, use_ssl) if family is None else ("connect", host, port, use_ssl, "ipv4"))
        if kw.get("fail_connect"):
            raise kw["fail_connect"]
        return FakeServer(log, kw.get("fail_login"), kw.get("fail_send"))
    return connect


class FilesCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.data = os.path.join(self.dir, "data")
        self.yaml = os.path.join(self.dir, "emails.yaml")

    def settings(self, text):
        write(self.yaml, text)
        return self.yaml

    def report(self, day="2026-11-10", topics=("Midterms", "Krakow shooting"), email_html=True, md=True, html=True):
        base = os.path.join(self.data, "reports", day)
        write(base + ".json", json.dumps([{"topic": t, "rank": i} for i, t in enumerate(topics, 1)]))
        if md:
            write(base + ".md", "# HameTarafNews\n\nplain text body é")
        if html:
            write(base + ".html", "<html>full report é</html>")
        if email_html:
            write(base + ".email.html", "<html>email body é</html>")
        return base


class LoadSettingsTests(FilesCase):
    def test_the_repository_has_no_recipients_file_because_it_is_public_and_the_defaults_attach_the_pdf(self):
        self.assertFalse(os.path.exists(os.path.join(helpers.ROOT, "emails.yaml")))
        s = emailer.load_settings(os.path.join(helpers.ROOT, "emails.yaml"))       # a missing file means the defaults
        self.assertEqual(s["recipients"], [])          # subscribers come from the sign-up service
        self.assertTrue(s["enabled"])
        self.assertEqual(s["attach"], ["pdf"])

    def test_defaults_apply_to_a_minimal_file(self):
        s = emailer.load_settings(self.settings("recipients: [a@example.com]"))
        self.assertEqual((s["enabled"], s["subject_prefix"], s["topics_in_subject"], s["attach"]),
                         (True, "HameTarafNews", 3, ["html"]))

    def test_strings_and_name_address_entries_are_both_accepted(self):
        s = emailer.load_settings(self.settings(
            "recipients:\n  - a@example.com\n  - address: b@example.com\n    name: Bea Smith\n  - ''\n  -\n"))
        self.assertEqual(s["recipients"], [{"address": "a@example.com", "name": ""},
                                           {"address": "b@example.com", "name": "Bea Smith"}])

    def test_duplicates_are_removed_ignoring_case(self):
        s = emailer.load_settings(self.settings("recipients: [A@Example.com, a@example.com, b@example.com]"))
        self.assertEqual([r["address"] for r in s["recipients"]], ["A@Example.com", "b@example.com"])

    def test_invalid_addresses_stop_everything_and_are_all_listed(self):
        with self.assertRaises(EmailError) as cm:
            emailer.load_settings(self.settings("recipients: [ok@example.com, nope, 'two words@x.com', a@b]"))
        for bad in ("nope", "two words@x.com", "a@b"):
            self.assertIn(bad, str(cm.exception))
        self.assertNotIn("ok@example.com,", str(cm.exception))

    def test_addresses_that_try_to_inject_headers_are_rejected(self):
        for evil in ("a@example.com\nBcc: x@y.com", "a@example.com, b@example.com", "a@example.com;b@example.com",
                     "<a@example.com>", 'a"b@example.com'):
            with self.assertRaises(EmailError, msg=repr(evil)):
                emailer.load_settings(self.settings(f"recipients:\n  - {json.dumps(evil)}"))

    def test_a_display_name_cannot_contain_line_breaks(self):
        s = emailer.load_settings(self.settings('recipients:\n  - {address: a@example.com, name: "Bea\\nBcc: x@y.com"}'))
        self.assertNotIn("\n", s["recipients"][0]["name"])

    def test_options(self):
        s = emailer.load_settings(self.settings("enabled: false\nrecipients: [a@example.com]\nattach: [html, markdown]\n"
                                                "subject_prefix: Daily\ntopics_in_subject: 5"))
        self.assertEqual((s["enabled"], s["attach"], s["subject_prefix"], s["topics_in_subject"]),
                         (False, ["html", "markdown"], "Daily", 5))
        s = emailer.load_settings(self.settings("recipients: [a@example.com]\nattach: []"))
        self.assertEqual(s["attach"], [])

    def test_unknown_attachment_kinds_are_rejected(self):
        with self.assertRaises(EmailError) as cm:
            emailer.load_settings(self.settings("recipients: [a@example.com]\nattach: [docx]"))
        self.assertIn("pdf", str(cm.exception))

    def test_a_missing_file_means_the_defaults_and_a_broken_one_has_a_helpful_message(self):
        s = emailer.load_settings(os.path.join(self.dir, "nope.yaml"))
        self.assertEqual((s["recipients"], s["attach"], s["enabled"]), ([], ["pdf"], True))
        with self.assertRaises(EmailError) as cm:
            emailer.load_settings(self.settings("recipients: [unclosed"))
        self.assertIn("not valid YAML", str(cm.exception))

    def test_an_empty_file_gives_no_recipients_not_a_crash(self):
        self.assertEqual(emailer.load_settings(self.settings(""))["recipients"], [])


class SmtpSettingsTests(unittest.TestCase):
    def test_defaults_target_gmail_with_starttls(self):
        s = emailer.smtp_settings(dict(ENV))
        self.assertEqual((s["host"], s["port"], s["user"], s["sender"]), ("smtp.gmail.com", 587, "sender@gmail.com", "sender@gmail.com"))

    def test_everything_can_be_overridden(self):
        s = emailer.smtp_settings(dict(ENV, SMTP_HOST="smtp.example.com", SMTP_PORT="465", MAIL_FROM="news@example.com"))
        self.assertEqual((s["host"], s["port"], s["sender"]), ("smtp.example.com", 465, "news@example.com"))

    def test_empty_secrets_count_as_missing_and_the_message_explains_gmail_app_passwords(self):
        for env in ({}, {"SMTP_USERNAME": "", "SMTP_PASSWORD": ""}, {"SMTP_USERNAME": "x@gmail.com"}):
            with self.assertRaises(EmailError) as cm:
                emailer.smtp_settings(env)
            self.assertIn("app password", str(cm.exception))
        with self.assertRaises(EmailError) as cm:
            emailer.smtp_settings({"SMTP_PASSWORD": "x"})
        self.assertIn("SMTP_USERNAME", str(cm.exception))
        self.assertNotIn("SMTP_PASSWORD and", str(cm.exception))

    def test_blank_optional_values_fall_back_to_the_defaults(self):
        s = emailer.smtp_settings(dict(ENV, SMTP_HOST="", SMTP_PORT="", MAIL_FROM=""))
        self.assertEqual((s["host"], s["port"], s["sender"]), ("smtp.gmail.com", 587, "sender@gmail.com"))

    def test_a_non_numeric_port_is_rejected(self):
        with self.assertRaises(EmailError):
            emailer.smtp_settings(dict(ENV, SMTP_PORT="abc"))


class FindReportTests(FilesCase):
    def test_the_newest_report_is_found_with_its_sibling_files(self):
        self.report("2026-11-08")
        newest = self.report("2026-11-10")
        os.utime(newest + ".json", (9_000_000_000, 9_000_000_000))
        r = emailer.find_report(self.data)
        self.assertEqual((r["day"], r["json"]), ("2026-11-10", newest + ".json"))
        self.assertEqual((r["html"], r["md"], r["email_html"]), (newest + ".html", newest + ".md", newest + ".email.html"))

    def test_a_given_day_is_found_even_if_newer_reports_exist(self):
        old = self.report("2026-11-08")
        self.report("2026-11-10")
        self.assertEqual(emailer.find_report(self.data, "2026-11-08")["json"], old + ".json")

    def test_reports_named_with_a_subject_are_found_and_the_day_still_parsed(self):
        self.report("2026-11-10-irna-ir")
        self.assertEqual(emailer.find_report(self.data)["day"], "2026-11-10")

    def test_no_report_means_a_clear_error(self):
        with self.assertRaises(EmailError) as cm:
            emailer.find_report(self.data)
        self.assertIn("python run.py", str(cm.exception))
        self.report("2026-11-10")
        with self.assertRaises(EmailError) as cm:
            emailer.find_report(self.data, "2020-01-01")
        self.assertIn("2020-01-01", str(cm.exception))


class SubjectAndMessageTests(unittest.TestCase):
    def test_subject_lists_the_top_topics(self):
        results = [{"topic": t} for t in ("Midterms", "Krakow shooting", "Stephen Miller", "Fourth")]
        self.assertEqual(emailer.make_subject("HameTarafNews", "2026-11-10", results, 3),
                         "HameTarafNews 2026-11-10: Midterms, Krakow shooting, Stephen Miller")
        self.assertEqual(emailer.make_subject("HameTarafNews", "2026-11-10", results, 1), "HameTarafNews 2026-11-10: Midterms")

    def test_subject_without_topics_and_with_hostile_text(self):
        self.assertEqual(emailer.make_subject("HameTarafNews", "2026-11-10", [], 3), "HameTarafNews 2026-11-10")
        self.assertEqual(emailer.make_subject("X", "d", [{"topic": "a\nBcc: x@y.com"}], 3), "X d: a Bcc: x@y.com")
        long = emailer.make_subject("HameTarafNews", "d", [{"topic": "x" * 500}] * 5, 5)
        self.assertLessEqual(len(long), 150)

    def test_the_message_has_plain_and_html_parts_attachments_and_clean_headers(self):
        rec = {"address": "reader@example.com", "name": "Reader Ö"}
        msg = emailer.build_message("news@example.com", rec, "Subject é\nBcc: x@y.com", "plain é", "<p>html é</p>",
                                    [("r.html", "<html>é</html>".encode("utf-8"), "text/html")])
        parsed = email.message_from_bytes(bytes(msg), policy=policy.default)
        self.assertEqual(parsed["From"], "news@example.com")
        self.assertIn("reader@example.com", parsed["To"])
        self.assertNotIn("\n", str(parsed["Subject"]))
        self.assertIn("Subject", parsed["Subject"])
        self.assertTrue(parsed["Message-ID"].endswith("@example.com>"))
        self.assertIsNone(parsed["Bcc"])
        self.assertEqual(parsed.get_body(("plain",)).get_content().strip(), "plain é")
        self.assertIn("html é", parsed.get_body(("html",)).get_content())
        attachment = next(parsed.iter_attachments())
        self.assertEqual((attachment.get_filename(), attachment.get_content_type()), ("r.html", "text/html"))


class SendReportTests(FilesCase):
    def setUp(self):
        super().setUp()
        self.settings("recipients: [a@example.com, 'b@example.com']\n")
        self.report()

    def send(self, environ=None, **kw):
        log = kw.pop("log", [])
        connect = kw.pop("connect", None) or fake_connect(log)
        summary = emailer.send_report(self.data, self.yaml, environ=dict(ENV) if environ is None else environ,
                                      connect=connect, **kw)
        return summary, log

    def test_each_recipient_gets_their_own_message(self):
        summary, log = self.send()
        sent = [x[1] for x in log if x[0] == "send"]
        self.assertEqual((summary["sent"], len(sent)), (2, 2))
        self.assertEqual([str(m["To"]) for m in sent], ["a@example.com", "b@example.com"])
        for m in sent:
            self.assertNotIn("b@example.com" if "a@example.com" in str(m["To"]) else "a@example.com", bytes(m).decode("utf-8", "ignore"))
            self.assertEqual(m["Subject"], "HameTarafNews 2026-11-10: Midterms, Krakow shooting")
            self.assertEqual(m["From"], "sender@gmail.com")

    def test_connection_login_and_cleanup(self):
        _, log = self.send()
        self.assertEqual(log[0], ("connect", "smtp.gmail.com", 587, False))
        self.assertEqual(log[1], ("login", "sender@gmail.com", "abcd efgh ijkl mnop"))
        self.assertEqual(log[-1], ("quit",))

    def test_port_465_uses_implicit_ssl(self):
        _, log = self.send(environ=dict(ENV, SMTP_PORT="465"))
        self.assertEqual(log[0], ("connect", "smtp.gmail.com", 465, True))

    def test_the_email_body_comes_from_the_email_html_and_the_report_is_attached(self):
        _, log = self.send()
        msg = [x[1] for x in log if x[0] == "send"][0]
        self.assertIn("email body é", msg.get_body(("html",)).get_content())
        self.assertIn("plain text body é", msg.get_body(("plain",)).get_content())
        names = [a.get_filename() for a in msg.iter_attachments()]
        self.assertEqual(names, ["HameTarafNews-2026-11-10.html"])
        self.assertIn("full report", next(msg.iter_attachments()).get_content())

    def test_attachments_follow_the_settings(self):
        self.settings("recipients: [a@example.com]\nattach: [html, markdown]")
        _, log = self.send()
        names = [a.get_filename() for a in [x[1] for x in log if x[0] == "send"][0].iter_attachments()]
        self.assertEqual(names, ["HameTarafNews-2026-11-10.html", "HameTarafNews-2026-11-10.md"])
        self.settings("recipients: [a@example.com]\nattach: []")
        _, log = self.send()
        self.assertEqual(list([x[1] for x in log if x[0] == "send"][0].iter_attachments()), [])

    def test_without_an_email_version_the_full_html_is_the_body(self):
        os.remove(os.path.join(self.data, "reports", "2026-11-10.email.html"))
        _, log = self.send()
        self.assertIn("full report", [x[1] for x in log if x[0] == "send"][0].get_body(("html",)).get_content())

    def test_an_incomplete_report_is_reported_not_crashed_on(self):
        os.remove(os.path.join(self.data, "reports", "2026-11-10.email.html"))
        os.remove(os.path.join(self.data, "reports", "2026-11-10.html"))
        with self.assertRaises(EmailError) as cm:
            self.send()
        self.assertIn("incomplete", str(cm.exception))

    def test_to_overrides_the_list_for_a_test_send(self):
        summary, log = self.send(to="me@example.com")
        self.assertEqual(summary["recipients"], ["me@example.com"])
        self.assertEqual(len([x for x in log if x[0] == "send"]), 1)
        with self.assertRaises(EmailError):
            self.send(to="not an address")

    def test_switched_off_sends_nothing_but_a_test_send_still_works(self):
        self.settings("enabled: false\nrecipients: [a@example.com]")
        summary, log = self.send()
        self.assertEqual((summary["sent"], log), (0, []))
        self.assertIn("switched off", summary["skipped"])
        self.assertEqual(self.send(to="me@example.com")[0]["sent"], 1)

    def test_secret_recipients_are_added_without_duplicates(self):
        env = dict(ENV, EMAIL_RECIPIENTS="c@example.com; B@example.com,\nd@example.com")
        summary, log = self.send(environ=env)
        self.assertEqual(summary["recipients"], ["a@example.com", "b@example.com", "c@example.com", "d@example.com"])
        self.assertEqual(len([x for x in log if x[0] == "send"]), 4)

    def test_secret_alone_is_enough_and_a_bad_entry_is_named_without_echoing_it(self):
        self.settings("recipients: []")
        self.assertEqual(self.send(environ=dict(ENV, EMAIL_RECIPIENTS="c@example.com"))[0]["sent"], 1)
        with self.assertRaises(EmailError) as cm:
            self.send(environ=dict(ENV, EMAIL_RECIPIENTS="c@example.com secret-typo"))
        self.assertIn("entry 2", str(cm.exception))
        self.assertNotIn("secret-typo", str(cm.exception))

    def test_to_ignores_the_secret(self):
        summary, _ = self.send(environ=dict(ENV, EMAIL_RECIPIENTS="c@example.com"), to="me@example.com")
        self.assertEqual(summary["recipients"], ["me@example.com"])

    def test_no_recipients_is_an_error(self):
        self.settings("recipients: []")
        with self.assertRaises(EmailError) as cm:
            self.send()
        self.assertIn("No recipients", str(cm.exception))

    def test_missing_credentials_are_reported_before_any_connection(self):
        log = []
        with self.assertRaises(EmailError):
            emailer.send_report(self.data, self.yaml, environ={}, connect=fake_connect(log))
        self.assertEqual(log, [])

    def test_a_rejected_login_explains_app_passwords_and_never_shows_the_password(self):
        err = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        with self.assertRaises(EmailError) as cm:
            self.send(connect=fake_connect([], fail_login=err))
        self.assertIn("APP PASSWORD", str(cm.exception))
        self.assertNotIn("abcd efgh", str(cm.exception))

    def test_network_and_server_errors_become_readable_errors(self):
        for failure in (OSError("Network is unreachable"), smtplib.SMTPServerDisconnected("gone")):
            with self.assertRaises(EmailError) as cm:
                self.send(connect=fake_connect([], fail_connect=failure))
            self.assertIn("smtp.gmail.com:587", str(cm.exception))
        with self.assertRaises(EmailError):
            self.send(connect=fake_connect([], fail_send=smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"no")})))

    def test_the_password_is_never_in_the_summary_or_the_log_output(self):
        with self.assertLogs("trendwatch", level="INFO") as logs:
            summary, _ = self.send()
        self.assertNotIn("abcd efgh", json.dumps(summary))
        self.assertNotIn("abcd efgh", " ".join(logs.output))


class DeliveryResilienceTests(FilesCase):
    def setUp(self):
        super().setUp()
        self.settings("recipients: [a@example.com, b@example.com]\n")
        self.report()

    def connect_failing_on(self, log, *failing_ports, error=None, fail_send_after=None):
        error = error or smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

        def connect(host, port, use_ssl, family=None):
            log.append(("connect", host, port, use_ssl) if family is None else ("connect", host, port, use_ssl, "ipv4"))
            if port in failing_ports:
                raise error
            return FakeServer(log, fail_send=fail_send_after)
        return connect

    def send(self, environ=None, connect=None):
        return emailer.send_report(self.data, self.yaml, environ=dict(ENV) if environ is None else environ, connect=connect)

    def test_a_disconnect_on_587_is_retried_over_ipv4_and_then_on_465_and_the_summary_says_which_port_worked(self):
        log = []
        summary = self.send(connect=self.connect_failing_on(log, 587))
        self.assertEqual([x for x in log if x[0] == "connect"],
                         [("connect", "smtp.gmail.com", 587, False), ("connect", "smtp.gmail.com", 587, False, "ipv4"),
                          ("connect", "smtp.gmail.com", 465, True)])
        self.assertEqual((summary["sent"], summary["port"]), (2, 465))
        self.assertEqual(len([x for x in log if x[0] == "send"]), 2)

    def test_the_default_port_is_used_first_and_no_fallback_is_needed_when_it_works(self):
        log = []
        summary = self.send(connect=self.connect_failing_on(log))
        self.assertEqual(summary["port"], 587)
        self.assertEqual(len([x for x in log if x[0] == "connect"]), 1)

    def test_an_explicit_port_is_respected_and_never_replaced(self):
        log = []
        with self.assertRaises(EmailError):
            self.send(environ=dict(ENV, SMTP_PORT="587"), connect=self.connect_failing_on(log, 587))
        self.assertEqual([x[2] for x in log if x[0] == "connect"], [587, 587])      # default, then IPv4 only; never 465
        log = []
        self.assertEqual(self.send(environ=dict(ENV, SMTP_PORT="465"), connect=self.connect_failing_on(log, 587))["port"], 465)

    def test_when_both_ports_fail_the_error_lists_both_and_explains_likely_causes(self):
        with self.assertRaises(EmailError) as cm:
            self.send(connect=self.connect_failing_on([], 587, 465))
        text = str(cm.exception)
        self.assertIn("smtp.gmail.com:587 failed while connecting: SMTPServerDisconnected: Connection unexpectedly closed", text)
        self.assertIn("smtp.gmail.com:465 failed while connecting", text)
        self.assertIn("smtp.gmail.com:587 (IPv4 only) failed while connecting", text)
        for hint in ("antivirus", "--diagnose", "GitHub Actions"):
            self.assertIn(hint, text)

    def test_other_connection_errors_get_the_same_hints_but_a_plain_error_does_not(self):
        with self.assertRaises(EmailError) as cm:
            self.send(connect=self.connect_failing_on([], 587, 465, error=TimeoutError("timed out")))
        self.assertIn("antivirus", str(cm.exception))
        with self.assertRaises(EmailError) as cm:
            self.send(connect=self.connect_failing_on([], 587, 465, error=smtplib.SMTPHeloError(500, b"no")))
        self.assertNotIn("antivirus", str(cm.exception))

    def test_a_login_failure_is_not_retried_on_the_other_port(self):
        log = []
        err = smtplib.SMTPAuthenticationError(535, b"bad")
        with self.assertRaises(EmailError) as cm:
            emailer.send_report(self.data, self.yaml, environ=dict(ENV), connect=fake_connect(log, fail_login=err))
        self.assertIn("APP PASSWORD", str(cm.exception))
        self.assertEqual(len([x for x in log if x[0] == "connect"]), 1)

    def test_a_failure_after_connecting_is_never_retried_so_nobody_gets_two_copies(self):
        log = []
        refused = smtplib.SMTPRecipientsRefused({"b@example.com": (550, b"no")})
        with self.assertRaises(EmailError) as cm:
            self.send(connect=self.connect_failing_on(log, fail_send_after=refused))
        self.assertEqual(len([x for x in log if x[0] == "connect"]), 1)
        self.assertIn("failed while sending", str(cm.exception))
        self.assertNotIn("antivirus", str(cm.exception))

    def test_a_login_stage_network_error_is_reported_with_its_stage_and_not_retried(self):
        log = []

        def connect(host, port, use_ssl, family=None):
            log.append(port)
            server = FakeServer([])
            server.login = lambda u, p: (_ for _ in ()).throw(OSError("reset by peer"))
            return server

        with self.assertRaises(EmailError) as cm:
            self.send(connect=connect)
        self.assertEqual(log, [587])
        self.assertIn("failed while logging in", str(cm.exception))

    def test_the_password_never_appears_in_any_error(self):
        for failing in ((587,), (587, 465)):
            try:
                self.send(connect=self.connect_failing_on([], *failing))
            except EmailError as e:
                self.assertNotIn("abcd efgh", str(e))

    def test_settings_remember_whether_the_port_was_chosen(self):
        self.assertFalse(emailer.smtp_settings(dict(ENV))["port_explicit"])
        self.assertFalse(emailer.smtp_settings(dict(ENV, SMTP_PORT=""))["port_explicit"])
        self.assertTrue(emailer.smtp_settings(dict(ENV, SMTP_PORT="587"))["port_explicit"])


class FakeProbeServer:
    def __init__(self, starttls=True, fail=None):
        self.offers_starttls, self.fail, self.calls = starttls, fail, []

    def ehlo(self):
        self.calls.append("ehlo")
        if self.fail == "ehlo":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def has_extn(self, name):
        return self.offers_starttls

    def starttls(self, context=None):
        self.calls.append("starttls")
        if self.fail == "starttls":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def quit(self):
        self.calls.append("quit")


def make_for(behaviour):
    """behaviour: port -> 'ok' | exception to raise on connect | 'ehlo' / 'starttls' / 'nostarttls'."""
    def make(host, port, use_ssl):
        b = behaviour[port]
        if isinstance(b, Exception):
            raise b
        return FakeProbeServer(starttls=b != "nostarttls", fail=b if b in ("ehlo", "starttls") else None)
    return make


class DiagnoseTests(unittest.TestCase):
    def test_a_healthy_connection_walks_every_step(self):
        r = emailer.probe_port("smtp.gmail.com", 587, make_for({587: "ok"}))
        self.assertEqual((r["ok"], r["failed_at"]), (True, None))
        self.assertEqual(r["steps"], ["connected and received the server greeting", "EHLO accepted",
                                      "STARTTLS upgraded the connection to encrypted"])
        r = emailer.probe_port("smtp.gmail.com", 465, make_for({465: "ok"}))
        self.assertEqual(r["steps"][-1], "encrypted from the start (SSL)")

    def test_each_failure_point_is_named(self):
        cases = [(smtplib.SMTPServerDisconnected("Connection unexpectedly closed"), "connecting / greeting"),
                 (ConnectionRefusedError("refused"), "connecting / greeting"), ("ehlo", "EHLO"), ("starttls", "STARTTLS"),
                 ("nostarttls", "STARTTLS")]
        for behaviour, step in cases:
            r = emailer.probe_port("h", 587, make_for({587: behaviour}))
            self.assertEqual((r["ok"], r["failed_at"]), (False, step), behaviour)
        self.assertIn("does not offer STARTTLS", emailer.probe_port("h", 587, make_for({587: "nostarttls"}))["error"])

    def test_everything_working_points_at_the_login(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: "ok", 465: "ok"}))
        self.assertIn("Checking the connection to smtp.gmail.com (no login is attempted)", text)
        self.assertIn("Both ports work from here", text)
        self.assertIn("app password", text)
        self.assertNotIn("FAILED", text)

    def test_the_exact_error_from_the_report_is_recognised_as_a_closed_connection(self):
        gone = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: gone, 465: gone}))
        self.assertIn("FAILED  at connecting / greeting: SMTPServerDisconnected: Connection unexpectedly closed", text)
        self.assertIn("closed straight away", text)
        self.assertIn("antivirus", text)
        self.assertIn("phone hotspot", text)
        self.assertIn("GitHub Actions is not behind your antivirus", text)

    def test_unreachable_ports_are_described_as_a_blocked_network(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: TimeoutError("timed out"), 465: OSError("unreachable")}))
        self.assertIn("cannot be made at all", text)
        self.assertNotIn("closed straight away", text)

    def test_one_working_port_is_recommended_with_the_exact_command(self):
        gone = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: gone, 465: "ok"}))
        self.assertIn("Port 465 works but the other one does not", text)
        self.assertIn('$env:SMTP_PORT = "465"', text)
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: "ok", 465: gone}))
        self.assertIn('SMTP_PORT = "587"', text)

    def test_no_login_is_ever_attempted_and_the_connection_is_closed(self):
        servers = []

        def make(host, port, use_ssl):
            servers.append(FakeProbeServer())
            return servers[-1]

        emailer.diagnose("h", make=make)
        for server in servers:
            self.assertNotIn("login", server.calls)
            self.assertEqual(server.calls[-1], "quit")

    def test_the_real_connection_code_builds_the_right_kind_of_socket(self):
        made = {}

        class Plain:
            def __init__(self, host, port, timeout=None):
                made["plain"] = (host, port, timeout)

        class Ssl:
            def __init__(self, host, port, timeout=None, context=None):
                made["ssl"] = (host, port, timeout, context.check_hostname)

        with unittest.mock.patch.object(smtplib, "SMTP", Plain), unittest.mock.patch.object(smtplib, "SMTP_SSL", Ssl):
            emailer._make("smtp.gmail.com", 587, False)
            emailer._make("smtp.gmail.com", 465, True)
        self.assertEqual(made, {"plain": ("smtp.gmail.com", 587, 10), "ssl": ("smtp.gmail.com", 465, 10, True)})


class FakeNet:
    """Scripted address-level network: behaviour per (family, address) -> 'ok' | 'closed' | 'silent' | 'refused'."""

    def __init__(self, behaviour, addresses=None, dns_error=None):
        self.behaviour = behaviour
        self._addresses = addresses or [(socket.AF_INET6, ("2a00::1", 0)), (socket.AF_INET, ("142.250.1.1", 0))]
        self.dns_error, self.closed = dns_error, []

    def addresses(self, host, port):
        if self.dns_error:
            raise self.dns_error
        return [(f, (a[0], port)) for f, a in self._addresses]

    def connect(self, family, sockaddr, timeout):
        b = self.behaviour[(family, sockaddr[0])]
        if b == "refused":
            raise ConnectionRefusedError("refused")
        if b == "blocked":
            raise TimeoutError("timed out")
        return (family, sockaddr[0], b)

    def wrap(self, sock, host):
        return sock

    def read_greeting(self, sock, timeout):
        b = sock[2]
        if b == "silent":
            raise TimeoutError("timed out")
        if b == "closed":
            raise ConnectionError("the server closed the connection without sending a greeting")
        return "220 smtp.gmail.com ESMTP ready"

    def close(self, sock):
        self.closed.append(sock)


V6, V4 = (socket.AF_INET6, "2a00::1"), (socket.AF_INET, "142.250.1.1")
GONE = smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out")


class AddressLevelDiagnoseTests(unittest.TestCase):
    def run_diag(self, behaviour, make_behaviour=None, **kw):
        make = make_for(make_behaviour or {587: GONE, 465: GONE})
        return emailer.diagnose("smtp.gmail.com", make=make, net=FakeNet(behaviour, **kw))

    def test_each_address_is_listed_with_what_happened(self):
        text = self.run_diag({V6: "silent", V4: "ok"})
        self.assertIn("IPv6 2a00::1: connected in", text)
        self.assertIn("but then: TimeoutError: timed out", text)
        self.assertIn("IPv4 142.250.1.1: connected in", text)
        self.assertIn("the server answered: 220 smtp.gmail.com ESMTP ready", text)

    def test_ipv4_working_while_ipv6_stalls_is_named_as_an_ipv6_problem_and_says_it_is_handled(self):
        text = self.run_diag({V6: "silent", V4: "ok"})
        self.assertIn("IPv4 works but IPv6 does not", text)
        self.assertIn("retries over IPv4 only automatically", text)
        self.assertIn("turning off IPv6", text)

    def test_the_users_actual_symptom_every_address_connects_and_nothing_comes_back(self):
        text = self.run_diag({V6: "silent", V4: "silent"})
        self.assertIn("Connections are accepted but nothing ever comes back, not even the server's greeting", text)
        self.assertIn("antivirus", text)
        self.assertNotIn("closed straight away", text)
        self.assertNotIn("IPv4 works but IPv6 does not", text)

    def test_connections_closed_at_once_are_described_differently_from_silent_ones(self):
        text = self.run_diag({V6: "closed", V4: "closed"})
        self.assertIn("closed straight away", text)
        self.assertNotIn("nothing ever comes back", text)

    def test_when_no_tcp_connection_can_be_made_the_network_is_blocking_mail(self):
        text = self.run_diag({V6: "blocked", V4: "refused"})
        self.assertIn("No connection can be made at all", text)
        self.assertIn("could not connect (ConnectionRefusedError: refused)", text)

    def test_a_failed_name_lookup_is_reported_as_a_dns_problem(self):
        text = self.run_diag({}, dns_error=socket.gaierror("Name or service not known"))
        self.assertIn("could not look up smtp.gmail.com", text)
        self.assertIn("cannot be looked up. Check your internet connection and DNS", text)

    def test_when_everything_works_the_advice_points_at_the_login(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: "ok", 465: "ok"}), net=FakeNet({V6: "ok", V4: "ok"}))
        self.assertIn("Both ports work from here", text)
        self.assertNotIn("FAILED", text)

    def test_sockets_are_always_closed_and_at_most_four_addresses_are_tried(self):
        many = [(socket.AF_INET, (f"10.0.0.{i}", 0)) for i in range(8)]
        net = FakeNet({(socket.AF_INET, f"10.0.0.{i}"): "ok" for i in range(8)}, addresses=many)
        emailer.diagnose("h", ports=(587,), make=make_for({587: "ok"}), net=net)
        self.assertEqual(len(net.closed), 4)

    def test_without_the_address_level_check_the_output_is_as_before(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: GONE, 465: GONE}))
        self.assertNotIn("IPv4", text)
        self.assertIn("never answers", text)


class TimeoutWordingTests(unittest.TestCase):
    def test_the_exact_output_a_user_saw_is_described_as_a_stall_not_an_instant_close(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({
            587: smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out"),
            465: smtplib.SMTPServerDisconnected("Connection unexpectedly closed: The read operation timed out")}))
        self.assertIn("never answers", text)
        self.assertNotIn("closed straight away", text)
        self.assertIn("GitHub Actions is not behind your antivirus", text)

    def test_a_plain_connect_timeout_still_means_blocked(self):
        text = emailer.diagnose("smtp.gmail.com", make=make_for({587: TimeoutError("timed out"), 465: TimeoutError("timed out")}))
        self.assertIn("cannot be made at all", text)


class RealNetTests(unittest.TestCase):
    def test_addresses_are_deduplicated_and_keep_their_family(self):
        info = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2a00::1", 587, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.1.1", 587)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.1.1", 587))]
        with unittest.mock.patch.object(socket, "getaddrinfo", return_value=info):
            out = emailer.RealNet().addresses("smtp.gmail.com", 587)
        self.assertEqual([(f, a[0]) for f, a in out], [(socket.AF_INET6, "2a00::1"), (socket.AF_INET, "142.250.1.1")])

    def test_reading_a_greeting_decodes_it_and_an_empty_read_means_the_server_hung_up(self):
        class Sock:
            def __init__(self, data):
                self.data = data

            def settimeout(self, t):
                self.t = t

            def recv(self, n):
                return self.data

        self.assertEqual(emailer.RealNet().read_greeting(Sock(b"220 smtp.gmail.com ESMTP\r\n"), 5), "220 smtp.gmail.com ESMTP")
        with self.assertRaises(ConnectionError):
            emailer.RealNet().read_greeting(Sock(b""), 5)

    def test_a_failed_tcp_connect_closes_its_socket(self):
        closed = []

        class Sock:
            def __init__(self, *a):
                pass

            def settimeout(self, t):
                pass

            def connect(self, addr):
                raise TimeoutError("timed out")

            def close(self):
                closed.append(True)

        with unittest.mock.patch.object(socket, "socket", Sock):
            with self.assertRaises(TimeoutError):
                emailer.RealNet().connect(socket.AF_INET, ("1.2.3.4", 587), 1)
        self.assertEqual(closed, [True])


class DefaultConnectTests(unittest.TestCase):
    def test_port_587_connects_in_the_clear_and_upgrades_with_starttls(self):
        calls = []

        class Server:
            def __init__(self, host, port, timeout=None):
                calls.append(("SMTP", host, port, timeout))

            def ehlo(self):
                calls.append("ehlo")

            def starttls(self, context=None):
                calls.append(("starttls", context is not None and context.check_hostname))

        with unittest.mock.patch.object(smtplib, "SMTP", Server):
            server = emailer.default_connect("smtp.gmail.com", 587, False)
        self.assertIsInstance(server, Server)
        self.assertEqual(calls, [("SMTP", "smtp.gmail.com", 587, 20), "ehlo", ("starttls", True), "ehlo"])

    def test_port_465_uses_ssl_from_the_start_with_certificate_checking(self):
        seen = {}

        class SslServer:
            def __init__(self, host, port, timeout=None, context=None):
                seen.update(host=host, port=port, timeout=timeout, verifies=context.check_hostname)

        with unittest.mock.patch.object(smtplib, "SMTP_SSL", SslServer):
            emailer.default_connect("smtp.example.com", 465, True)
        self.assertEqual(seen, {"host": "smtp.example.com", "port": 465, "timeout": 20, "verifies": True})


class Ipv4OnlyTests(unittest.TestCase):
    def test_the_plain_connection_resolves_an_ipv4_address_and_connects_to_it(self):
        calls = {}
        cls = emailer._plain_class(socket.AF_INET)
        server = cls()                                    # no host: nothing is connected yet
        with unittest.mock.patch.object(socket, "getaddrinfo",
                                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.1.1", 587))]) as gai, \
                unittest.mock.patch.object(socket, "create_connection", side_effect=lambda *a: calls.setdefault("conn", a)):
            server._get_socket("smtp.gmail.com", 587, 7)
        gai.assert_called_once_with("smtp.gmail.com", 587, socket.AF_INET, socket.SOCK_STREAM)
        self.assertEqual(calls["conn"][0:3], (("142.250.1.1", 587), 7, None))

    def test_the_default_family_is_left_to_the_system(self):
        with unittest.mock.patch.object(socket, "create_connection", return_value="sock") as cc:
            self.assertEqual(emailer._plain_class(None)()._get_socket("smtp.gmail.com", 587, 5), "sock")
        self.assertEqual(cc.call_args[0][0], ("smtp.gmail.com", 587))          # by name: the system picks the address

    def test_the_ssl_connection_forced_to_ipv4_still_verifies_the_certificate_by_host_name(self):
        seen = {}

        class Ctx:
            def wrap_socket(self, sock, server_hostname=None):
                seen.update(sock=sock, hostname=server_hostname)
                return "wrapped"

        server = emailer._ssl_class(socket.AF_INET)(context=Ctx())
        server._host = "smtp.gmail.com"
        with unittest.mock.patch.object(socket, "getaddrinfo",
                                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.9.9", 465))]), \
                unittest.mock.patch.object(socket, "create_connection", return_value="raw"):
            self.assertEqual(server._get_socket("smtp.gmail.com", 465, 5), "wrapped")
        self.assertEqual(seen, {"sock": "raw", "hostname": "smtp.gmail.com"})

    def test_default_connect_only_uses_the_ipv4_classes_when_asked(self):
        built = []

        class Plain:
            def __init__(self, host, port, timeout=None):
                built.append("system")

            def ehlo(self): pass
            def starttls(self, context=None): pass

        with unittest.mock.patch.object(smtplib, "SMTP", Plain), \
                unittest.mock.patch.object(emailer, "_plain_class", side_effect=lambda fam: (built.append("ipv4"), Plain)[1]):
            emailer.default_connect("h", 587, False)
            emailer.default_connect("h", 587, False, family=socket.AF_INET)
        self.assertEqual(built, ["system", "ipv4", "system"])

    def test_a_stall_on_the_default_route_that_works_over_ipv4_succeeds_without_trying_465(self):
        log = []

        def connect(host, port, use_ssl, family=None):
            log.append((port, family))
            if family is None:
                raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out")
            return FakeServer([])

        tmp = tempfile.mkdtemp()
        base = os.path.join(tmp, "data", "reports", "2026-11-10")
        for ext, text in ((".json", json.dumps([{"topic": "T"}])), (".md", "m"), (".html", "<p>h</p>"), (".email.html", "<p>e</p>")):
            write(base + ext, text)
        write(os.path.join(tmp, "emails.yaml"), "recipients: [a@example.com]\n")
        with self.assertLogs("trendwatch", level="INFO") as logs:
            summary = emailer.send_report(os.path.join(tmp, "data"), os.path.join(tmp, "emails.yaml"), environ=dict(ENV), connect=connect)
        self.assertEqual((summary["sent"], summary["port"]), (1, 587))
        self.assertEqual(log, [(587, None), (587, socket.AF_INET)])
        self.assertTrue(any("worked over IPv4 only" in line for line in logs.output))


class DryRunTests(FilesCase):
    def setUp(self):
        super().setUp()
        self.settings("recipients: [a@example.com]\n")
        self.report()

    def test_a_dry_run_needs_no_credentials_and_sends_nothing(self):
        log = []
        summary = emailer.send_report(self.data, self.yaml, environ={}, dry_run=True, connect=fake_connect(log))
        self.assertEqual(log, [])
        self.assertTrue(summary["dry_run"])
        self.assertEqual((summary["subject"], summary["recipients"], summary["attachments"]),
                         ("HameTarafNews 2026-11-10: Midterms, Krakow shooting", ["a@example.com"], ["HameTarafNews-2026-11-10.html"]))

    def test_it_saves_a_preview_page_and_the_raw_message(self):
        summary = emailer.send_report(self.data, self.yaml, environ={}, dry_run=True)
        self.assertIn("email body", open(summary["preview"], encoding="utf-8").read())
        raw = open(os.path.join(self.data, "email-preview.eml"), "rb").read()
        self.assertIn(b"Subject: HameTarafNews 2026-11-10", raw)


if __name__ == "__main__":
    unittest.main()


class PlainSummaryTests(unittest.TestCase):
    def test_a_short_report_is_sent_whole(self):
        self.assertEqual(emailer.plain_summary("# Title\n\nshort"), "# Title\n\nshort")

    def test_a_long_report_is_cut_at_a_line_break_and_points_to_the_attachment(self):
        text = "\n".join(f"line {i} " + "x" * 50 for i in range(2000))
        out = emailer.plain_summary(text)
        self.assertLessEqual(len(out), emailer.PLAIN_LIMIT + 100)
        self.assertTrue(out.startswith("line 0 "))
        self.assertIn("For full news, open the attached PDF.", out)
        self.assertNotIn("line 1999", out)
        self.assertTrue(out.split("\n\n...")[0].split("\n")[-1].endswith("x" * 50))     # no half-cut line
