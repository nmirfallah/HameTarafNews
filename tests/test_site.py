import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

import helpers  # noqa: F401  (puts the project on the path)
from trendwatch import site

PAGE = "<!doctype html><html><head><title>r</title></head><body><main><h1>Report</h1></main></body></html>"


def topic(title, rank, summary="A summary.", verdict="strong"):
    return {"topic": title, "rank": rank, "summary": summary, "divide": {"verdict": verdict}}


class SiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = os.path.join(self.tmp.name, "data")
        self.out = os.path.join(self.tmp.name, "site")
        os.makedirs(os.path.join(self.data, "reports"))

    def report(self, stem, topics=None, html=PAGE, raw_json=None):
        folder = os.path.join(self.data, "reports")
        with open(os.path.join(folder, stem + ".html"), "w", encoding="utf-8") as f:
            f.write(html)
        if raw_json is not None or topics is not None:
            with open(os.path.join(folder, stem + ".json"), "w", encoding="utf-8") as f:
                f.write(raw_json if raw_json is not None else json.dumps(topics))

    def read(self, *parts):
        with open(os.path.join(self.out, *parts), encoding="utf-8") as f:
            return f.read()

    def test_the_site_has_a_home_page_archive_about_page_feed_and_the_reports(self):
        self.report("2026-12-08", [topic("Older story", 1)])
        self.report("2026-12-09", [topic("Second story", 2), topic("First story", 1)])
        info = site.build(self.data, self.out, {})
        self.assertEqual((info["reports"], info["latest"]), (2, "2026-12-09"))
        for name in ("index.html", "archive.html", "about.html", "check-email.html", "feed.xml", ".nojekyll",
                     "reports/2026-12-08.html", "reports/2026-12-09.html"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)
        home = self.read("index.html")
        self.assertLess(home.index("First story"), home.index("Second story"))      # topics in rank order
        self.assertIn("reports/2026-12-09.html", home)
        self.assertIn("Earlier reports", home)
        self.assertIn("2026-12-08", self.read("archive.html"))

    def test_report_pages_get_a_link_bar_back_to_the_site_and_nothing_else_changes(self):
        self.report("2026-12-09", [topic("T", 1)])
        site.build(self.data, self.out, {})
        page = self.read("reports", "2026-12-09.html")
        self.assertIn("<body><div class='bar'>", page)
        self.assertIn("../index.html", page)
        self.assertIn("<main><h1>Report</h1></main>", page)

    def test_text_from_the_reports_is_escaped_on_the_site_pages(self):
        self.report("2026-12-09", [topic("<script>alert(1)</script> & co", 1, summary="<img src=x onerror=1>")])
        site.build(self.data, self.out, {})
        for name in ("index.html", "archive.html"):
            page = self.read(name)
            self.assertNotIn("<script>alert", page)
            self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; co", self.read("index.html"))

    def test_the_signup_form_appears_only_when_a_sign_up_address_is_set(self):
        self.report("2026-12-09", [topic("T", 1)])
        site.build(self.data, self.out, {})
        self.assertNotIn("<form", self.read("index.html"))
        self.assertIn("not open yet", self.read("index.html"))
        site.build(self.data, self.out, {"site": {"subscribe_url": "https://signup.example.org/subscribe"}})
        home = self.read("index.html")
        self.assertIn("<form class='sub' id='subscribe' method='post' action='https://signup.example.org/subscribe'", home)
        self.assertIn("name='email'", home)
        self.assertIn("name='website'", home)                                           # the spam trap field
        self.assertIn("unsubscribe", home.lower())

    def test_the_unsubscribe_page_posts_to_the_same_service_and_every_page_links_to_it(self):
        self.report("2026-12-09", [topic("T", 1)])
        site.build(self.data, self.out, {"site": {"subscribe_url": "https://signup.example.org/subscribe"}})
        page = self.read("unsubscribe.html")
        self.assertIn("action='https://signup.example.org/unsubscribe-request'", page)
        self.assertIn("name='email'", page)
        self.assertIn("name='website'", page)
        self.assertIn("unsubscribe.html", self.read("index.html"))
        self.assertIn("../unsubscribe.html", self.read("reports", "2026-12-09.html"))
        self.assertIn("If that address is subscribed", self.read("unsubscribe-sent.html"))

    def test_without_a_sign_up_service_the_unsubscribe_page_has_no_form(self):
        site.build(self.data, self.out, {})
        self.assertNotIn("<form", self.read("unsubscribe.html"))

    def test_a_subject_report_is_listed_after_the_daily_one_and_labelled(self):
        self.report("2026-11-06-iran", [topic("Iran story", 1)])
        self.report("2026-11-06", [topic("Daily story", 1)])
        site.build(self.data, self.out, {})
        archive = self.read("archive.html")
        self.assertLess(archive.index("Daily story"), archive.index("Iran story"))
        self.assertIn("2026-11-06 · iran", archive)

    def test_only_reports_since_the_set_date_are_published(self):
        self.report("2026-11-06", [topic("Old", 1)])
        self.report("2026-12-09", [topic("New", 1)])
        info = site.build(self.data, self.out, {"site": {"since": "2026-12-01"}})
        self.assertEqual(info["reports"], 1)
        self.assertFalse(os.path.exists(os.path.join(self.out, "reports", "2026-11-06.html")))

    def test_email_copies_and_other_files_are_not_published(self):
        self.report("2026-12-09", [topic("T", 1)])
        folder = os.path.join(self.data, "reports")
        for name in ("2026-12-09.email.html", "2026-12-09.md", "notes.html"):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write("x")
        site.build(self.data, self.out, {})
        self.assertEqual(os.listdir(os.path.join(self.out, "reports")), ["2026-12-09.html"])

    def test_a_missing_or_broken_json_file_still_publishes_the_report(self):
        self.report("2026-12-08")                                  # no json at all
        self.report("2026-12-09", raw_json="{not json")
        info = site.build(self.data, self.out, {})
        self.assertEqual(info["reports"], 2)
        self.assertIn("reports/2026-12-09.html", self.read("index.html"))

    def test_an_empty_site_still_builds(self):
        info = site.build(self.data, self.out, {})
        self.assertEqual((info["reports"], info["latest"]), (0, None))
        self.assertIn("first report will appear", self.read("index.html"))

    def test_the_feed_is_valid_xml_with_absolute_links(self):
        self.report("2026-12-09", [topic("A & B", 1)])
        site.build(self.data, self.out, {"site": {"url": "https://example.org/news"}})
        root = ET.fromstring(self.read("feed.xml"))
        link = root.find("./channel/item/link").text
        self.assertEqual(link, "https://example.org/news/reports/2026-12-09.html")
        self.assertIn("A & B", root.find("./channel/item/description").text)

    def test_the_build_replaces_an_older_site_completely(self):
        self.report("2026-12-09", [topic("T", 1)])
        site.build(self.data, self.out, {})
        stale = os.path.join(self.out, "reports", "gone.html")
        with open(stale, "w") as f:
            f.write("x")
        site.build(self.data, self.out, {})
        self.assertFalse(os.path.exists(stale))


if __name__ == "__main__":
    unittest.main()
