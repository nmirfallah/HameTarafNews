import os
import tempfile
import unittest

import helpers  # noqa: F401  (puts the repo on sys.path)
from trendwatch.kb import KBStore, obsidian
from trendwatch.kb import cli as kb_cli


class VaultCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = os.path.join(self._tmp.name, "data")
        self.vault = os.path.join(self._tmp.name, "vault")
        os.makedirs(os.path.join(self.vault, "inbox"))
        self.kb = KBStore(self.data)
        self.kb.upsert_entity("outlet", "Iran International", aliases=["IranIntl"])
        self.kb.upsert_entity("state", "Saudi Arabia")
        self.kb.save()

    def inbox(self, text, name="claims.md"):
        with open(os.path.join(self.vault, "inbox", name), "w", encoding="utf-8") as f:
            f.write(text)

    def note(self, rel):
        with open(os.path.join(self.vault, rel + ".md"), encoding="utf-8") as f:
            return f.read()


class ImportTests(VaultCase):
    def test_imports_a_claim_with_options_and_marks_it_as_hand_added(self):
        self.inbox("- Iran International | funded_by | Saudi Arabia | reported | The Guardian | "
                   "source=https://example.com/a | published=2018-10-31\n")
        s = obsidian.import_inbox(self.kb, self.vault)
        self.assertEqual((s["added"], s["errors"]), (1, []))
        (c,) = KBStore(self.data).claims.values()
        self.assertEqual((c["subject"], c["object"], c["status"], c["asserted_by"], c["added_by"]),
                         ("outlet:iran-international", "state:saudi-arabia", "reported", "The Guardian", "obsidian"))
        self.assertEqual((c["source_url"], c["published"]), ("https://example.com/a", "2018-10-31"))

    def test_reimporting_does_not_duplicate(self):
        self.inbox("- IranIntl | funded_by | Saudi Arabia | alleged | Government G\n")
        obsidian.import_inbox(self.kb, self.vault)
        again = obsidian.import_inbox(KBStore(self.data), self.vault)
        self.assertEqual((again["added"], again["existing"]), (0, 1))
        self.assertEqual(len(KBStore(self.data).claims), 1)

    def test_a_denial_sits_next_to_a_claim(self):
        self.inbox("- Iran International | funded_by | Saudi Arabia | reported | The Guardian\n"
                   "- Iran International | funded_by | Saudi Arabia | denied | Iran International\n")
        obsidian.import_inbox(self.kb, self.vault)
        obsidian.export_vault(KBStore(self.data), self.vault)
        self.assertIn("## Disputed", self.note("generated/outlet/Iran International"))

    def test_bad_lines_are_reported_and_good_lines_still_import(self):
        self.inbox("- Iran International | funded_by | Atlantis | reported | X\n"
                   "- Iran International | pays | Saudi Arabia | reported | X\n"
                   "- Iran International | funded_by | Saudi Arabia | maybe | X\n"
                   "- Iran International | funded_by | Saudi Arabia | reported\n"
                   "- Iran International | funded_by | Saudi Arabia | reported | X | source=ftp://x\n"
                   "- Iran International | funded_by | Saudi Arabia | reported | X | published=2018-13-45\n"
                   "- Iran International | funded_by | Saudi Arabia | documented | Filing | source=https://ok.example\n")
        s = obsidian.import_inbox(self.kb, self.vault)
        self.assertEqual((s["added"], len(s["errors"])), (1, 6))
        self.assertEqual([e["line"] for e in s["errors"]], [1, 2, 3, 4, 5, 6])
        self.assertIn("Atlantis", s["errors"][0]["error"])

    def test_prose_bullets_and_code_fences_are_ignored(self):
        self.inbox("- a plain note without any separator\n\n```\n"
                   "- Iran International | funded_by | Saudi Arabia | reported | X\n```\n"
                   "Some prose | with a pipe\n")
        s = obsidian.import_inbox(self.kb, self.vault)
        self.assertEqual((s["added"], s["errors"]), (0, []))
        self.assertEqual(len(KBStore(self.data).claims), 0)

    def test_an_entity_line_creates_the_entity_and_a_claim_can_use_it(self):
        self.inbox("- entity | outlet | The Grayzone | country=US | alias=Grayzone; Grayzone Project\n"
                   "- Grayzone | based_in | Saudi Arabia | self_described | The Grayzone\n")
        s = obsidian.import_inbox(self.kb, self.vault)
        self.assertEqual((s["added"], s["errors"]), (2, []))
        e = KBStore(self.data).entities["outlet:the-grayzone"]
        self.assertEqual((e["country"], e["aliases"]), ("US", ["Grayzone", "Grayzone Project"]))

    def test_a_value_predicate_takes_a_plain_value(self):
        self.inbox("- Iran International | leaning | center-right | reported | AllSides\n")
        self.assertEqual(obsidian.import_inbox(self.kb, self.vault)["errors"], [])

    def test_missing_inbox_folder_is_fine(self):
        self.assertEqual(obsidian.import_inbox(self.kb, os.path.join(self._tmp.name, "nowhere"))["added"], 0)


class ExportTests(VaultCase):
    def test_notes_link_both_ways_and_inbox_is_never_touched(self):
        self.kb.add_claim("outlet:iran-international", "funded_by", "state:saudi-arabia", status="reported",
                          asserted_by="The Guardian", source_url="https://example.com/a")
        self.kb.save()
        self.inbox("my own text\n")
        obsidian.export_vault(KBStore(self.data), self.vault)
        outlet = self.note("generated/outlet/Iran International")
        self.assertIn("[[generated/state/Saudi Arabia|Saudi Arabia]]", outlet)
        self.assertIn("[source](https://example.com/a)", outlet)
        self.assertIn("[[generated/outlet/Iran International|Iran International]] funded_by this",
                      self.note("generated/state/Saudi Arabia"))
        with open(os.path.join(self.vault, "inbox", "claims.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "my own text\n")

    def test_second_export_writes_nothing_and_stale_notes_are_removed(self):
        self.assertGreater(obsidian.export_vault(self.kb, self.vault), 0)
        self.assertEqual(obsidian.export_vault(self.kb, self.vault), 0)
        stale = os.path.join(self.vault, "generated", "outlet", "Old.md")
        with open(stale, "w", encoding="utf-8") as f:
            f.write("x")
        obsidian.export_vault(self.kb, self.vault)
        self.assertFalse(os.path.exists(stale))

    def test_accounts_without_claims_get_no_note_but_unsafe_names_are_cleaned(self):
        self.kb.upsert_entity("account", "bluesky:someone")
        self.kb.upsert_entity("outlet", 'Odd: "Name"/Ltd?')
        obsidian.export_vault(self.kb, self.vault)
        self.assertFalse(os.path.exists(os.path.join(self.vault, "generated", "account")))
        self.assertTrue(os.path.exists(os.path.join(self.vault, "generated", "outlet", "Odd Name Ltd.md")))

    def test_same_name_in_one_folder_gets_distinct_notes(self):
        self.kb.upsert_entity("outlet", "Iran  International", id_="outlet:iran-international-2")
        obsidian.export_vault(self.kb, self.vault)
        self.assertEqual(len(os.listdir(os.path.join(self.vault, "generated", "outlet"))), 2)

    def test_export_alone_keeps_the_last_import_report(self):
        self.inbox("- Iran International | funded_by | Atlantis | reported | X\n")
        summary = obsidian.import_inbox(self.kb, self.vault)
        obsidian.export_vault(self.kb, self.vault, summary)
        obsidian.export_vault(self.kb, self.vault)
        self.assertIn("Atlantis", self.note("generated/_import-report"))


class TypedLinkTests(VaultCase):
    def test_each_relationship_becomes_its_own_property_and_denials_are_left_out(self):
        self.kb.upsert_entity("state", "Iran")
        self.kb.add_claim("outlet:iran-international", "funded_by", "state:saudi-arabia", status="alleged", asserted_by="G")
        self.kb.add_claim("outlet:iran-international", "covers", "state:iran", status="self_described", asserted_by="x")
        self.kb.add_claim("outlet:iran-international", "based_in", "state:iran", status="denied", asserted_by="x")
        self.kb.save()
        obsidian.export_vault(self.kb, self.vault)
        front = self.note("generated/outlet/Iran International").split("---")[1]
        self.assertIn('covers:\n  - "[[generated/state/Iran|Iran]]"', front)
        self.assertIn('funded_by:\n  - "[[generated/state/Saudi Arabia|Saudi Arabia]]"', front)
        self.assertNotIn("based_in", front)

    def test_a_target_without_a_note_is_not_linked(self):
        self.kb.upsert_entity("state", "Iran")
        self.kb.add_claim("outlet:iran-international", "covers", "state:iran", status="self_described", asserted_by="x")
        self.kb.save()
        obsidian.export_vault(self.kb, self.vault, only={"outlet:iran-international": []})
        self.assertNotIn("covers:", self.note("generated/outlet/Iran International"))

    def test_covers_can_be_added_from_the_inbox(self):
        self.kb.upsert_entity("state", "Iran")
        self.kb.save()
        self.inbox("- Iran International | covers | Iran | self_described | Iran International\n")
        self.assertEqual(obsidian.import_inbox(self.kb, self.vault)["errors"], [])


class FocusTests(VaultCase):
    def setUp(self):
        super().setUp()
        kb = self.kb
        kb.upsert_entity("state", "Iran")
        kb.upsert_entity("state", "Canada")
        kb.upsert_entity("company", "Holding Co")
        kb.upsert_entity("outlet", "Tasnim")
        kb.upsert_entity("outlet", "CBC News")
        kb.upsert_entity("outlet", "Faraway Gazette")
        kb.upsert_entity("outlet", "Local Paper", country="Canada")
        kb.add_claim("outlet:tasnim", "based_in", "state:iran", status="reported", asserted_by="x")
        kb.add_claim("outlet:faraway-gazette", "owned_by", "company:holding-co", status="reported", asserted_by="x")
        kb.add_claim("company:holding-co", "owned_by", "state:iran", status="reported", asserted_by="x")
        kb.add_claim("outlet:iran-international", "funded_by", "state:saudi-arabia", status="reported", asserted_by="x")
        kb.save()

    def focus(self, **kw):
        return obsidian.focus_entities(self.kb, ["Iran", "Canada"], kw.get("outlets", [{"Canada": ["CBC News"]}]),
                                       kw.get("hops", 2))

    def test_no_countries_means_no_narrowing(self):
        self.assertIsNone(obsidian.focus_entities(self.kb, [], []))

    def test_countries_links_country_field_and_listed_outlets_are_kept_with_their_country(self):
        f = self.focus()
        self.assertEqual(f["state:iran"], ["Iran"])
        self.assertEqual(f["outlet:tasnim"], ["Iran"])
        self.assertEqual(f["outlet:cbc-news"], ["Canada"])
        self.assertEqual(f["outlet:local-paper"], ["Canada"])
        self.assertEqual(f["outlet:faraway-gazette"], ["Iran"])          # two links away, through its owner
        self.assertNotIn("outlet:iran-international", f)                 # linked only to a country outside the focus
        self.assertNotIn("state:saudi-arabia", f)

    def test_hops_limit_how_far_the_connection_reaches(self):
        self.assertNotIn("outlet:faraway-gazette", self.focus(hops=1))
        self.assertIn("company:holding-co", self.focus(hops=1))

    def test_hand_added_claims_always_show_without_a_country(self):
        self.inbox("- Iran International | funded_by | Saudi Arabia | reported | The Guardian\n")
        obsidian.import_inbox(self.kb, self.vault)
        f = self.focus()
        self.assertEqual((f["outlet:iran-international"], f["state:saudi-arabia"]), ([], []))

    def test_an_entity_linked_to_two_countries_carries_both_tags(self):
        self.kb.add_claim("outlet:tasnim", "affiliated_with", "state:canada", status="alleged", asserted_by="x")
        self.assertEqual(self.focus()["outlet:tasnim"], ["Iran", "Canada"])

    def test_export_writes_only_focused_notes_with_country_tags_and_graph_colors(self):
        obsidian.export_vault(self.kb, self.vault, only=self.focus(), colors=["Iran", "Canada"])
        names = sorted(os.listdir(os.path.join(self.vault, "generated", "outlet")))
        self.assertIn("Tasnim.md", names)
        self.assertNotIn("Iran International.md", names)
        self.assertIn("  - country/iran", self.note("generated/outlet/Tasnim"))
        import json
        with open(os.path.join(self.vault, ".obsidian", "graph.json"), encoding="utf-8") as f:
            groups = json.load(f)["colorGroups"]
        self.assertEqual([g["query"] for g in groups], ["tag:#country/iran", "tag:#country/canada"])
        self.assertNotEqual(groups[0]["color"], groups[1]["color"])

    def test_graph_colors_keep_the_users_other_graph_settings(self):
        import json
        os.makedirs(os.path.join(self.vault, ".obsidian"))
        path = os.path.join(self.vault, ".obsidian", "graph.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"showOrphans": False, "colorGroups": [{"query": "old"}]}, f)
        obsidian.write_graph_colors(self.vault, ["Iran"])
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertFalse(saved["showOrphans"])
        self.assertEqual(len(saved["colorGroups"]), 1)
        self.assertIn("-file:_index", saved["search"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"search": "tag:#mine"}, f)
        obsidian.write_graph_colors(self.vault, ["Iran"])
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["search"], "tag:#mine")

    def test_the_command_reads_the_focus_from_config_yaml_next_to_the_data_folder(self):
        with open(os.path.join(self._tmp.name, "config.yaml"), "w", encoding="utf-8") as f:
            f.write("obsidian:\n  focus: [Iran]\n  hops: 1\n  outlets: {Iran: [Tasnim]}\n")
        kb_cli.execute(["--data-dir", self.data, "export-obsidian"])
        self.assertTrue(os.path.exists(os.path.join(self.vault, "generated", "outlet", "Tasnim.md")))
        self.assertFalse(os.path.exists(os.path.join(self.vault, "generated", "outlet", "CBC News.md")))


class CommandTests(VaultCase):
    def test_sync_command_imports_then_exports(self):
        self.inbox("- Iran International | funded_by | Saudi Arabia | reported | The Guardian\n")
        out = kb_cli.execute(["--data-dir", self.data, "--vault", self.vault, "sync-obsidian"])
        self.assertIn("1 imported", out)
        self.assertIn("funded_by", self.note("generated/outlet/Iran International"))

    def test_default_vault_sits_next_to_the_data_folder(self):
        kb_cli.execute(["--data-dir", self.data, "export-obsidian"])
        self.assertTrue(os.path.exists(os.path.join(self.vault, "generated", "_index.md")))


if __name__ == "__main__":
    unittest.main()
