"""The fallback chain, tested against fake upstreams via httpx.MockTransport."""
import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.config import BASE_DIR, ProviderConfig, Settings
from app.faq import Faq
from app.llm import FAQ_FOLLOW_UP, Agent, Done, Token

PRIMARY = ProviderConfig("primary", "http://primary.test/v1", "k1", "m1", 0.5, 2, False, 1.0, 2.0)
BACKUP = ProviderConfig("backup", "http://backup.test/v1", "k2", "m2", 0.5, 1, False, 1.0, 2.0)


def settings(**overrides) -> Settings:
    base = Settings(
        providers=(PRIMARY, BACKUP), stream_timeout_s=2.0, request_deadline_s=5.0,
        backoff_base_s=0.01, backoff_max_s=0.02, max_tokens=50,
        prompt_version="v1", canary_version="v2", canary_percent=0.0,
        faq_path=BASE_DIR / "data" / "faq.md", prompts_dir=BASE_DIR / "app" / "prompts", faq_top_k=3,
    )
    return replace(base, **overrides)


def sse_answer(text: str, usage=True) -> httpx.Response:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': w + ' '}}]})}\n\n" for w in text.split()]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 100, 'completion_tokens': 10}})}\n\n")
    lines.append("data: [DONE]\n\n")
    return httpx.Response(200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"})


class Upstream:
    """Routes by host; each host has a list of behaviours consumed per call."""

    def __init__(self, **plans):
        self.plans = {host: list(steps) for host, steps in plans.items()}
        self.calls: list[str] = []
        self.bodies: list[dict] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host.split(".")[0]
        self.calls.append(host)
        self.bodies.append(json.loads(request.content))
        steps = self.plans[host]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if step == "hang":
            await asyncio.sleep(10)
        if step == "connect_error":
            raise httpx.ConnectError("boom", request=request)
        if isinstance(step, int):
            return httpx.Response(step, json={"error": "x"})
        return sse_answer(step)


async def run(upstream: Upstream, message="What are your opening hours?", stream=False, **kw):
    faq = Faq.load(BASE_DIR / "data" / "faq.md")
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        agent = Agent(settings(**kw), faq, client)
        tokens, done = [], None
        async for ev in agent.answer(message, stream=stream):
            if isinstance(ev, Token):
                tokens.append(ev.text)
            else:
                done = ev
    return "".join(tokens), done


@pytest.mark.asyncio
async def test_primary_answers():
    up = Upstream(primary=["We open at eight"], backup=["unused"])
    text, done = await run(up)
    assert done.outcome == "ok" and done.model == "primary"
    assert text.strip() == "We open at eight"
    assert up.calls == ["primary"]
    assert (done.tokens_in, done.tokens_out) == (100, 10)
    assert done.cost_usd == pytest.approx((100 * 1.0 + 10 * 2.0) / 1e6)


@pytest.mark.asyncio
async def test_retries_primary_on_500_then_succeeds():
    up = Upstream(primary=[500, 429, "third time lucky"], backup=["unused"])
    text, done = await run(up)
    assert done.outcome == "ok"
    assert up.calls == ["primary"] * 3
    assert [a["result"] for a in done.attempts] == ["server_error", "rate_limited", "ok"]


@pytest.mark.asyncio
async def test_falls_back_to_backup_after_primary_retries_exhausted():
    up = Upstream(primary=[503], backup=["backup says hi"])
    text, done = await run(up)
    assert done.outcome == "fallback_model" and done.model == "backup"
    assert up.calls == ["primary"] * 3 + ["backup"]  # 1 try + 2 retries, then backup
    assert "backup says hi" in text


@pytest.mark.asyncio
async def test_auth_error_is_not_retried():
    up = Upstream(primary=[401], backup=["backup answer"])
    _, done = await run(up)
    assert up.calls == ["primary", "backup"]
    assert done.outcome == "fallback_model"


@pytest.mark.asyncio
async def test_timeout_fails_over_without_retrying_same_provider():
    up = Upstream(primary=["hang"], backup=["backup answer"])
    _, done = await run(up)
    assert done.outcome == "fallback_model"
    assert up.calls == ["primary", "backup"]
    assert done.attempts[0]["result"] == "timeout"


@pytest.mark.asyncio
async def test_timeout_retried_when_enabled():
    up = Upstream(primary=["hang"], backup=["backup answer"])
    _, done = await run(up, providers=(replace(PRIMARY, retry_on_timeout=True), BACKUP))
    assert done.outcome == "fallback_model"
    assert up.calls == ["primary"] * 3 + ["backup"]


@pytest.mark.asyncio
async def test_everything_down_returns_faq_answer_not_an_error():
    up = Upstream(primary=["connect_error"], backup=[500])
    text, done = await run(up)
    assert done.outcome == "fallback_faq" and done.model == "faq"
    assert "Monday to Friday" in text and FAQ_FOLLOW_UP.strip() in text


@pytest.mark.asyncio
async def test_request_deadline_caps_total_wait():
    up = Upstream(primary=["hang"], backup=["hang"])
    _, done = await run(up, request_deadline_s=1.2)
    assert done.outcome == "fallback_faq"
    assert done.latency_s < 1.6


@pytest.mark.asyncio
async def test_personal_data_never_reaches_the_model():
    up = Upstream(primary=["ok then"], backup=["unused"])
    await run(up, message="I'm jane@example.com, card 4111 1111 1111 1111, call 07700 900123. Hours?")
    sent = json.dumps(up.bodies)
    for secret in ("jane@example.com", "4111", "07700"):
        assert secret not in sent


@pytest.mark.asyncio
async def test_stream_mode_yields_tokens_and_done():
    up = Upstream(primary=["one two three"], backup=["unused"])
    text, done = await run(up, stream=True)
    assert text.split() == ["one", "two", "three"]
    assert done.outcome == "ok" and done.ttft_s is not None


@pytest.mark.asyncio
async def test_canary_routes_share_of_traffic_to_v2():
    up = Upstream(primary=["x"], backup=["x"])
    faq = Faq.load(BASE_DIR / "data" / "faq.md")
    async with httpx.AsyncClient(transport=httpx.MockTransport(up)) as client:
        agent = Agent(settings(canary_percent=30.0), faq, client)
        picks = [agent.choose_prompt_version() for _ in range(5000)]
    share = picks.count("v2") / len(picks)
    assert 0.26 < share < 0.34
