import unittest
from types import SimpleNamespace

from trendwatch import report
from trendwatch.llm import usage
from trendwatch.llm.anthropic_provider import AnthropicLLM

PRICES = {"cheap": {"input": 0.10, "output": 0.50}, "big": {"input": 2.0, "output": 10.0, "cache_read": 0.10}}


class MeterTests(unittest.TestCase):
    def test_it_adds_up_calls_and_tokens_per_model(self):
        m = usage.UsageMeter()
        m.add("cheap", 1000, 200)
        m.add("cheap", 500, 100, cache_read=300)
        s = m.summary(PRICES)
        row = s["models"][0]
        self.assertEqual((row["calls"], row["input"], row["output"], row["cache_read"]), (2, 1500, 300, 300))
        self.assertEqual(s["total"]["calls"], 2)

    def test_the_cost_uses_the_configured_prices(self):
        m = usage.UsageMeter()
        m.add("big", 1_000_000, 100_000, cache_read=1_000_000)
        # 1M x $2 + 0.1M x $10 + 1M cache reads x $0.10
        self.assertAlmostEqual(m.summary(PRICES)["total"]["cost"], 2.0 + 1.0 + 0.1)

    def test_default_cache_multipliers_are_a_tenth_for_reads_and_one_and_a_quarter_for_writes(self):
        row = {"input": 0, "output": 0, "cache_read": 1_000_000, "cache_write": 1_000_000}
        self.assertAlmostEqual(usage.cost_of(row, {"input": 4.0, "output": 20.0}), 0.4 + 5.0)

    def test_a_model_without_a_price_gets_no_dollar_figure_and_the_total_follows(self):
        m = usage.UsageMeter()
        m.add("cheap", 1000, 100)
        m.add("mystery", 1000, 100)
        s = m.summary(PRICES)
        self.assertIsNone([r for r in s["models"] if r["model"] == "mystery"][0]["cost"])
        self.assertIsNone(s["total"]["cost"])
        self.assertIn("n/a", usage.lines(s)[0])

    def test_no_calls_means_no_lines(self):
        self.assertEqual(usage.lines(usage.UsageMeter().summary()), [])


class ProviderTests(unittest.TestCase):
    def test_the_anthropic_provider_records_the_usage_of_each_reply(self):
        reply = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="hi")],
            usage=SimpleNamespace(input_tokens=120, output_tokens=30, cache_read_input_tokens=50,
                                  cache_creation_input_tokens=10))
        llm = AnthropicLLM.__new__(AnthropicLLM)
        from trendwatch.llm.usage import UsageMeter
        llm.models, llm.usage = {"fast": "cheap"}, UsageMeter()
        llm.client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: reply))
        self.assertEqual(llm.complete("s", "p"), "hi")
        row = llm.usage.by_model["cheap"]
        self.assertEqual((row["calls"], row["input"], row["output"], row["cache_read"], row["cache_write"]),
                         (1, 120, 30, 50, 10))


class FooterTests(unittest.TestCase):
    def summary(self):
        m = usage.UsageMeter()
        m.add("cheap", 2000, 500)
        return m.summary(PRICES)

    def test_the_footer_appears_in_all_three_formats_only_when_there_is_usage(self):
        s = self.summary()
        for html in (report.render_html("d", [], (), None, usage=s), report.render_email_html("d", [], (), None, usage=s)):
            self.assertIn("AI usage of this run", html)
            self.assertIn("cheap: 1 calls", html)
        self.assertIn("## AI usage of this run", report.render("d", [], (), None, usage=s))
        for text in (report.render("d", [], (), None), report.render_html("d", [], (), None),
                     report.render_email_html("d", [], (), None)):
            self.assertNotIn("AI usage", text)


if __name__ == "__main__":
    unittest.main()
