"""Batch API and prompt caching: the cheaper ways to ask the same questions."""
import json
import unittest
from types import SimpleNamespace as NS

import helpers
from helpers import FRAMINGS, ScriptedLLM, cfg, item, keyword_labels
from trendwatch.llm import usage
from trendwatch.llm.anthropic_provider import AnthropicLLM
from trendwatch.stance import label_with_consensus

PRICES = {"cheap": {"input": 1.0, "output": 5.0}}


def reply(text, inp=100, out=20):
    return NS(content=[NS(type="text", text=text)],
              usage=NS(input_tokens=inp, output_tokens=out, cache_read_input_tokens=0, cache_creation_input_tokens=0))


class FakeBatches:
    def __init__(self, results, polls=1):
        self.results_by_id, self.polls, self.created, self.cancelled = results, polls, None, False

    def create(self, requests):
        self.created = requests
        return NS(id="b1", processing_status="in_progress")

    def retrieve(self, _id):
        self.polls -= 1
        return NS(id="b1", processing_status="ended" if self.polls <= 0 else "in_progress")

    def results(self, _id):
        return iter(self.results_by_id(self.created))

    def cancel(self, _id):
        self.cancelled = True


def provider(batches=None, **options):
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.models, llm.usage = {"fast": "cheap"}, usage.UsageMeter()
    llm.batching, llm.cache, llm.poll, llm.timeout = options.get("batch", True), options.get("cache", False), 0, 5
    sent = []
    llm.client = NS(messages=NS(create=lambda **kw: sent.append(kw) or reply("direct"), batches=batches))
    llm.sent = sent
    return llm


def succeeded(custom_id, text):
    return NS(custom_id=custom_id, result=NS(type="succeeded", message=reply(text)))


REQS = [("sys", "q1", "fast", 100), ("sys", "q2", "fast", 100), ("sys", "q3", "fast", 100)]


class PricingTests(unittest.TestCase):
    def test_batch_usage_costs_half_of_the_normal_price(self):
        m = usage.UsageMeter()
        m.add("cheap", 1_000_000, 1_000_000)
        m.add("cheap" + usage.BATCH_SUFFIX, 1_000_000, 1_000_000)
        rows = {r["model"]: r["cost"] for r in m.summary(PRICES)["models"]}
        self.assertAlmostEqual(rows["cheap"], 6.0)
        self.assertAlmostEqual(rows["cheap (batch)"], 3.0)
        self.assertAlmostEqual(m.summary(PRICES)["total"]["cost"], 9.0)

    def test_a_batch_row_of_an_unpriced_model_has_no_cost(self):
        m = usage.UsageMeter()
        m.add("mystery" + usage.BATCH_SUFFIX, 10, 10)
        self.assertIsNone(m.summary(PRICES)["total"]["cost"])


class ProviderBatchTests(unittest.TestCase):
    def test_the_replies_come_back_in_request_order_and_are_metered_as_batch(self):
        b = FakeBatches(lambda reqs: [succeeded("r2", "c"), succeeded("r0", "a"), succeeded("r1", "b")], polls=3)
        llm = provider(b)
        self.assertEqual(llm.complete_many(REQS), ["a", "b", "c"])
        self.assertEqual([r["custom_id"] for r in b.created], ["r0", "r1", "r2"])
        self.assertEqual(b.created[0]["params"]["model"], "cheap")
        row = llm.usage.by_model["cheap (batch)"]
        self.assertEqual((row["calls"], row["input"], row["output"]), (3, 300, 60))
        self.assertNotIn("cheap", llm.usage.by_model)
        self.assertEqual(llm.sent, [])                                   # nothing was sent the expensive way

    def test_a_request_the_batch_could_not_answer_comes_back_as_none(self):
        failed = NS(custom_id="r1", result=NS(type="errored"))
        llm = provider(FakeBatches(lambda reqs: [succeeded("r0", "a"), failed, succeeded("r2", "c")]))
        self.assertEqual(llm.complete_many(REQS), ["a", None, "c"])

    def test_a_batch_that_never_finishes_is_cancelled_and_the_requests_are_asked_normally(self):
        b = FakeBatches(lambda reqs: [], polls=10 ** 9)
        llm = provider(b)
        llm.timeout = 0
        self.assertEqual(llm.complete_many(REQS), ["direct"] * 3)
        self.assertTrue(b.cancelled)
        self.assertFalse(llm.batching)                                    # not tried again this run

    def test_an_api_error_falls_back_to_asking_one_by_one(self):
        class Broken(FakeBatches):
            def create(self, requests):
                raise RuntimeError("boom")
        llm = provider(Broken(lambda r: []))
        self.assertEqual(llm.complete_many(REQS), ["direct"] * 3)
        self.assertFalse(llm.batching)

    def test_batching_off_or_a_single_request_asks_normally(self):
        b = FakeBatches(lambda reqs: self.fail("must not batch"))
        self.assertEqual(provider(b, batch=False).complete_many(REQS), ["direct"] * 3)
        self.assertEqual(provider(b).complete_many(REQS[:1]), ["direct"])


class CacheMarkerTests(unittest.TestCase):
    def test_the_system_prompt_is_marked_for_caching_only_when_asked(self):
        on, off = provider(cache=True), provider()
        on.complete("sys", "p")
        off.complete("sys", "p")
        self.assertEqual(on.sent[0]["system"], [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}])
        self.assertEqual(off.sent[0]["system"], "sys")


class BatchingLLM(ScriptedLLM):
    batching = True

    def __init__(self, **kw):
        super().__init__(**kw)
        self.many = []

    def complete_many(self, requests):
        self.many.append(requests)
        return [json.dumps(keyword_labels(p)) for _s, p, _t, _m in requests]


class LabellingTests(unittest.TestCase):
    def test_both_passes_go_out_as_one_batch_and_give_the_same_result(self):
        items = helpers.mixed_items(12, 6)
        config = cfg(analysis={"batch_size": 5})
        plain = ScriptedLLM(handler=lambda p, t: keyword_labels(p))
        want = label_with_consensus(plain, "T", FRAMINGS, items, config)
        llm = BatchingLLM(handler=lambda p, t: self.fail("asked normally"))
        got = label_with_consensus(llm, "T", FRAMINGS, items, config)
        self.assertEqual(got, want)
        self.assertEqual(len(llm.many), 1)
        self.assertEqual(len(llm.many[0]), 2 * -(-len(items) // 5))       # every chunk of 5, for each of the 2 passes
        self.assertEqual({r[2] for r in llm.many[0]}, {"fast"})

    def test_an_unreadable_or_missing_batch_reply_is_asked_again_normally(self):
        items = helpers.mixed_items(4, 2)

        class Flaky(BatchingLLM):
            def complete_many(self, requests):
                return [None] + ["not json at all"] * (len(requests) - 1)

        llm = Flaky(handler=lambda p, t: keyword_labels(p))
        out, kappa = label_with_consensus(llm, "T", FRAMINGS, items, cfg(analysis={"batch_size": 100}))
        self.assertEqual(kappa, 1.0)
        self.assertEqual(out["a0"]["label"], "f1")
        self.assertGreaterEqual(len(llm.calls), 2)                        # the retries went the normal way


if __name__ == "__main__":
    unittest.main()
