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


class EmailAttachmentTests(unittest.TestCase):
    def test_the_pdf_is_a_known_attachment_kind_with_the_right_type(self):
        self.assertEqual(emailer.ATTACHMENTS["pdf"], ("application/pdf", ".pdf"))

    def test_the_shipped_settings_attach_the_pdf(self):
        self.assertEqual(emailer.load_settings(os.path.join(helpers.ROOT, "emails.yaml"))["attach"], ["pdf"])


class ClippingNoticeTests(unittest.TestCase):
    def test_a_short_email_has_no_notice_but_a_long_one_says_it_may_be_cut_off_at_the_top(self):
        short = report.render_email_html("d", [], (), None)
        self.assertNotIn("This email is long", short)
        also = [{"rank": i, "topic": "T" * 60, "summary": "", "platforms": [], "n_signals": 3, "n_outlets": 2,
                 "signals": [{"name": "H" * 80, "url": "https://example.com/" + "x" * 60}] * 3} for i in range(400)]
        long = report.render_email_html("d", [], also, None)
        self.assertGreater(len(long.encode("utf-8")), report.EMAIL_CLIP_BYTES)
        self.assertIn("This email is long", long)
        self.assertIn("View entire message", long)
        self.assertLess(long.index("This email is long"), long.index("Trending now"))

    def test_the_cost_is_shown_near_the_top(self):
        from trendwatch.llm.usage import UsageMeter
        m = UsageMeter()
        m.add("cheap", 2000, 500)
        s = m.summary({"cheap": {"input": 0.10, "output": 0.50}})
        html = report.render_email_html("d", [], (), None, usage=s)
        self.assertIn("AI cost of this run: $0.000", html.replace("$0.00045", "$0.000"))
        self.assertLess(html.index("AI cost of this run"), html.index("Trending now"))


if __name__ == "__main__":
    unittest.main()
