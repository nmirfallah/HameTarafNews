"""The only interface the rest of the app knows about.

To support a new model/provider, subclass LLM, implement complete(), and register
the class in trendwatch/llm/__init__.py. Nothing else in the project changes.
"""
import json
import re
from abc import ABC, abstractmethod

from .usage import UsageMeter


class LLM(ABC):
    def __init__(self, models):
        # models maps a tier name to a provider-specific model id:
        #   "fast"  -> cheap model for high-volume labelling
        #   "smart" -> stronger model for clustering and report writing
        self.models = models
        self.usage = UsageMeter()      # tokens and calls, filled in by each provider's complete()

    @abstractmethod
    def complete(self, system, prompt, tier="fast", max_tokens=2000):
        """Return the model's reply as plain text."""

    batching = False   # True when complete_many() really goes through a cheaper asynchronous batch endpoint

    def complete_many(self, requests):
        """Answer several independent requests, each a (system, prompt, tier, max_tokens) tuple. Returns one entry
        per request, in order: the reply text, or None when that request failed (the caller then asks again with
        complete()). Providers with a batch endpoint override this; the default simply asks one by one."""
        out = []
        for system, prompt, tier, max_tokens in requests:
            try:
                out.append(self.complete(system, prompt, tier, max_tokens))
            except Exception:
                out.append(None)
        return out

    def complete_json(self, system, prompt, tier="fast", max_tokens=2000, salvage=None):
        """Ask for JSON. On an unreadable reply, `salvage(text)` may recover usable data (return a falsy value
        if it cannot); otherwise the request is retried once with a stricter prompt."""
        text = self.complete(system, prompt, tier, max_tokens)
        try:
            return extract_json(text)
        except ValueError:
            recovered = salvage(text) if salvage else None
            if recovered:
                return recovered
        retry = (prompt + "\n\nYour previous reply was not valid JSON. Reply with ONLY valid JSON, and escape "
                 "or avoid any double quotes inside string values.")
        text = self.complete(system, retry, tier, max_tokens)
        try:
            return extract_json(text)
        except ValueError:
            recovered = salvage(text) if salvage else None
            if recovered:
                return recovered
            raise


def parse_json_reply(text, salvage=None):
    """JSON from one reply, or what `salvage` recovers from it; raises ValueError when neither works."""
    try:
        return extract_json(text)
    except ValueError:
        recovered = salvage(text) if salvage else None
        if recovered:
            return recovered
        raise


def _drop_trailing_commas(text):
    return re.sub(r",\s*([}\]])", r"\1", text)


def extract_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    text = _drop_trailing_commas(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("no JSON found in model reply")
    start, end = min(starts), max(text.rfind("}"), text.rfind("]"))
    try:
        return json.loads(_drop_trailing_commas(text[start:end + 1]))
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON in model reply: {e}")
