import json
import os
import tempfile
import unittest
from unittest import mock

import helpers
from trendwatch.kb import KBStore, extract, research
from trendwatch.kb import cli as kb_cli

PAGE = ("Press TV is an Iranian state-funded news network owned by the Islamic Republic of Iran Broadcasting. "
        "It broadcasts in English from Tehran.")
QUOTE = "Press TV is an Iranian state-funded news network owned by the Islamic Republic of Iran Broadcasting"


class FakeResponse:
    def __init__(self, data, status=200, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}

    def json(self):
        return self._data


def wikipedia(pages):
    """A fake requests.get: `pages` maps a title to its intro text; the search finds titles containing the query."""
    def get(url, params=None, headers=None, timeout=None):
        if params.get("list") == "search":
            q = params["srsearch"].strip('"').lower()
            return FakeResponse({"query": {"search": [{"title": t} for t in pages if q in t.lower()]}})
        title = params["titles"]
        return FakeResponse({"query": {"pages": {"1": {"title": title, "extract": pages.get(title, "")}}}})
    return get


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = os.path.join(self._tmp.name, "data")
        self.kb = KBStore(self.data)
        self.kb.upsert_entity("outlet", "Press TV")
        self.kb.save()
        patcher = mock.patch.object(research, "PAUSE", 0)
        patcher.start()
        self.addCleanup(patcher.stop)


class IntroTests(Case):
    def test_the_page_about_the_outlet_is_read_and_a_page_about_something_else_is_not(self):
        with mock.patch("requests.get", wikipedia({"Press TV": PAGE, "Meet the Press": "Meet the Press is a US show hosted weekly on Sunday morning."})):
            title, url, text = research.intro("Press TV")
            self.assertEqual((title, url), ("Press TV", "https://en.wikipedia.org/wiki/Press_TV"))
            self.assertIn("state-funded", text)
            self.assertIsNone(research.intro("The Press"))               # only 'Meet the Press' matches the search
            self.assertIsNone(research.intro("Unknown Outlet"))

    def test_a_rate_limit_waits_and_retries_then_gives_up_clearly_instead_of_saying_no_page(self):
        calls = []

        def busy(url, params=None, headers=None, timeout=None):
            calls.append(1)
            return FakeResponse({}, 429, {"Retry-After": "0"})
        with mock.patch("requests.get", busy), mock.patch("time.sleep"):
            with self.assertRaises(research.LookupFailed):
                research.intro("Press TV")
        self.assertEqual(len(calls), 3)


class CandidateTests(Case):
    def test_covered_outlets_without_a_tie_come_first_and_known_or_recent_ones_are_skipped(self):
        tv = self.kb.find_exact("Press TV")[0]["id"]
        iran, _ = self.kb.upsert_entity("state", "Iran")
        self.kb.add_claim(tv, "state_linked", iran["id"], status="reported", asserted_by="x")
        self.kb.upsert_entity("outlet", "Tasnim")
        self.kb.save()
        os.makedirs(os.path.join(self.data, "reports"))
        topic = {"rows": {"outlets": [{"name": "Tasnim", "n": 5}, {"name": "Press TV", "n": 9}, {"name": "BBC", "n": 7}]}}
        with open(os.path.join(self.data, "reports", "2026-12-01.json"), "w", encoding="utf-8") as f:
            json.dump([topic], f)
        cfg = {"news_sites": [{"name": "Fars", "site": "farsnews.ir"}], "news_feeds": []}
        names = research.candidates(self.kb, cfg, self.data, limit=10, today=__import__("datetime").date(2026, 12, 10))
        self.assertEqual(names, ["Fars", "BBC", "Tasnim"])                # Press TV already has a tie
        research._save(self.data, {"BBC": "2026-12-05"})
        names = research.candidates(self.kb, cfg, self.data, limit=10, today=__import__("datetime").date(2026, 12, 10))
        self.assertEqual(names, ["Fars", "Tasnim"])                       # BBC was looked up five days ago
        later = research.candidates(self.kb, cfg, self.data, limit=1, today=__import__("datetime").date(2027, 6, 1))
        self.assertEqual(later, ["Fars"])


class RunTests(Case):
    def raw(self):
        return {"i": 0, "subject": "Press TV", "subject_type": "outlet", "predicate": "state_linked",
                "object": "Islamic Republic of Iran Broadcasting", "object_type": "state_broadcaster_placeholder",
                "status": "reported", "quote": QUOTE}

    def test_a_tie_stated_on_the_page_becomes_a_proposal_sourced_to_wikipedia(self):
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: [self.raw()])
        with mock.patch("requests.get", wikipedia({"Press TV": PAGE})):
            added, report = research.run(llm, self.kb, {}, self.data, ["Press TV", "Nobody"], "2026-12-10")
        self.assertEqual(added, 1)
        self.assertEqual(report, [("Press TV", "Press TV", ""), ("Nobody", None, "no page")])
        p = extract.load(self.data)[0]
        self.assertEqual((p["asserted_by"], p["source_url"], p["status"]), ("Wikipedia", "https://en.wikipedia.org/wiki/Press_TV", "reported"))
        self.assertEqual(p["quote"], QUOTE)
        self.assertEqual(research._load(self.data), {"Nobody": "2026-12-10", "Press TV": "2026-12-10"})

    def test_a_failed_lookup_is_not_remembered_so_it_is_retried_and_an_invented_quote_is_dropped(self):
        with mock.patch("requests.get", lambda *a, **k: FakeResponse({}, 500)):
            added, report = research.run(helpers.ScriptedLLM(handler=lambda p, t: []), self.kb, {}, self.data,
                                         ["Press TV"], "2026-12-10")
        self.assertEqual((added, report), (0, [("Press TV", None, "failed")]))
        self.assertEqual(research._load(self.data), {})
        bad = dict(self.raw(), quote="Press TV is owned by the government of Qatar and funded by it")
        with mock.patch("requests.get", wikipedia({"Press TV": PAGE})):
            added, _ = research.run(helpers.ScriptedLLM(handler=lambda p, t: [bad]), self.kb, {}, self.data,
                                    ["Press TV"], "2026-12-10")
        self.assertEqual(added, 0)


REAL_PAGE = ("Press TV (stylised as PRESSTV) is an Iranian state-owned news media organisation, owned by Islamic "
             "Republic of Iran Broadcasting (IRIB), that broadcasts in English and Spanish.")
REAL_REPLY = [
    {"i": "0", "subject": "Press TV", "subject_type": "outlet", "predicate": "owned_by",
     "object": "Islamic Republic of Iran Broadcasting (IRIB)", "object_type": "institution", "status": "reported",
     "quote": "owned by Islamic Republic of Iran Broadcasting (IRIB)"},
    {"i": "0", "subject": "Press TV", "subject_type": "outlet", "predicate": "state_linked", "object": "Iran",
     "object_type": "state", "status": "reported",
     "quote": "Press TV (stylised as PRESSTV) is an Iranian state-owned news media organisation"}]


class PageAboutTheOutletTests(Case):
    def test_the_replies_the_model_really_gave_for_press_tv_are_accepted(self):
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: REAL_REPLY)
        with mock.patch("requests.get", wikipedia({"Press TV": REAL_PAGE})):
            added, _ = research.run(llm, self.kb, {}, self.data, ["Press TV"], "2026-12-10")
        self.assertEqual(added, 2)
        rows = extract.load(self.data)
        self.assertEqual({(p["predicate"], p["object"]) for p in rows},
                         {("owned_by", "Islamic Republic of Iran Broadcasting (IRIB)"), ("state_linked", "Iran")})
        self.assertTrue(all(p["asserted_by"] == "Wikipedia" for p in rows))

    def test_a_quote_about_someone_else_still_needs_both_parties_in_it(self):
        other = dict(REAL_REPLY[0], subject="Radio Farda")             # the page is about Press TV, not Radio Farda
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: [other])
        with mock.patch("requests.get", wikipedia({"Press TV": REAL_PAGE})):
            added, _ = research.run(llm, self.kb, {}, self.data, ["Press TV"], "2026-12-10")
        self.assertEqual(added, 0)


class ShowRepliesTests(Case):
    def test_the_replies_are_kept_only_when_asked_for(self):
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: "[]")
        with mock.patch("requests.get", wikipedia({"Press TV": PAGE})):
            quiet, loud = {}, {"debug": True}
            research.run(llm, self.kb, {}, self.data, ["Press TV"], "2026-12-10", quiet)
            research.run(llm, self.kb, {}, self.data, ["Press TV"], "2026-12-10", loud)
        self.assertNotIn("replies", quiet)
        self.assertEqual(loud["replies"], ["[]"])


class UnreadableTests(Case):
    def test_outlets_whose_ai_reply_could_not_be_read_are_not_remembered_so_they_are_tried_again(self):
        filler = "is a news organisation that publishes reports and analysis every day of the week."
        pages = {"Press TV": PAGE, "Aaa Daily": "Aaa Daily " + filler, "Bbb Daily": "Bbb Daily " + filler,
                 "Tasnim": "Tasnim is a news agency in Iran associated with the Revolutionary Guard Corps."}
        # the outlets are read three to a call: Press TV shares a call with the two fillers, Tasnim has its own
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: '[{"i": 0, "subject": "x' if "Press TV" in prompt
                                  else "no ties here")
        names = ["Press TV", "Aaa Daily", "Bbb Daily", "Tasnim"]
        with mock.patch("requests.get", wikipedia(pages)), mock.patch.object(extract, "log"):
            added, report = research.run(llm, self.kb, {}, self.data, names, "2026-12-10")
        self.assertEqual(added, 0)
        self.assertEqual(research._load(self.data), {"Tasnim": "2026-12-10"})
        self.assertEqual([(n, why) for n, _t, why in report],
                         [("Press TV", "failed"), ("Aaa Daily", "failed"), ("Bbb Daily", "failed"), ("Tasnim", "")])


class CliTests(Case):
    def test_the_dry_run_reads_pages_without_an_ai_call_and_saves_nothing(self):
        with mock.patch("requests.get", wikipedia({"Press TV": PAGE})):
            out = kb_cli.execute(["--data-dir", self.data, "research", "--dry-run", "--outlet", "Press TV",
                                  "--outlet", "Nobody"])
        self.assertIn("Press TV: Press TV: Press TV is an Iranian state-funded", out)
        self.assertIn("Nobody: no matching page", out)
        self.assertFalse(os.path.exists(research._path(self.data)))
        self.assertEqual(extract.load(self.data), [])


if __name__ == "__main__":
    unittest.main()
