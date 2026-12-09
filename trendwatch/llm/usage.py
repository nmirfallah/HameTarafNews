"""Counts what a run asks of the model (calls and tokens, per model) and, when prices are configured, what it costs.

Tokens are read from each reply's `usage` field, so they are exact. The prices are NOT: they are copied by hand into
config.yaml (llm.prices, dollars per million tokens), so check them against your provider's price page. A model with
no price listed gets no dollar figure, never a guess.
"""

BATCH_SUFFIX = " (batch)"       # usage of the Batch API is kept under its own model key: it is billed at half price
BATCH_DISCOUNT = 0.5

FIELDS = ("calls", "input", "output", "cache_read", "cache_write")


class UsageMeter:
    def __init__(self):
        self.by_model = {}

    def add(self, model, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0):
        row = self.by_model.setdefault(model, dict.fromkeys(FIELDS, 0))
        row["calls"] += 1
        row["input"] += int(input_tokens or 0)
        row["output"] += int(output_tokens or 0)
        row["cache_read"] += int(cache_read or 0)
        row["cache_write"] += int(cache_write or 0)

    def summary(self, prices=None):
        """{'models': [{model, calls, input, output, cache_read, cache_write, cost}], 'total': {..., cost}}.
        cost is dollars, or None when the model has no configured price (the total is then None too)."""
        prices = prices or {}
        rows, total = [], dict.fromkeys(FIELDS, 0)
        total["cost"] = 0.0
        for model, row in sorted(self.by_model.items()):
            cost = cost_of(row, price_for(model, prices))
            rows.append({"model": model, **row, "cost": cost})
            for k in FIELDS:
                total[k] += row[k]
            total["cost"] = None if (cost is None or total["cost"] is None) else total["cost"] + cost
        return {"models": rows, "total": total}


def price_for(model, prices):
    """The configured price of `model`; a '<model> (batch)' row costs half of the '<model>' price."""
    if model in prices:
        return prices[model]
    if model.endswith(BATCH_SUFFIX) and prices.get(model[:-len(BATCH_SUFFIX)]):
        base = prices[model[:-len(BATCH_SUFFIX)]]
        return {k: float(v) * BATCH_DISCOUNT for k, v in base.items()}
    return None


def cost_of(row, price):
    """Dollars for one model's token counts. `price` holds input and output (dollars per million tokens), and
    optionally cache_read and cache_write; without them, cache reads count as 10% and writes as 125% of the input
    price (Anthropic's published multipliers; set the explicit numbers if your model differs)."""
    if not price or "input" not in price or "output" not in price:
        return None
    inp, out = float(price["input"]), float(price["output"])
    read = float(price.get("cache_read", inp * 0.10))
    write = float(price.get("cache_write", inp * 1.25))
    return (row["input"] * inp + row["output"] * out + row["cache_read"] * read + row["cache_write"] * write) / 1e6


def money(x):
    return "n/a" if x is None else (f"${x:.2f}" if x >= 0.1 else f"${x:.3f}")


def lines(summary):
    """A few plain-text lines describing the usage, for the report footers."""
    if not summary or not summary["models"]:
        return []
    t = summary["total"]
    out = [f"AI usage: {t['calls']} calls, {t['input'] + t['cache_read'] + t['cache_write']:,} input tokens "
           f"({t['cache_read']:,} read from cache), {t['output']:,} output tokens, cost {money(t['cost'])}."]
    for m in summary["models"]:
        out.append(f"{m['model']}: {m['calls']} calls, {m['input'] + m['cache_read'] + m['cache_write']:,} in, "
                   f"{m['output']:,} out, {money(m['cost'])}")
    return out
