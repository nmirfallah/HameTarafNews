import unittest

from helpers import ScriptedLLM, cfg, item
from trendwatch import citations, report
from trendwatch.narratives import build


def art(i, outlet, group, text):
    return item(i, "article", outlet, text, group=group, url=f"http://x/{i}")


ITEMS = [art(0, "Reuters", "US media", "Talks collapsed on Monday after two days of negotiation"),
         art(1, "AP", "US media", "Officials said the talks collapsed over sanctions relief"),
         art(2, "Tasnim", "Iranian media", "Tehran blamed Washington for the failure of the talks"),
         art(3, "Fars", "Iranian media", "Iran says the United States walked away from negotiations")]

WRITER = {"common": "Talks collapsed on Monday. Sanctions were the sticking point. Both sides will meet again in May.",
          "common_item_ids": [0, 1],
          "groups": [{"group": "Iranian media", "distinct": "Tehran blames Washington for the failure.",
                      "item_ids": [2]}],
          "conflicts": ["US media says Iran left; Iranian media says the US walked away."]}


def verdict(s, v, ids=(), evidence=""):
    return {"s": s, "verdict": v, "item_ids": list(ids), "evidence": evidence}


class SplitTests(unittest.TestCase):
    def test_sentences_are_split_but_abbreviations_and_decimals_are_not(self):
        self.assertEqual(citations.split_sentences("The U.S. said Mr. Smith left. He denied it! Was it true?"),
                         ["The U.S. said Mr. Smith left.", "He denied it!", "Was it true?"])
        self.assertEqual(citations.split_sentences("Prices rose 3.5% on Monday. Said J. Smith."),
                         ["Prices rose 3.5% on Monday.", "Said J. Smith."])
        self.assertEqual(citations.split_sentences(""), [])
        self.assertEqual(citations.split_sentences("No full stop"), ["No full stop"])


class JudgeTests(unittest.TestCase):
    refs = ITEMS

    def test_a_supported_answer_needs_a_quote_that_is_really_in_a_cited_article(self):
        ok = verdict(0, "supported", [0], "Talks collapsed on Monday")
        self.assertEqual(citations.judge(ok, self.refs), ("supported", [0]))
        self.assertEqual(citations.judge(verdict(0, "supported", [0], "Talks resumed on Friday"), self.refs)[0],
                         "unchecked")                                          # invented quote
        self.assertEqual(citations.judge(verdict(0, "supported", [2], "Talks collapsed on Monday"), self.refs)[0],
                         "unchecked")                                          # quote is in a different article
        self.assertEqual(citations.judge(verdict(0, "supported", [0], ""), self.refs)[0], "unchecked")
        self.assertEqual(citations.judge(verdict(0, "supported", [], "Talks collapsed"), self.refs)[0], "unchecked")

    def test_quotes_ignore_case_and_punctuation_and_partial_counts_like_supported(self):
        self.assertEqual(citations.judge(verdict(0, "partial", [1], "the TALKS collapsed, over sanctions!"),
                                         self.refs), ("partial", [1]))

    def test_unsupported_needs_no_quote_and_junk_is_unchecked(self):
        self.assertEqual(citations.judge(verdict(0, "unsupported"), self.refs), ("unsupported", []))
        self.assertEqual(citations.judge(None, self.refs)[0], "unchecked")
        self.assertEqual(citations.judge({"verdict": "maybe"}, self.refs)[0], "unchecked")
        self.assertEqual(citations.judge(verdict(0, "supported", [99], "Talks collapsed"), self.refs)[0], "unchecked")


class AnnotateTests(unittest.TestCase):
    def narrative(self):
        return {"common": WRITER["common"], "common_links": [],
                "groups": [{"group": "Iranian media", "distinct": WRITER["groups"][0]["distinct"], "links": []}],
                "conflicts": list(WRITER["conflicts"])}

    def answers(self):
        return [verdict(0, "supported", [0], "Talks collapsed on Monday"),
                verdict(1, "supported", [1], "talks collapsed over sanctions relief"),
                verdict(2, "unsupported"),
                verdict(3, "supported", [2], "Tehran blamed Washington"),
                verdict(4, "partial", [2, 1], "walked away")]          # quote is not in 2 or 1: becomes unchecked

    def test_each_sentence_gets_a_verdict_and_links_and_the_numbers_add_up(self):
        nar = self.narrative()
        llm = ScriptedLLM([self.answers()])
        citations.annotate(llm, nar, ITEMS, "<item i=\"0\">x</item>")
        self.assertEqual([s["verdict"] for s in nar["common_sentences"]], ["supported", "supported", "unsupported"])
        self.assertEqual(nar["common_sentences"][0]["links"], [{"outlet": "Reuters", "url": "http://x/0"}])
        self.assertEqual(nar["common_sentences"][2]["links"], [])
        self.assertEqual(nar["groups"][0]["sentences"][0]["verdict"], "supported")
        self.assertEqual(nar["conflict_checks"][0]["verdict"], "unchecked")
        self.assertEqual(nar["citations"], {"total": 5, "supported": 3, "partial": 0, "unsupported": 1,
                                            "unchecked": 1})
        self.assertEqual(llm.calls[0]["tier"], "fast")
        self.assertIn("TASK:verify_citations", llm.calls[0]["prompt"])
        self.assertIn("Sanctions were the sticking point.", llm.calls[0]["prompt"])

    def test_a_failed_check_marks_everything_unchecked_and_never_raises(self):
        nar = self.narrative()
        citations.annotate(ScriptedLLM([RuntimeError("down")]), nar, ITEMS, "")
        self.assertEqual(nar["citations"]["unchecked"], 5)
        self.assertEqual(nar["citations"]["supported"], 0)

    def test_nothing_to_check_makes_no_call(self):
        llm = ScriptedLLM([])
        nar = {"common": "", "groups": [], "conflicts": []}
        citations.annotate(llm, nar, ITEMS, "")
        self.assertEqual(llm.calls, [])
        self.assertNotIn("citations", nar)

    def test_the_summary_line(self):
        self.assertEqual(citations.summary_line(None), "")
        line = citations.summary_line({"total": 5, "supported": 3, "partial": 1, "unsupported": 1, "unchecked": 0})
        self.assertIn("3 of 5", line)
        self.assertIn("2 flagged", line)
        self.assertNotIn("could not", line)


class BuildTests(unittest.TestCase):
    def test_build_runs_the_check_after_the_writer_and_can_switch_it_off(self):
        llm = ScriptedLLM([WRITER, [verdict(0, "supported", [0], "Talks collapsed on Monday")]])
        out = build(llm, "T", ITEMS, cfg())
        self.assertEqual(llm.tasks(), ["group_narratives", "verify_citations"])
        self.assertEqual(out["citations"]["total"], 5)
        self.assertEqual(out["common_sentences"][0]["verdict"], "supported")
        off = ScriptedLLM([WRITER])
        out = build(off, "T", ITEMS, cfg(narratives={"check_citations": False}))
        self.assertEqual(off.tasks(), ["group_narratives"])
        self.assertNotIn("citations", out)


class RenderTests(unittest.TestCase):
    def result(self):
        llm = ScriptedLLM([WRITER, [verdict(0, "supported", [0], "Talks collapsed on Monday"),
                                    verdict(1, "supported", [1], "talks collapsed over sanctions relief"),
                                    verdict(2, "unsupported"),
                                    verdict(3, "partial", [2], "Tehran blamed Washington"),
                                    verdict(4, "unsupported")]])
        nar = build(llm, "T", ITEMS, cfg())
        return {"rank": 1, "topic": "Talks", "slug": "talks", "summary": "s", "n_items": 4, "platforms": ["news"],
                "n_signals": 1, "n_outlets": 3, "trend_score": 1.0, "narratives": nar}

    def test_all_three_formats_show_sources_per_sentence_and_flag_the_unsupported_ones(self):
        res = self.result()
        md = report.render_topic(res)
        self.assertIn("Talks collapsed on Monday. [[Reuters](http://x/0)]", md)
        self.assertIn("Both sides will meet again in May. " + report.FLAG + " not supported", md)
        self.assertIn(report.FLAG + " only partly supported", md)
        self.assertIn("Citation check: 2 of 5 sentences", md)
        self.assertNotIn("Sources:", md)                      # the per-sentence links replace the paragraph line
        html = report._topic_html(res)
        self.assertIn('href="http://x/0"', html)
        self.assertIn(report.FLAG + " not supported", html)
        self.assertIn("Citation check: 2 of 5", html)
        email = report._topic_email(res)
        self.assertIn('href="http://x/1"', email)
        self.assertIn(report.FLAG + " not supported by the articles", email)      # the flagged conflict
        self.assertIn("Citation check: 2 of 5", email)

    def test_without_a_check_the_reports_look_as_before(self):
        llm = ScriptedLLM([WRITER])
        res = {"rank": 1, "topic": "Talks", "slug": "talks", "summary": "s", "n_items": 4, "platforms": ["news"],
               "n_signals": 1, "n_outlets": 3, "trend_score": 1.0,
               "narratives": build(llm, "T", ITEMS, cfg(narratives={"check_citations": False}))}
        md = report.render_topic(res)
        self.assertNotIn(report.FLAG, md)
        self.assertNotIn("Citation check", md)
        self.assertIn("Sources: [Reuters](http://x/0)", md)


if __name__ == "__main__":
    unittest.main()
