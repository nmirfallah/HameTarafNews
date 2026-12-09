import asyncio
import json
import os
import tempfile
import unittest

from trendwatch.kb.mcp_server import TOOL_NAMES, Tools, build_server
from trendwatch.kb.store import KBStore

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


def make_data(root):
    kb = KBStore(root)
    iran, _ = kb.upsert_entity("state", "Iran", aliases=["Islamic Republic of Iran"])
    qatar, _ = kb.upsert_entity("state", "Qatar")
    tas, _ = kb.upsert_entity("outlet", "Tasnim News Agency")
    pho, _ = kb.upsert_entity("outlet", "Phoenix Daily")
    bbc, _ = kb.upsert_entity("outlet", "BBC News")
    kb.add_claim(tas["id"], "state_linked", iran["id"], status="reported", asserted_by="test", source_url="http://s/1")
    kb.add_claim(pho["id"], "funded_by", qatar["id"], status="alleged", asserted_by="test")
    kb.add_claim(pho["id"], "funded_by", qatar["id"], status="denied", asserted_by="Phoenix Daily")
    kb.set_observation(tas["id"], "talks", "Talks", "2026-12-01", {"f1": 3})
    kb.save()
    topic = {"rank": 1, "topic": "Nuclear talks collapse", "slug": "talks", "summary": "Talks failed.", "n_items": 20,
             "divide": {"verdict": "strong", "shares": {"f1": 0.7, "f2": 0.3}},
             "framings": {"framings": [{"id": "f1", "label": "US blames Iran", "description": "d1"},
                                       {"id": "f2", "label": "Iran blames US", "description": "d2"}]},
             "narratives": {"common": "Talks collapsed.", "groups": [{"group": "Iranian media", "outlets": ["Tasnim"],
                                                                      "distinct": "Blames the US."}],
                            "conflicts": ["Who left first."], "citations": {"total": 2, "supported": 2}},
             "rows": {"outlets": [{"n": 12, "name": "Tasnim News Agency", "label": "mostly f2",
                                   "reference": "leaning: right (AI estimate)",
                                   "evidence": [{"framing": "f2", "quote": "Washington walked away", "url": "http://x"}]},
                                  {"n": 11, "name": "BBC News", "label": "mostly f1", "reference": "", "evidence": []}]}}
    os.makedirs(os.path.join(root, "reports"), exist_ok=True)
    with open(os.path.join(root, "reports", "2026-12-01.json"), "w", encoding="utf-8") as f:
        json.dump([topic], f)
    return {"iran": iran, "tas": tas}


class ToolsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        make_data(self.root)
        self.t = Tools(self.root)

    def test_stats_and_search(self):
        self.assertEqual(self.t.kb_stats()["entities"]["outlet"], 3)
        found = self.t.search_entities("islamic republic")
        self.assertEqual([r["name"] for r in found["rows"]], ["Iran"])
        self.assertEqual(self.t.search_entities("news", type="state")["total"], 0)

    def test_tied_to_finds_outlets_with_their_path_and_status_and_skips_denied_or_alleged_links(self):
        rows = self.t.tied_to("Iran")["rows"]
        self.assertEqual([r["name"] for r in rows], ["Tasnim News Agency"])
        self.assertEqual(rows[0]["path"], ["Tasnim News Agency state_linked Iran [reported]"])
        self.assertEqual(self.t.tied_to("Qatar")["total"], 0)                      # alleged is not followed by default
        loose = self.t.tied_to("Qatar", include=["documented", "reported", "alleged"])
        self.assertEqual([r["name"] for r in loose["rows"]], ["Phoenix Daily"])
        self.assertEqual(loose["rows"][0]["weakest_status"], "alleged")

    def test_profile_claims_disputes_and_connections(self):
        p = self.t.entity_profile("Phoenix Daily")
        self.assertEqual({c["status"] for c in p["claims_it_makes_or_has"]}, {"alleged", "denied"})
        self.assertEqual(len(p["disputed"]), 1)
        self.assertEqual(len(self.t.disputed_claims()["rows"]), 1)
        self.assertEqual({c["direction"] for c in self.t.claims_about("Iran")["rows"]}, {"in"})
        self.assertEqual([r["name"] for r in self.t.connections("Iran")["rows"]], ["Tasnim News Agency"])
        self.assertEqual(self.t.entity_profile("Tasnim")["seen_in_reports"]["items"], 3)

    def test_unknown_entities_and_bad_arguments_give_a_readable_error(self):
        with self.assertRaisesRegex(ValueError, "search_entities"):
            self.t.tied_to("Nowhere")
        with self.assertRaises(ValueError):
            self.t.claims_about("Iran", direction="sideways")
        with self.assertRaises(ValueError):
            self.t.tied_to("Iran", include=["denied"])

    def test_sql_is_read_only(self):
        out = self.t.sql("select status, count(*) n from claims group by 1 order by 1")
        self.assertEqual(out["columns"], ["status", "n"])
        for bad in ("delete from claims", "select 1; drop table claims", "pragma table_info(claims)"):
            with self.assertRaises(ValueError):
                self.t.sql(bad)
        self.assertEqual(self.t.kb_stats()["claims_by_status"]["alleged"], 1)      # nothing was changed

    def test_topics_come_from_the_newest_report_and_outlets_carry_their_kb_ties(self):
        listing = self.t.list_topics()
        self.assertEqual((listing["day"], listing["topics"][0]["slug"], listing["topics"][0]["divide_verdict"]),
                         ("2026-12-01", "talks", "strong"))
        for query in ("talks", "nuclear", "Nuclear Talks Collapse"):
            self.assertEqual(self.t.get_topic(query)["slug"], "talks")
        topic = self.t.get_topic("talks")
        self.assertEqual([f["share"] for f in topic["framings"]], [0.7, 0.3])
        self.assertEqual(topic["citation_check"]["supported"], 2)
        tas, bbc = topic["outlets"]
        self.assertEqual(tas["kb_ties"][0]["predicate"], "state_linked")
        self.assertEqual(tas["kb_ties"][0]["status"], "reported")
        self.assertEqual(tas["evidence"], [{"framing": "f2", "quote": "Washington walked away"}])
        self.assertEqual(bbc["kb_ties"], [])
        with self.assertRaisesRegex(ValueError, "Nuclear talks collapse"):
            self.t.get_topic("weather")
        with self.assertRaisesRegex(ValueError, "No saved report for 2020-01-01"):
            self.t.list_topics("2020-01-01")

    def test_no_reports_or_kb_yet(self):
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaisesRegex(ValueError, "No saved reports"):
                Tools(empty).list_topics()
            self.assertEqual(Tools(empty).kb_stats()["entities"], {})

    def test_the_tools_never_write_anything(self):
        before = {p: os.path.getmtime(p) for p in
                  (os.path.join(d, f) for d, _s, fs in os.walk(self.root) for f in fs)}
        for name, args in (("kb_stats", ()), ("tied_to", ("Iran",)), ("get_topic", ("talks",)),
                           ("entity_profile", ("Iran",)), ("list_topics", ())):
            getattr(self.t, name)(*args)
        after = {p: os.path.getmtime(p) for p in
                 (os.path.join(d, f) for d, _s, fs in os.walk(self.root) for f in fs)}
        self.assertEqual(before, after)


@unittest.skipUnless(HAVE_MCP, "the mcp package is not installed (pip install -r requirements-mcp.txt)")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        make_data(self._tmp.name)
        self.server = build_server(self._tmp.name)

    def test_every_tool_is_registered_read_only_with_a_description(self):
        tools = asyncio.run(self.server.list_tools())
        self.assertEqual(sorted(t.name for t in tools), sorted(TOOL_NAMES))
        for t in tools:
            self.assertTrue(t.description, t.name)
            self.assertTrue(t.annotations.read_only_hint, t.name)
        schema = next(t for t in tools if t.name == "tied_to").input_schema
        self.assertIn("target", schema["properties"])

    def test_a_call_returns_json_and_a_user_error_returns_its_message(self):
        result = asyncio.run(self.server.call_tool("tied_to", {"target": "Iran"}))
        text = result.content[0].text if hasattr(result, "content") else str(result)
        self.assertIn("Tasnim News Agency", text)
        with self.assertRaises(Exception) as ctx:
            asyncio.run(self.server.call_tool("tied_to", {"target": "Nowhere"}))
        self.assertIn("No entity matches", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
