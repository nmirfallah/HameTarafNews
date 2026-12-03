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
