"""Model client: per-call timeout, retries with backoff + jitter, fallback chain.

Chain for every /chat request:
  primary model  (1 try + PRIMARY_RETRIES on timeout / 429 / 5xx / network error)
  -> backup model from a different provider (1 try + BACKUP_RETRIES)
  -> best-matching FAQ answer with a "a human will follow up" note.

Auth (401/403) and bad-request (400/404/422) errors are not retried: retrying
cannot fix them, so the chain moves straight to the next provider.

Timeouts are not retried on the same provider by default (PRIMARY_RETRY_ON_TIMEOUT).
Measured reason: with the primary black-holed, 3 x 5 s attempts used the whole
12 s request deadline and the healthy backup was never tried (see DECISIONS.md).
429 / 5xx / connection errors fail fast, so those are still retried.

REQUEST_DEADLINE_S caps the whole chain, so a user never waits for every retry
of every provider: once the deadline is spent, the FAQ answer goes out.

Streaming: in stream mode the first token is committed to the user, so a
failure *after* that cannot switch provider; the answer ends with a note
instead (outcome "partial"). In buffered mode nothing is sent until an attempt
has finished, so a mid-answer failure falls back cleanly.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx

from . import metrics
from .config import ProviderConfig, Settings
from .faq import Faq
from .redact import redact

log = logging.getLogger("agent")

FAQ_FOLLOW_UP = (
    "\n\n(Our assistant is unavailable right now, so this answer comes straight from our FAQ. "
    "A member of the team will follow up to confirm.)"
)
NO_MATCH_ANSWER = (
    "Sorry, I can't answer that right now. A member of our team will follow up with you shortly. "
    "For anything urgent, please call the clinic on 0800 555 0100, or 999 in an emergency."
)
PARTIAL_NOTE = "\n\n(The answer was cut short. A member of our team will follow up to complete it.)"

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMError(Exception):
    def __init__(self, reason: str, retryable: bool, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.retryable = retryable
        self.detail = detail


def _classify(status: int, body: str) -> LLMError:
    if status == 429:
        return LLMError("rate_limited", True, body)
    if status in (401, 403):
        return LLMError("auth", False, f"HTTP {status}")
    if status >= 500 or status in RETRYABLE_STATUS:
        return LLMError("server_error", True, f"HTTP {status}")
    return LLMError("bad_request", False, f"HTTP {status} {body}")


@dataclass
class Chunk:
    text: str = ""
    usage: dict | None = None


async def stream_completion(
    client: httpx.AsyncClient,
    p: ProviderConfig,
    messages: list[dict],
    first_token_timeout: float,
    total_timeout: float,
    max_tokens: int,
) -> AsyncIterator[Chunk]:
    """Stream one OpenAI-compatible chat completion, enforcing both deadlines.

    Deadlines are applied to each individual await (send, next line) rather than
    with one timeout block around the generator, so a timeout always surfaces
    here as LLMError and never cancels the caller's task by accident.
    """
    loop = asyncio.get_running_loop()
    start = loop.time()
    first_deadline = start + min(first_token_timeout, total_timeout)
    total_deadline = start + total_timeout
    headers = {"Authorization": f"Bearer {p.api_key}"} if p.api_key else {}
    body = {
        "model": p.model,
        "messages": messages,
        "stream": True,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "stream_options": {"include_usage": True},
    }
    got_first = False

    def remaining() -> float:
        return (total_deadline if got_first else first_deadline) - loop.time()

    request = client.build_request("POST", f"{p.base_url}/chat/completions", json=body, headers=headers)
    try:
        resp = await asyncio.wait_for(client.send(request, stream=True), max(remaining(), 0.0001))
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise LLMError("timeout", True, "no response headers before deadline")
    except httpx.TransportError as exc:
        raise LLMError("error", True, type(exc).__name__)

    try:
        if resp.status_code >= 400:
            try:
                raw = await asyncio.wait_for(resp.aread(), max(remaining(), 0.5))
                text = raw.decode("utf-8", "replace")[:200]
            except Exception:
                text = ""
            raise _classify(resp.status_code, text)

        lines = resp.aiter_lines()
        while True:
            left = remaining()
            if left <= 0:
                raise LLMError("timeout", True, "stream deadline" if got_first else "no first token")
            try:
                line = await asyncio.wait_for(lines.__anext__(), left)
            except StopAsyncIteration:
                break
            except (asyncio.TimeoutError, httpx.TimeoutException):
                raise LLMError("timeout", True, "stream deadline" if got_first else "no first token")
            except httpx.TransportError as exc:
                raise LLMError("error", True, type(exc).__name__)
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                raise LLMError("error", True, "malformed stream chunk")
            choices = obj.get("choices") or []
            text = (choices[0].get("delta") or {}).get("content") if choices else None
            if text:
                got_first = True
                yield Chunk(text=text)
            if obj.get("usage"):
                yield Chunk(usage=obj["usage"])
        if not got_first:
            raise LLMError("error", True, "empty answer")
    finally:
        await resp.aclose()


@dataclass
class Token:
    text: str


@dataclass
class Done:
    request_id: str
    outcome: str            # ok | fallback_model | fallback_faq | partial
    model: str              # provider that answered, or "faq"
    prompt_version: str
    latency_s: float
    ttft_s: float | None
    attempts: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class Agent:
    def __init__(self, settings: Settings, faq: Faq, client: httpx.AsyncClient):
        self.s = settings
        self.faq = faq
        self.client = client
        self.prompts = {
            path.stem: path.read_text(encoding="utf-8")
            for path in sorted(settings.prompts_dir.glob("*.txt"))
        }

    # --- helpers ---------------------------------------------------------
    def choose_prompt_version(self, override: str | None = None) -> str:
        if override and override in self.prompts:
            return override
        if self.s.canary_percent > 0 and random.random() * 100 < self.s.canary_percent:
            if self.s.canary_version in self.prompts:
                return self.s.canary_version
        return self.s.prompt_version

    def build_messages(self, version: str, question: str, hits) -> list[dict]:
        context = "\n\n".join(f"Q: {e.question}\nA: {e.answer}" for _, e in hits) or "(no matching FAQ entries)"
        system = self.prompts[version].replace("{faq_context}", context)
        return [{"role": "system", "content": system}, {"role": "user", "content": question}]

    def faq_answer(self, hits) -> str:
        if not hits:
            return NO_MATCH_ANSWER
        return hits[0][1].answer + FAQ_FOLLOW_UP

    def backoff(self, attempt: int) -> float:
        # Exponential backoff with full jitter.
        cap = min(self.s.backoff_max_s, self.s.backoff_base_s * (2 ** attempt))
        return random.uniform(cap / 2, cap)

    # --- main entry ------------------------------------------------------
    async def answer(
        self, message: str, stream: bool, prompt_override: str | None = None
    ) -> AsyncIterator[Token | Done]:
        request_id = uuid.uuid4().hex[:12]
        start = time.perf_counter()
        deadline = start + self.s.request_deadline_s
        question = redact(message)          # nothing below ever sees the raw message
        version = self.choose_prompt_version(prompt_override)
        hits = self.faq.search(question, self.s.faq_top_k)
        messages = self.build_messages(version, question, hits)
        attempts: list[dict] = []
        ttft: float | None = None
        committed = False

        def finish(outcome: str, model: str, t_in=0, t_out=0, cost=0.0) -> Done:
            latency = time.perf_counter() - start
            metrics.REQUESTS.labels(outcome, version).inc()
            metrics.REQUEST_DURATION.labels(model, version, outcome).observe(latency)
            if ttft is not None:
                metrics.TTFT.labels(model, version).observe(ttft)
            done = Done(request_id, outcome, model, version, latency, ttft, attempts, t_in, t_out, cost)
            log.info(json.dumps({
                "event": "chat", "request_id": request_id, "outcome": outcome, "model": model,
                "prompt_version": version, "latency_ms": round(latency * 1000, 1),
                "ttft_ms": round(ttft * 1000, 1) if ttft is not None else None,
                "attempts": attempts, "tokens_in": t_in, "tokens_out": t_out,
            }))
            return done

        out_of_time = False
        for index, p in enumerate(self.s.providers):
            if out_of_time:
                break
            for attempt in range(p.retries + 1):
                left = deadline - time.perf_counter()
                if left <= 0.05:
                    out_of_time = True
                    break
                metrics.CALL_ATTEMPTS.labels(p.name).inc()
                t_call = time.perf_counter()
                buffer: list[str] = []
                usage: dict | None = None
                try:
                    async for chunk in stream_completion(
                        self.client, p, messages,
                        first_token_timeout=min(p.timeout_s, left),
                        total_timeout=min(self.s.stream_timeout_s, left),
                        max_tokens=self.s.max_tokens,
                    ):
                        if chunk.usage:
                            usage = chunk.usage
                        if chunk.text:
                            if ttft is None:
                                ttft = time.perf_counter() - start
                            if stream:
                                committed = True
                                yield Token(chunk.text)
                            else:
                                buffer.append(chunk.text)
                except LLMError as err:
                    metrics.CALL_FAILURES.labels(p.name, err.reason).inc()
                    attempts.append({"model": p.name, "result": err.reason,
                                     "ms": round((time.perf_counter() - t_call) * 1000, 1)})
                    if committed:
                        yield Token(PARTIAL_NOTE)
                        yield finish("partial", p.name)
                        return
                    if not stream:
                        ttft = None  # the buffered text was thrown away
                    if not err.retryable:
                        break  # next provider
                    if err.reason == "timeout" and not p.retry_on_timeout:
                        break  # a timeout already cost LLM_TIMEOUT_S; fail over instead of waiting again
                    if attempt < p.retries:
                        pause = min(self.backoff(attempt), max(deadline - time.perf_counter() - 0.05, 0))
                        await asyncio.sleep(pause)
                    continue

                # Success.
                attempts.append({"model": p.name, "result": "ok",
                                 "ms": round((time.perf_counter() - t_call) * 1000, 1)})
                text = "".join(buffer)
                t_in, t_out = _token_counts(usage, messages, text)
                cost = (t_in * p.price_in_per_m + t_out * p.price_out_per_m) / 1_000_000
                metrics.TOKENS.labels(p.name, "input").inc(t_in)
                metrics.TOKENS.labels(p.name, "output").inc(t_out)
                metrics.COST.labels(p.name).inc(cost)
                if not stream:
                    yield Token(text)
                yield finish("ok" if index == 0 else "fallback_model", p.name, t_in, t_out, cost)
                return

        # Every model failed or the deadline ran out: answer from the FAQ.
        ttft = time.perf_counter() - start
        yield Token(self.faq_answer(hits))
        yield finish("fallback_faq", "faq")


def _token_counts(usage: dict | None, messages: list[dict], text: str) -> tuple[int, int]:
    if usage and usage.get("prompt_tokens") is not None:
        return int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
    # Provider sent no usage: estimate at ~4 characters per token.
    chars_in = sum(len(m["content"]) for m in messages)
    return max(1, chars_in // 4), max(1, len(text) // 4)
