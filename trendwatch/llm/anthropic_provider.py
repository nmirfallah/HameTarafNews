import os
import time

from .base import LLM
from .usage import BATCH_SUFFIX
from ..util import log


class AnthropicLLM(LLM):
    """options (config.yaml llm.options):
      batch: true         complete_many() uses the Message Batches API: half the price, but the answers arrive
                          after minutes instead of seconds. Any request the batch cannot answer is asked again
                          normally, so a batch problem costs time, never results.
      cache: true         marks the system prompt for prompt caching. It only takes effect when the cached part
                          is at least 512 tokens (the minimum for these models); shorter prompts run as usual.
      batch_poll_seconds / batch_timeout_minutes   how often to look, and when to give up on a batch."""

    cache = False

    def __init__(self, models, api_key_env="ANTHROPIC_API_KEY", batch=False, cache=False,
                 batch_poll_seconds=15, batch_timeout_minutes=20):
        super().__init__(models)
        import anthropic
        key = os.environ.get(api_key_env)
        if not key:
            raise RuntimeError(f"Set the {api_key_env} environment variable.")
        self.client = anthropic.Anthropic(api_key=key)
        self.batching = bool(batch)
        self.cache = bool(cache)
        self.poll = float(batch_poll_seconds)
        self.timeout = float(batch_timeout_minutes) * 60

    def _params(self, system, prompt, tier, max_tokens):
        sys_part = system
        if self.cache and system:
            sys_part = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        return {"model": self.models[tier], "max_tokens": max_tokens, "system": sys_part,
                "messages": [{"role": "user", "content": prompt}]}

    def _record(self, resp, model, batch=False):
        u = getattr(resp, "usage", None)
        if u is not None:
            self.usage.add(model + BATCH_SUFFIX if batch else model, getattr(u, "input_tokens", 0),
                           getattr(u, "output_tokens", 0), getattr(u, "cache_read_input_tokens", 0),
                           getattr(u, "cache_creation_input_tokens", 0))

    @staticmethod
    def _text(resp):
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def complete(self, system, prompt, tier="fast", max_tokens=2000):
        params = self._params(system, prompt, tier, max_tokens)
        resp = self.client.messages.create(**params)
        self._record(resp, params["model"])
        return self._text(resp)

    def complete_many(self, requests):
        if not self.batching or len(requests) < 2:
            return super().complete_many(requests)
        try:
            return self._batch(requests)
        except Exception as e:
            log.warning("batch request failed (%s); asking one by one, and not batching again this run", e)
            self.batching = False
            return super().complete_many(requests)

    def _batch(self, requests):
        params = [self._params(*req) for req in requests]
        batch = self.client.messages.batches.create(requests=[
            {"custom_id": f"r{n}", "params": p} for n, p in enumerate(params)])
        log.info("batch %s: %d requests submitted", batch.id, len(requests))
        deadline = time.monotonic() + self.timeout
        while batch.processing_status != "ended":
            if time.monotonic() > deadline:
                self.client.messages.batches.cancel(batch.id)
                raise TimeoutError(f"batch {batch.id} not finished after {self.timeout / 60:.0f} minutes")
            time.sleep(self.poll)
            batch = self.client.messages.batches.retrieve(batch.id)
        out = [None] * len(requests)
        for item in self.client.messages.batches.results(batch.id):
            if item.result.type != "succeeded":
                continue
            msg = item.result.message
            try:
                n = int(item.custom_id[1:])
                out[n] = self._text(msg)
            except (ValueError, IndexError):
                continue
            self._record(msg, params[n]["model"], batch=True)
        return out
