import json
import os
import tempfile
import unittest

import helpers
from trendwatch.kb import KBStore, extract, obsidian
from trendwatch.kb import cli as kb_cli
from trendwatch.models import Item

TEXT = "Iran International, a London-based channel, is funded by Saudi Arabia, according to a leaked memo."
QUOTE = "Iran International, a London-based channel, is funded by Saudi Arabia"


def good(**kw):
    return {"i": 0, "subject": "Iran International", "subject_type": "outlet", "predicate": "funded_by",
            "object": "Saudi Arabia", "object_type": "state", "status": "alleged", "quote": QUOTE, **kw}


def article(text=TEXT, outlet="The Example", url="https://example.com/a"):
    return Item(id=url, kind="article", platform="news", outlet=outlet, text=text, url=url, created_at="2026-12-07T08:00:00Z")


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = os.path.join(self._tmp.name, "data")
        self.kb = KBStore(self.data)
        self.kb.upsert_entity("outlet", "Iran International", aliases=["IranIntl"])
        self.kb.save()
        self.cfg = {"extraction": {"enabled": True}}

    def llm(self, reply):
        return helpers.ScriptedLLM(handler=lambda prompt, tier: reply)


class CheckTests(Case):
    def test_a_quote_found_in_the_article_with_both_parties_named_is_kept(self):
        p = extract.check(self.kb, article(), good())
        self.assertEqual((p["asserted_by"], p["source_url"], p["published"], p["status"]),
                         ("The Example", "https://example.com/a", "2026-12-07", "alleged"))

    def test_a_quote_that_is_not_in_the_article_is_dropped(self):
        self.assertIsNone(extract.check(self.kb, article(), good(quote="Iran International is owned by Saudi Arabia")))

    def test_both_parties_must_be_named_in_the_quote(self):
        text = "The channel is funded by a Gulf kingdom, a leaked memo says."
        raw = good(quote="The channel is funded by a Gulf kingdom, a leaked memo says.")
        self.assertIsNone(extract.check(self.kb, article(text), raw))

    def test_an_alias_in_the_quote_counts_as_naming_the_entity(self):
        text = "IranIntl is funded by Saudi Arabia, a memo claims."
        self.assertIsNotNone(extract.check(self.kb, article(text), good(quote=text)))

    def test_unknown_predicates_and_statuses_are_dropped_and_documented_is_never_allowed(self):
        for bad in ({"predicate": "likes"}, {"status": "documented"}, {"predicate": "leaning"}):
            self.assertIsNone(extract.check(self.kb, article(), good(**bad)))

    def test_a_reply_that_is_not_an_object_is_ignored(self):
        self.assertIsNone(extract.check(self.kb, article(), "oops"))


class ProposeTests(Case):
    def test_proposals_are_stored_once_and_the_pipeline_prompt_marks_the_text_as_data(self):
        llm = self.llm([good()])
        n = extract.run(llm, [article()], self.kb, self.data, self.cfg, "2026-12-07")
        again = extract.run(llm, [article()], self.kb, self.data, self.cfg, "2026-12-07")
        self.assertEqual((n, again), (1, 0))
        self.assertEqual(len(extract.load(self.data)), 1)
        self.assertEqual(llm.tasks()[0], "extract_claims")

    def test_a_failing_model_call_proposes_nothing_and_does_not_raise(self):
        llm = helpers.ScriptedLLM(handler=lambda p, t: RuntimeError("down"))
        self.assertEqual(extract.run(llm, [article()], self.kb, self.data, self.cfg, "d"), 0)

    def test_only_articles_are_read(self):
        post = Item(id="x", kind="post", platform="bluesky", outlet="@a", text=TEXT)
        llm = self.llm([good()])
        self.assertEqual(extract.run(llm, [post], self.kb, self.data, self.cfg, "d"), 0)
        self.assertEqual(llm.calls, [])

    def test_the_review_queue_has_a_limit(self):
        self.cfg["extraction"]["max_pending"] = 0
        self.assertEqual(extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "d"), 0)


class FocusTests(Case):
    def test_by_default_only_ties_behind_an_outlet_are_proposed_not_employment_or_company_gossip(self):
        text = ("Nvidia chief executive Jensen Huang spoke in Taipei. The Houthis are backed by Iran, "
                "officials said on Monday. Tesla is affiliated with Elon Musk, the report said.")
        replies = [
            {"i": 0, "subject": "Nvidia", "subject_type": "company", "predicate": "employs", "object": "Jensen Huang",
             "object_type": "person", "status": "reported", "quote": "Nvidia chief executive Jensen Huang spoke in Taipei"},
            {"i": 0, "subject": "Tesla", "subject_type": "company", "predicate": "affiliated_with", "object": "Elon Musk",
             "object_type": "person", "status": "reported", "quote": "Tesla is affiliated with Elon Musk, the report said"},
            {"i": 0, "subject": "Houthis", "subject_type": "movement", "predicate": "state_linked", "object": "Iran",
             "object_type": "state", "status": "reported", "quote": "The Houthis are backed by Iran, officials said on Monday"}]
        llm = self.llm(replies)
        found = extract.propose(llm, [article(text)], self.kb, self.cfg, "2026-12-07")
        self.assertEqual([(p["subject"], p["predicate"]) for p in found], [("Houthis", "state_linked")])
        allowed_line = llm.calls[0]["prompt"].split("Allowed predicates:")[1].splitlines()[0]
        self.assertNotIn("employs", allowed_line)
        self.assertIn("funded_by", llm.calls[0]["prompt"])

    def test_the_predicates_can_be_widened_in_the_config(self):
        text = "Nvidia chief executive Jensen Huang spoke in Taipei on Monday after the keynote."
        raw = {"i": 0, "subject": "Nvidia", "subject_type": "institution", "predicate": "employs",
               "object": "Jensen Huang", "object_type": "person", "status": "reported",
               "quote": "Nvidia chief executive Jensen Huang spoke in Taipei on Monday"}
        cfg = {"extraction": {"predicates": ["employs"]}}
        self.assertEqual(len(extract.propose(self.llm([raw]), [article(text)], self.kb, cfg, "d")), 1)
        self.assertEqual(extract.propose(self.llm([raw]), [article(text)], self.kb, self.cfg, "d"), [])


class UnreadableReplyTests(Case):
    def test_complete_objects_are_recovered_from_a_broken_list_and_prose_means_nothing_found(self):
        broken = ('[{"i": 0, "subject": "A", "predicate": "owned_by"}, {"i": 1, "quote": "He said "no" twice"}, '
                  '{"i": 2, "subject": "B"}')
        rows = extract.salvage_rows(broken)
        self.assertEqual([r["i"] for r in rows], [0, 2])
        self.assertEqual(extract.salvage_rows("None of the articles states who owns or funds anyone."), [{}])
        self.assertIsNone(extract.salvage_rows('[{"i": 0, "subject": "A", "quote": "x" y"'))

    def test_a_prose_reply_is_no_failure_and_a_hopeless_one_is_reported_for_retrying(self):
        item = article()
        failed = []
        out = extract.propose(self.llm("Nothing here states a tie."), [item], self.kb, self.cfg, "d", failed)
        self.assertEqual((out, failed), ([], []))
        out = extract.propose(self.llm('[{"i": 0, "subject": "x'), [item], self.kb, self.cfg, "d", failed)
        self.assertEqual((out, failed), ([], [item.url]))


class AdjectiveTests(Case):
    def test_a_states_adjective_names_the_state_but_only_for_states(self):
        text = "Radio Farda is an Iranian service funded by the US Congress, a report said."
        raw = dict(good(), subject="Radio Farda", object="Iran", quote="Radio Farda is an Iranian service funded by")
        self.assertIsNotNone(extract.check(self.kb, article(text), raw))
        self.assertIsNone(extract.check(self.kb, article(text), dict(raw, object_type="company")))
        self.assertIsNone(extract.check(self.kb, article(text), dict(raw, object="Iran Air", object_type="state")))


class BrokenQuoteTests(Case):
    def test_a_quote_with_unescaped_double_quotes_is_recovered_and_still_checked_against_the_text(self):
        text = 'Iran International, nicknamed "the channel", is funded by Saudi Arabia, according to a leaked memo.'
        reply = ('[{"i":0,"subject":"Iran International","subject_type":"outlet","predicate":"funded_by",'
                 '"object":"Saudi Arabia","object_type":"state","status":"alleged","quote":"Iran International, '
                 'nicknamed "the channel", is funded by Saudi Arabia"},'
                 '{"i":0,"subject":"Iran International","subject_type":"outlet","predicate":"funded_by",'
                 '"object":"Qatar","object_type":"state","status":"alleged","quote":"is funded by "Qatar" too, they say"}]')
        found = extract.propose(self.llm(reply), [article(text)], self.kb, self.cfg, "d")
        self.assertEqual([(p["object"], p["quote"]) for p in found],
                         [("Saudi Arabia", 'Iran International, nicknamed "the channel", is funded by Saudi Arabia')])

    def test_a_truncated_reply_keeps_the_objects_that_were_complete(self):
        reply = json.dumps([good()])[:-1] + ', {"i":0,"subject":"Iran Intern'
        rows = extract.salvage_rows(reply)
        self.assertEqual([r["object"] for r in rows], ["Saudi Arabia"])


class PublishedDateTests(Case):
    def test_rss_and_iso_dates_become_plain_dates_and_junk_becomes_empty(self):
        self.assertEqual(extract.to_date("Sun, 06 Dec 2026 08:15:00 GMT"), "2026-12-06")
        self.assertEqual(extract.to_date("2026-12-07T08:00:00Z"), "2026-12-07")
        self.assertEqual(extract.to_date("2026-12-07"), "2026-12-07")
        for junk in ("", None, "yesterday", "Sun, 06 De"):
            self.assertEqual(extract.to_date(junk), "")

    def test_an_article_with_an_rss_date_can_be_proposed_and_approved(self):
        item = article()
        item.created_at = "Sun, 06 Dec 2026 08:15:00 GMT"
        p = extract.check(self.kb, item, good())
        self.assertEqual(p["published"], "2026-12-06")
        rows = [dict(p, published="Sun, 06 De")]                 # a proposal saved by the earlier, broken version
        claim_ids = extract.approve(self.kb, rows, [p["id"]])
        self.assertEqual(self.kb.claims[claim_ids[0]]["published"], "")
        self.assertTrue(all("published=Sun" not in line for line in extract.inbox_lines(self.kb, rows[0])))


class StatsTests(Case):
    def test_it_counts_what_the_model_proposed_and_what_passed_the_checks(self):
        replies = [good(), good(quote="Iran International is owned by Saudi Arabia, said the memo."),
                   good(predicate="employs")]
        stats, failed = {}, []
        found = extract.propose(self.llm(replies), [article()], self.kb, self.cfg, "d", failed, stats)
        self.assertEqual((len(found), stats, failed), (1, {"proposed": 3, "passed": 1}, []))

    def test_a_reply_with_braces_but_no_claim_is_nothing_found_and_a_second_try_is_made_for_a_broken_one(self):
        self.assertEqual(extract.salvage_rows("The {Houthis} are not an outlet."), [{}])
        replies = iter(['[{"i": 0, "subject": "Iran Intern', json.dumps([good()])])
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: next(replies))
        self.assertEqual(len(extract.propose(llm, [article()], self.kb, self.cfg, "d")), 1)
        self.assertEqual(len(llm.calls), 2)
        self.assertIn("not valid JSON", llm.calls[1]["prompt"])


class RepeatTests(Case):
    def test_the_same_relation_from_several_outlets_is_one_proposal_listing_the_others(self):
        llm = self.llm([good()])
        self.cfg["extraction"]["batch_size"] = 1                  # one article per call, so each outlet is its own source
        items = [article(outlet=o, url=f"https://example.com/{o}") for o in ("BBC", "CNN", "NPR")]
        self.assertEqual(extract.run(llm, items, self.kb, self.data, self.cfg, "2026-12-07"), 1)
        rows = extract.load(self.data)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["asserted_by"], rows[0]["also_by"]), ("BBC", ["CNN", "NPR"]))
        # a later day adds one more outlet to the same waiting proposal instead of a new row
        later = [article(outlet="AFP", url="https://example.com/afp")]
        self.assertEqual(extract.run(self.llm([good()]), later, self.kb, self.data, self.cfg, "2026-12-08"), 0)
        rows = extract.load(self.data)
        self.assertEqual((len(rows), rows[0]["also_by"]), (1, ["CNN", "NPR", "AFP"]))
        self.assertIn("also stated by CNN, NPR, AFP", extract.render_note(self.kb, rows))

    def test_a_different_status_is_a_different_proposal(self):
        items = [article(outlet="BBC", url="https://example.com/1"), article(outlet="CNN", url="https://example.com/2")]
        replies = iter([[good(status="alleged")], [good(status="reported")]])
        llm = helpers.ScriptedLLM(handler=lambda prompt, tier: next(replies))
        cfg = {"extraction": {"enabled": True, "batch_size": 1}}
        self.assertEqual(extract.run(llm, items, self.kb, self.data, cfg, "2026-12-07"), 2)


class ApprovalTests(Case):
    def setUp(self):
        super().setUp()
        extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "2026-12-07")
        self.rows = extract.load(self.data)
        self.pid = self.rows[0]["id"]

    def test_approving_adds_the_claim_the_new_entity_and_the_quote(self):
        extract.approve(self.kb, self.rows, [self.pid])
        self.kb.save()
        kb = KBStore(self.data)
        (c,) = kb.claims.values()
        self.assertEqual((c["subject"], c["object"], c["status"], c["added_by"]),
                         ("outlet:iran-international", "state:saudi-arabia", "alleged", "extraction"))
        self.assertIn(QUOTE, c["note"])
        self.assertEqual(c["source_url"], "https://example.com/a")
        self.assertEqual(extract.state(kb, self.rows[0]), "approved")
        self.assertEqual(extract.pending(kb, self.rows), [])

    def test_the_line_pasted_into_the_inbox_approves_the_same_proposal(self):
        lines = extract.inbox_lines(self.kb, self.rows[0])
        self.assertEqual(lines[0], "- entity | state | Saudi Arabia")
        vault = os.path.join(self._tmp.name, "vault")
        os.makedirs(os.path.join(vault, "inbox"))
        with open(os.path.join(vault, "inbox", "claims.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        summary = obsidian.import_inbox(self.kb, vault)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(extract.state(KBStore(self.data), self.rows[0]), "approved")

    def test_a_rejected_proposal_stays_rejected_and_is_not_proposed_again(self):
        extract.reject(self.data, self.rows, [self.pid])
        self.assertEqual(extract.state(self.kb, extract.load(self.data)[0]), "rejected")
        self.assertEqual(extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "d2"), 0)

    def test_an_unknown_id_is_explained(self):
        with self.assertRaises(extract.KBError):
            extract.approve(self.kb, self.rows, ["p_nope"])

    def test_the_note_lists_pending_proposals_with_their_quote_and_nothing_once_approved(self):
        note = extract.render_note(self.kb, self.rows)
        self.assertIn(f"> {QUOTE}", note)
        self.assertIn(self.pid, note)
        extract.approve(self.kb, self.rows, [self.pid])
        self.assertIn("Nothing waiting.", extract.render_note(self.kb, self.rows))


class ReviewCardTests(Case):
    def setUp(self):
        super().setUp()
        extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "2026-12-07")
        self.rows = extract.load(self.data)

    def test_the_summary_counts_pending_proposals_and_is_none_when_nothing_waits(self):
        r = extract.review_summary(self.kb, self.rows)
        self.assertEqual((r["total"], len(r["top"])), (1, 1))
        extract.reject(self.data, self.rows, [self.rows[0]["id"]])
        self.assertIsNone(extract.review_summary(self.kb, extract.load(self.data)))

    def test_the_card_shows_in_the_markdown_the_html_and_the_email_only_when_something_waits(self):
        from trendwatch import report
        r = extract.review_summary(self.kb, self.rows)
        for out in (report.render("d", [], (), None, review=r), report.render_html("d", [], (), None, review=r),
                    report.render_email_html("d", [], (), None, review=r)):
            self.assertIn("Claims waiting for your review", out)
            self.assertIn("funded_by Saudi Arabia (alleged)", out)
            self.assertIn(self.rows[0]["id"], out)
        for out in (report.render("d", [], (), None), report.render_html("d", [], (), None),
                    report.render_email_html("d", [], (), None)):
            self.assertNotIn("waiting for your review", out)

    def test_the_email_card_escapes_the_quote(self):
        from trendwatch import report
        r = {"total": 1, "top": [dict(self.rows[0], quote="<script>x</script> funded by")]}
        self.assertNotIn("<script>", report.render_email_html("d", [], (), None, review=r))


class CliTests(Case):
    def test_proposals_approve_and_the_vault_note(self):
        extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "2026-12-07")
        pid = extract.load(self.data)[0]["id"]
        self.assertIn(pid, kb_cli.execute(["--data-dir", self.data, "proposals"]))
        vault = os.path.join(self._tmp.name, "vault")
        os.makedirs(os.path.join(vault, "inbox"))
        kb_cli.execute(["--data-dir", self.data, "--vault", vault, "sync-obsidian"])
        with open(os.path.join(vault, "generated", "_proposed-claims.md"), encoding="utf-8") as f:
            self.assertIn(pid, f.read())
        self.assertIn("Approved 1", kb_cli.execute(["--data-dir", self.data, "approve", pid]))
        self.assertIn("No proposed", kb_cli.execute(["--data-dir", self.data, "proposals"]))

    def test_approve_all_and_reject(self):
        extract.run(self.llm([good()]), [article()], self.kb, self.data, self.cfg, "d")
        pid = extract.load(self.data)[0]["id"]
        self.assertIn("Rejected 1", kb_cli.execute(["--data-dir", self.data, "reject", pid]))
        with self.assertRaises(extract.KBError):
            kb_cli.execute(["--data-dir", self.data, "approve"])


if __name__ == "__main__":
    unittest.main()
