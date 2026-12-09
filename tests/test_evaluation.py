import json
import os
import tempfile
import unittest

import helpers
from helpers import ScriptedLLM, cfg
from trendwatch import evaluation as ev

PRICES = {"llm": {"prices": {"fast-model": {"input": 1.0, "output": 1.0}}}}


def write_labels(root, task, rows):
    path = ev.label_path(task, root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("outlet,expected\n" + "".join(f"{o},{e}\n" for o, e in rows))


def reply_with(table, field="leaning"):
    return lambda prompt, tier: [{"outlet": o, field: v} for o, v in table.items()]


class CandidateTests(unittest.TestCase):
    def test_it_samples_outlets_with_empty_labels_and_keeps_what_you_already_wrote(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as data:
            with open(os.path.join(data, "outlet_leanings.json"), "w", encoding="utf-8") as f:
                json.dump({f"Outlet {i}": {"leaning": "center"} for i in range(30)}, f)
            path, n = ev.make_candidates("leanings", data, 10, root=root, pool="cache")
            self.assertEqual(n, 10)
            rows = ev.load_labels("leanings", root, labelled_only=False)
            self.assertEqual({r["expected"] for r in rows}, {""})            # the model's answer is not pre-filled
            self.assertEqual(ev.load_labels("leanings", root), [])           # nothing labelled yet
            first = rows[0]["outlet"]
            write_labels(root, "leanings", [(first, "left")] + [(r["outlet"], "") for r in rows[1:]])
            ev.make_candidates("leanings", data, 15, root=root, pool="cache")
            again = ev.load_labels("leanings", root, labelled_only=False)
            self.assertEqual(len(again), 15)
            self.assertEqual(ev.load_labels("leanings", root), [{"outlet": first, "expected": "left"}])


class KnownOutletTests(unittest.TestCase):
    def test_your_named_outlets_come_first_then_the_most_covered_ones_in_your_reports(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as data:
            os.makedirs(os.path.join(data, "reports"))
            topic = lambda *rows: {"rows": {"outlets": [{"name": n, "n": k} for n, k in rows]}}
            with open(os.path.join(data, "reports", "2026-12-01.json"), "w", encoding="utf-8") as f:
                json.dump([topic(("BBC", 5), ("Rare", 1)), topic(("CNN", 9), ("BBC", 2))], f)
            with open(os.path.join(data, "outlet_leanings.json"), "w", encoding="utf-8") as f:
                json.dump({n: {} for n in ("BBC", "CNN", "Rare", "Mine", "Obscure Blog")}, f)
            config = {"news_sites": [{"name": "Mine", "site": "mine.example"}], "news_feeds": []}
            self.assertEqual(ev.known_outlets(data, config), ["Mine", "CNN", "BBC", "Rare"])
            ev.make_candidates("leanings", data, 3, root=root, cfg=config)
            self.assertEqual([r["outlet"] for r in ev.load_labels("leanings", root, labelled_only=False)],
                             ["Mine", "CNN", "BBC"])                      # never the obscure one nobody covers


class ScoreTests(unittest.TestCase):
    ROWS = [{"outlet": "A", "expected": "left"}, {"outlet": "B", "expected": "center-right"},
            {"outlet": "C", "expected": "right"}, {"outlet": "D", "expected": "unknown"},
            {"outlet": "E", "expected": "center"}]

    def test_accuracy_wrong_abstained_and_the_leaning_extras(self):
        got = {"A": "left", "B": "right", "C": "unknown", "D": "unknown", "E": "left"}
        s = ev.score("leanings", self.ROWS, got)
        self.assertEqual((s["n"], s["correct"], s["wrong"], s["abstained"]), (5, 2, 2, 1))
        self.assertAlmostEqual(s["accuracy"], 0.4)
        self.assertAlmostEqual(s["accuracy_when_answered"], 1 / 3)           # A right; B and E wrong
        self.assertAlmostEqual(s["within_one_step"], 2 / 3)                  # only A, B, E have a distance; E is two steps off
        self.assertAlmostEqual(s["same_side"], 3 / 5)                        # A, B and D are on the right side
        self.assertEqual({m["outlet"] for m in s["mistakes"]}, {"B", "C", "E"})

    def test_a_missing_answer_counts_as_unknown_and_the_group_names_ignore_case(self):
        rows = [{"outlet": "A", "expected": "US media"}, {"outlet": "B", "expected": "UK media"}]
        s = ev.score("groups", rows, {"A": "us media"})
        self.assertEqual((s["correct"], s["abstained"], s["wrong"]), (1, 1, 0))
        self.assertNotIn("within_one_step", s)

    def test_a_perfect_run_has_kappa_one(self):
        rows = [{"outlet": "A", "expected": "left"}, {"outlet": "B", "expected": "right"}]
        self.assertEqual(ev.score("leanings", rows, {"A": "left", "B": "right"})["kappa"], 1.0)


class RunTests(unittest.TestCase):
    def test_a_run_asks_like_the_pipeline_scores_costs_and_is_saved(self):
        with tempfile.TemporaryDirectory() as root:
            write_labels(root, "leanings", [("A", "left"), ("B", "right"), ("C", "")])
            llm = ScriptedLLM(handler=reply_with({"A": "Left", "B": "center-right"}))
            record = ev.run_eval(llm, cfg(**PRICES), "leanings", note="first", root=root)
            self.assertEqual(llm.tasks(), ["classify_leanings"])
            self.assertIn("- A\n- B", llm.calls[0]["prompt"])              # only labelled cases are asked
            self.assertEqual(llm.calls[0]["tier"], "fast")
            self.assertEqual((record["n"], record["correct"], record["wrong"]), (2, 1, 1))
            self.assertEqual(record["model"], "fast-model")
            runs = ev.load_runs(root)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["note"], "first")
            self.assertEqual(runs[0]["mistakes"], [{"outlet": "B", "expected": "right", "got": "center-right"}])
            ev.run_eval(llm, cfg(**PRICES), "leanings", root=root)
            self.assertEqual(len(ev.load_runs(root, "leanings")), 2)
            self.assertEqual(ev.load_runs(root, "groups"), [])

    def test_the_cost_per_point_uses_the_metered_usage(self):
        with tempfile.TemporaryDirectory() as root:
            write_labels(root, "groups", [("A", "US media")])
            llm = ScriptedLLM(handler=reply_with({"A": "US media"}, "group"))
            llm.usage.add("fast-model", 1_000_000, 0)
            record = ev.run_eval(llm, cfg(**PRICES), "groups", root=root)
            self.assertAlmostEqual(record["cost"], 1.0)
            self.assertAlmostEqual(record["cost_per_point"], 0.01)           # $1 for 100 points
            self.assertIn("$0.010 per accuracy point", ev.describe(record))

    def test_outlets_are_asked_in_chunks_of_forty_and_a_failed_chunk_scores_as_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            rows = [(f"O{i}", "center") for i in range(45)]
            write_labels(root, "leanings", rows)
            llm = ScriptedLLM(replies=[[{"outlet": f"O{i}", "leaning": "center"} for i in range(40)],
                                       RuntimeError("down")])
            record = ev.run_eval(llm, cfg(), "leanings", root=root)
            self.assertEqual(len(llm.calls), 2)
            self.assertEqual((record["correct"], record["abstained"]), (40, 5))

    def test_no_labels_or_an_unknown_prompt_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError, "expected"):
                ev.run_eval(ScriptedLLM(), cfg(), "leanings", root=root)
            write_labels(root, "leanings", [("A", "left")])
            with self.assertRaisesRegex(ValueError, "Unknown prompt"):
                ev.run_eval(ScriptedLLM(), cfg(), "leanings", prompt="v9", root=root)


class PromptVariantTests(unittest.TestCase):
    def test_v2_rates_state_aligned_outlets_instead_of_declining_and_uses_the_same_answer_format(self):
        with tempfile.TemporaryDirectory() as root:
            write_labels(root, "leanings", [("Tasnim", "right")])
            llm = ScriptedLLM(handler=reply_with({"Tasnim": "right"}))
            record = ev.run_eval(llm, cfg(), "leanings", prompt="v2", root=root)
            self.assertEqual(record["prompt"], "v2")
            self.assertEqual(record["correct"], 1)
            text = llm.calls[0]["prompt"]
            self.assertIn("state-owned", text)
            self.assertNotIn("does not meaningfully apply", text)
            self.assertTrue(text.startswith("TASK:classify_leanings"))        # parsed by the same code


class HistoryTests(unittest.TestCase):
    def test_the_table_lists_each_run(self):
        run = {"time": "2026-12-09T10:00:00+00:00", "task": "leanings", "prompt": "v1", "model": "m", "n": 50,
               "accuracy": 0.8, "wrong": 5, "cost": 0.02, "cost_per_point": 0.00025, "note": "base"}
        table = ev.history_table([run])
        self.assertIn("2026-12-09 10:00", table)
        self.assertIn("80%", table)
        self.assertIn("base", table)


if __name__ == "__main__":
    unittest.main()
