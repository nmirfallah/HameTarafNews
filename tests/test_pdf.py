import os
import tempfile
import unittest
from types import SimpleNamespace

import helpers  # noqa: F401
from trendwatch import emailer, pdf, report


class PrintablePageTests(unittest.TestCase):
    def test_folded_sections_are_opened_and_print_rules_added(self):
        html = pdf.printable("<html><head></head><body><details><summary>a</summary>b</details>"
                             "<details open>c</details></body></html>")
        self.assertEqual(html.count("<details open"), 2)
        self.assertNotIn("open open", html)
        self.assertIn("@page", html)
        self.assertLess(html.index("@page"), html.index("<body>"))

    def test_the_page_gets_the_black_and_red_theme_and_the_logo_on_top(self):
        logo = pdf.logo_data_uri()
        self.assertTrue(logo.startswith("data:image/png;base64,"))
        html = pdf.printable("<html><head></head><body><main><h1>HameTarafNews</h1></main></body></html>", logo)
        for colour in ("#0a0a0a", "#e11d2e", "#ff5560"):
            self.assertIn(colour, html)
        self.assertIn("print-color-adjust:exact", html)          # without it the black background is not printed
        self.assertLess(html.index(logo), html.index("<h1>"))

    def test_a_missing_logo_file_is_not_an_error(self):
        self.assertIsNone(pdf.logo_data_uri("/no/such/logo.png"))
        self.assertNotIn("class='brand'", pdf.printable("<html><head></head><body><h1>x</h1></body></html>"))


class MakePdfTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.html = os.path.join(self._tmp.name, "r.html")
        with open(self.html, "w", encoding="utf-8") as f:
            f.write("<html><head></head><body><details>x</details></body></html>")
        self.out = os.path.join(self._tmp.name, "r.pdf")

    def fake_browser(self, write=True):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            target = next(a for a in cmd if a.startswith("--print-to-pdf=")).split("=", 1)[1]
            if write:
                with open(target, "wb") as f:
                    f.write(b"%PDF-1.4" + b"0" * 2000)
            return SimpleNamespace(returncode=0, stderr="")
        return run, calls

    def test_it_runs_the_browser_headless_on_a_print_ready_copy(self):
        run, calls = self.fake_browser()
        self.assertEqual(pdf.make_pdf(self.html, self.out, browser="chrome", run=run, environ={}), os.path.abspath(self.out))
        cmd = calls[0]
        self.assertEqual(cmd[0], "chrome")
        self.assertIn("--headless=new", cmd)
        self.assertNotIn("--no-sandbox", cmd)
        self.assertTrue(cmd[-1].startswith("file:///"))

    def test_on_github_actions_the_sandbox_flag_is_added(self):
        run, calls = self.fake_browser()
        pdf.make_pdf(self.html, self.out, browser="chrome", run=run, environ={"GITHUB_ACTIONS": "true"})
        self.assertEqual(calls[0][1], "--no-sandbox")

    def test_a_browser_that_makes_no_pdf_gives_a_clear_error(self):
        run, _ = self.fake_browser(write=False)
        with self.assertRaises(pdf.PdfError):
            pdf.make_pdf(self.html, self.out, browser="chrome", run=run, environ={})

    def test_chrome_bin_wins_when_looking_for_a_browser(self):
        self.assertEqual(pdf.find_browser({"CHROME_BIN": "/opt/chrome"}), "/opt/chrome")


class FitSavedEmailTests(unittest.TestCase):
    """The resend job emails a body saved by an earlier run, so the trimming is applied again when it is sent."""

    def saved(self, n=8, size=30000):
        topics = "".join(f"<!--topic--><p>BODY T{i}</p>{'x' * size}<!--/topic-->" for i in range(n))
        return ("<html><body><div>head" + topics + "<p>tail cards</p><!--closing-->" + report._closing(0)
                + "<!--/closing--></body></html>")

    def test_a_saved_long_body_is_trimmed_and_points_to_the_pdf(self):
        out = report.fit_email_html(self.saved())
        self.assertLessEqual(len(out.encode("utf-8")), report.EMAIL_CLIP_BYTES)
        self.assertIn("BODY T0", out)
        self.assertNotIn("BODY T7", out)
        self.assertIn("For full news, click on the PDF attached", out)
        self.assertIn("tail cards", out)                       # what comes after the topics is kept

    def test_trimming_twice_changes_nothing_more(self):
        once = report.fit_email_html(self.saved())
        self.assertEqual(report.fit_email_html(once), once)

    def test_a_body_that_fits_or_has_no_markers_is_left_alone(self):
        small = self.saved(n=2, size=100)
        self.assertEqual(report.fit_email_html(small), small)
        old = "<html>" + "x" * 200000 + "</html>"                # an email saved before the markers existed
        self.assertEqual(report.fit_email_html(old), old)

    def test_the_first_topic_is_kept_even_when_it_alone_is_too_big(self):
        out = report.fit_email_html(self.saved(n=3, size=120000))
        self.assertIn("BODY T0", out)
        self.assertIn("2 more analysed topics", out)


class EnsurePdfTests(unittest.TestCase):
    """The mailer makes the PDF itself, so run.py --email, send_report.py and the Action all behave the same."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.report = {"html": os.path.join(self._tmp.name, "r.html"), "pdf": os.path.join(self._tmp.name, "r.pdf"),
                       "day": "2026-12-07"}
        with open(self.report["html"], "w", encoding="utf-8") as f:
            f.write("<html></html>")
        self.made = []

    def fake_make(self, ok=True):
        def make(page, out, **kw):
            self.made.append(out)
            if not ok:
                raise pdf.PdfError("no browser")
            with open(out, "wb") as f:
                f.write(b"%PDF")
            return out
        return make

    def ensure(self, ok=True):
        from unittest import mock
        with mock.patch.object(pdf, "make_pdf", self.fake_make(ok)):
            return emailer.ensure_pdf(self.report)

    def age(self, path, seconds):
        t = os.path.getmtime(self.report["html"]) + seconds
        os.utime(path, (t, t))

    def test_a_missing_pdf_is_made(self):
        self.assertTrue(self.ensure())
        self.assertEqual(self.made, [self.report["pdf"]])

    def test_an_up_to_date_pdf_is_reused(self):
        with open(self.report["pdf"], "wb") as f:
            f.write(b"%PDF")
        self.age(self.report["pdf"], 10)
        self.assertTrue(self.ensure())
        self.assertEqual(self.made, [])

    def test_a_pdf_older_than_the_report_is_made_again(self):
        with open(self.report["pdf"], "wb") as f:
            f.write(b"%PDF old")
        self.age(self.report["pdf"], -10)
        self.assertTrue(self.ensure())
        self.assertEqual(self.made, [self.report["pdf"]])

    def test_when_it_cannot_be_made_an_old_pdf_is_removed_so_it_is_never_sent(self):
        with open(self.report["pdf"], "wb") as f:
            f.write(b"%PDF old")
        self.age(self.report["pdf"], -10)
        self.assertFalse(self.ensure(ok=False))
        self.assertFalse(os.path.exists(self.report["pdf"]))

    def test_no_report_page_means_no_pdf(self):
        os.remove(self.report["html"])
        self.assertFalse(self.ensure())


class EmailAttachmentTests(unittest.TestCase):
    def test_the_pdf_is_a_known_attachment_kind_with_the_right_type(self):
        self.assertEqual(emailer.ATTACHMENTS["pdf"], ("application/pdf", ".pdf"))

    def test_the_default_settings_attach_the_pdf(self):
        self.assertEqual(emailer.load_settings(os.path.join(helpers.ROOT, "emails.yaml"))["attach"], ["pdf"])


class TrimmingTests(unittest.TestCase):
    """Gmail cuts a long email off, so the email stops adding topics in time and ends by pointing to the PDF."""

    def results(self, n):
        return [{"topic": f"Topic {i}", "rank": i + 1} for i in range(n)]

    def render(self, n, size=30000, **kw):
        from unittest import mock
        with mock.patch.object(report, "_topic_email", lambda r: f"<p>BODY {r['topic']}</p>" + "x" * size):
            return report.render_email_html("d", self.results(n), (), None, **kw)

    def test_a_short_email_is_unchanged_and_says_the_full_report_is_attached(self):
        html = self.render(2, size=100)
        self.assertNotIn("For full news", html)
        self.assertIn("The full report with tables is attached.", html)
        self.assertNotIn("This email is long", html)

    def test_a_long_email_keeps_the_first_topics_stays_under_the_limit_and_ends_with_the_pdf_pointer(self):
        html = self.render(8)
        self.assertLessEqual(len(html.encode("utf-8")), report.EMAIL_CLIP_BYTES)
        self.assertIn("BODY Topic 0", html)
        self.assertNotIn("BODY Topic 7", html)
        self.assertIn("For full news, click on the PDF attached", html)
        self.assertRegex(html, r"\d+ more analysed topics")
        self.assertNotIn("This email is long", html)                 # nothing is added at the top
        self.assertGreater(html.index("For full news"), html.index("BODY Topic 0"))

    def test_the_cost_card_and_review_card_still_fit_before_the_closing_section(self):
        from trendwatch.llm.usage import UsageMeter
        m = UsageMeter()
        m.add("cheap", 2000, 500)
        usage = m.summary({"cheap": {"input": 0.10, "output": 0.50}})
        html = self.render(8, usage=usage)
        self.assertIn("AI usage of this run", html)
        self.assertLess(html.index("AI usage of this run"), html.index("For full news"))
        self.assertLessEqual(len(html.encode("utf-8")), report.EMAIL_CLIP_BYTES)

    def test_the_first_topic_is_always_shown_even_when_it_alone_is_too_big(self):
        html = self.render(3, size=120000)
        self.assertIn("BODY Topic 0", html)
        self.assertNotIn("BODY Topic 1", html)
        self.assertIn("2 more analysed topics", html)


if __name__ == "__main__":
    unittest.main()
