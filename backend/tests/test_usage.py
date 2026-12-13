"""Usage records, the answer cache, and model routing."""

import json
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api.routes import chat as chat_routes
from app.chat.generator import (
    GenerationStats,
    OpenAICompatibleGenerator,
    RoutingGenerator,
    choose_route,
)
from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.models import AnswerCache, UsageEvent
from tests.helpers import bearer, invite, join, parse_sse, signup, upload_and_ingest
from tests.test_retrieval import GLOBEX_DOC, make_chunk

LEAVE = "How many days of annual leave do employees receive?"


class CountingGenerator:
    """Replies with a fixed, cited answer and reports token usage like a real API."""

    def __init__(
        self, name: str = "strong-model", answer: str = "Employees get 24 days [1]."
    ) -> None:
        self.name = name
        self.answer = answer
        self.calls = 0

    async def stream(
        self, *, stats: GenerationStats | None = None, **_: object
    ) -> AsyncIterator[str]:
        self.calls += 1
        if stats is not None:
            stats.model, stats.prompt_tokens, stats.completion_tokens = self.name, 1200, 300
        for word in self.answer.split(" "):
            yield word + " "


async def ask(client: AsyncClient, tokens: dict, question: str, **body: object) -> dict:
    response = await client.post(
        "/api/v1/chat", json={"question": question, **body}, headers=bearer(tokens["access_token"])
    )
    assert response.status_code == 200, response.text
    events = parse_sse(response.text)
    assert events[-1][0] == "done", events[-1]
    return {
        "sources": events[0][1]["sources"],
        "answer": "".join(data["text"] for event, data in events if event == "token"),
        **events[-1][1],
    }


async def usage_events() -> list[UsageEvent]:
    async with get_sessionmaker()() as db:
        return list(await db.scalars(select(UsageEvent).order_by(UsageEvent.created_at)))


async def summary(client: AsyncClient, tokens: dict) -> dict:
    response = await client.get("/api/v1/usage/summary", headers=bearer(tokens["access_token"]))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def generator(monkeypatch: pytest.MonkeyPatch) -> CountingGenerator:
    generator = CountingGenerator()
    monkeypatch.setattr(chat_routes, "get_generator", lambda: generator)
    return generator


# --- Usage records ---------------------------------------------------------------


async def test_each_answer_records_tokens_latency_and_cost(
    client: AsyncClient, generator: CountingGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        get_settings(), "model_prices", {"strong-model": {"input": 2.0, "output": 10.0}}
    )
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])

    done = await ask(client, owner, LEAVE)
    assert (done["model"], done["route"], done["cached"]) == ("strong-model", "single", False)

    [event] = await usage_events()
    assert (event.model, event.route) == ("strong-model", "single")
    assert (event.prompt_tokens, event.completion_tokens, event.tokens_estimated) == (
        1200,
        300,
        False,
    )
    # 1200 * $2/M + 300 * $10/M
    assert event.cost_usd == Decimal("0.005400")
    assert event.total_ms >= event.retrieval_ms >= 0
    assert event.ttft_ms is not None and event.ttft_ms <= event.total_ms
    assert str(event.conversation_id) == done["conversation_id"]


async def test_tokens_are_estimated_when_the_provider_reports_none(client: AsyncClient) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    await ask(client, owner, LEAVE)  # the built-in extractive generator reports nothing

    [event] = await usage_events()
    assert event.tokens_estimated is True
    assert event.prompt_tokens > event.completion_tokens > 0
    assert event.cost_usd is None  # no price configured: unknown, not free


async def test_usage_summary_for_admins(client: AsyncClient, generator: CountingGenerator) -> None:
    owner = await signup(client, email="owner@acme.test")
    member = await join(client, await invite(client, owner["access_token"], "dev@acme.test"))
    await upload_and_ingest(client, owner["access_token"])
    await ask(client, owner, LEAVE)
    await ask(client, owner, LEAVE)  # cache hit
    await ask(client, member, "When must expense claims be submitted?")

    report = await summary(client, owner)
    totals = report["totals"]
    assert totals["requests"] == 3
    assert (totals["prompt_tokens"], totals["completion_tokens"]) == (2400, 600)
    assert totals["cache_hit_rate"] == pytest.approx(1 / 3)
    assert totals["unpriced_requests"] == 2  # the two model calls; the cache hit cost nothing
    assert totals["p95_ms"] >= totals["p50_ms"] >= 0
    assert [(row["requests"], row["cache_hits"]) for row in report["by_day"]] == [(3, 1)]
    assert {(row["model"], row["route"]): row["requests"] for row in report["by_model"]} == {
        ("strong-model", "single"): 2,
        ("strong-model", "cache"): 1,
    }

    forbidden = await client.get("/api/v1/usage/summary", headers=bearer(member["access_token"]))
    assert forbidden.status_code == 403


async def test_usage_is_per_tenant(client: AsyncClient, generator: CountingGenerator) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    await ask(client, acme, LEAVE)

    assert (await summary(client, acme))["totals"]["requests"] == 1
    empty = await summary(client, globex)
    assert empty["totals"]["requests"] == 0 and empty["by_model"] == []
    assert empty["totals"]["p50_ms"] is None


# --- Answer cache ----------------------------------------------------------------


async def test_a_repeated_first_question_is_answered_from_the_cache(
    client: AsyncClient, generator: CountingGenerator
) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])

    fresh = await ask(client, owner, LEAVE)
    again = await ask(client, owner, LEAVE)

    assert generator.calls == 1  # the second answer never reached the model
    assert (again["cached"], again["route"]) == (True, "cache")
    assert again["answer"].strip() == fresh["answer"].strip()
    assert again["citations"] == fresh["citations"]
    assert again["sources"] == fresh["citations"]  # shows what the answer cited, nothing else
    assert again["conversation_id"] != fresh["conversation_id"]

    [_, cached_event] = await usage_events()
    assert (cached_event.route, cached_event.cost_usd, cached_event.prompt_tokens) == (
        "cache",
        0,
        0,
    )
    saved = await client.get(
        f"/api/v1/conversations/{again['conversation_id']}", headers=bearer(owner["access_token"])
    )
    assert [m["role"] for m in saved.json()["messages"]] == ["user", "assistant"]


async def test_a_different_question_misses_the_cache(
    client: AsyncClient, generator: CountingGenerator
) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    await ask(client, owner, LEAVE)
    other = await ask(client, owner, "How many days of sick leave do employees receive?")
    assert other["cached"] is False and generator.calls == 2


async def test_changing_the_documents_invalidates_the_cache(
    client: AsyncClient, generator: CountingGenerator
) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    await ask(client, owner, LEAVE)

    extra = await upload_and_ingest(
        client, owner["access_token"], "update.txt", "Leave is now 30 days."
    )
    after_upload = await ask(client, owner, LEAVE)
    assert after_upload["cached"] is False

    assert (await ask(client, owner, LEAVE))["cached"] is True  # cached again at the new version
    await client.delete(f"/api/v1/documents/{extra['id']}", headers=bearer(owner["access_token"]))
    assert (await ask(client, owner, LEAVE))["cached"] is False

    async with get_sessionmaker()() as db:  # stale entries were pruned, not left to pile up
        versions = set(await db.scalars(select(AnswerCache.corpus_version)))
    assert len(versions) == 1


async def test_follow_ups_and_filtered_questions_are_never_cached(
    client: AsyncClient, generator: CountingGenerator
) -> None:
    owner = await signup(client)
    document = await upload_and_ingest(client, owner["access_token"])
    first = await ask(client, owner, LEAVE)

    follow_up = await ask(client, owner, LEAVE, conversation_id=first["conversation_id"])
    filtered = await ask(client, owner, LEAVE, document_ids=[document["id"]])
    assert follow_up["cached"] is False and filtered["cached"] is False
    assert generator.calls == 3


async def test_ungrounded_answers_are_not_cached(client: AsyncClient) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    for _ in range(2):  # the built-in generator declines this one
        answer = await ask(client, owner, "Which zoo has pandas?")
        assert (answer["cached"], answer["grounded"]) == (False, False)


async def test_cache_is_never_shared_between_tenants(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    await upload_and_ingest(client, globex["access_token"], "globex.md", GLOBEX_DOC)

    question = "How many days of paid annual leave do employees receive?"
    acme_answer = await ask(client, acme, question)
    globex_answer = await ask(client, globex, question)  # same words, same corpus version

    assert globex_answer["cached"] is False
    assert "24 days" in acme_answer["answer"] and "12 days" in globex_answer["answer"]
    assert {c["filename"] for c in globex_answer["citations"]} == {"globex.md"}


async def test_cache_can_be_switched_off(
    client: AsyncClient, generator: CountingGenerator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "semantic_cache_enabled", False)
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    await ask(client, owner, LEAVE)
    assert (await ask(client, owner, LEAVE))["cached"] is False and generator.calls == 2


# --- Provider-reported usage and routing -------------------------------------------


async def test_openai_generator_asks_for_and_reads_token_usage() -> None:
    seen = {}
    body = (
        'data: {"choices":[{"delta":{"content":"Hi [1]"}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":812,"completion_tokens":9}}\n\n'
        "data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=body)

    generator = OpenAICompatibleGenerator(
        base_url="https://api.test/v1",
        api_key="k",
        model="chat-model",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    stats = GenerationStats()
    text = "".join(
        [f async for f in generator.stream(question="q", sources=[], history=[], stats=stats)]
    )

    assert text == "Hi [1]"
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert (stats.model, stats.prompt_tokens, stats.completion_tokens) == ("chat-model", 812, 9)


@pytest.mark.parametrize(
    ("question", "route"),
    [
        ("How many days of annual leave do we get?", "fast"),
        ("KB-3307", "fast"),
        ("Why is the carry-over limit five days?", "strong"),
        ("Compare the Starter and Team plans", "strong"),
        ("What is the meal limit? And who approves travel?", "strong"),
        ("Explain the escalation process step by step", "strong"),
        ("I am planning " + "a fairly long and winding question " * 6 + "what applies?", "strong"),
    ],
)
def test_choose_route(question: str, route: str) -> None:
    assert choose_route(question, []) == route


async def test_router_delegates_and_records_its_choice() -> None:
    fast, strong = (
        CountingGenerator("small", "quick [1]"),
        CountingGenerator("large", "thorough [1]"),
    )
    router = RoutingGenerator(fast=fast, strong=strong)

    easy, hard = GenerationStats(), GenerationStats()
    sources = [make_chunk("x")]
    a = "".join(
        [
            f
            async for f in router.stream(
                question="What is the limit?", sources=sources, history=[], stats=easy
            )
        ]
    )
    b = "".join(
        [
            f
            async for f in router.stream(
                question="Why is there a limit?", sources=sources, history=[], stats=hard
            )
        ]
    )

    assert (a.strip(), easy.route, easy.model) == ("quick [1]", "fast", "small")
    assert (b.strip(), hard.route, hard.model) == ("thorough [1]", "strong", "large")
    assert (fast.calls, strong.calls) == (1, 1)
