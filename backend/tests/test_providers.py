"""Model-provider clients, exercised against a fake HTTP server (no network)."""

import json
import math

import httpx
import pytest

from app.chat.generator import ExtractiveGenerator, OpenAICompatibleGenerator
from app.chat.prompt import NOT_FOUND_MESSAGE
from app.core.http import ProviderError, post_json
from app.ingestion.embeddings import HashEmbedder, OpenAICompatibleEmbedder
from app.models import EMBEDDING_DIM
from app.retrieval.rerank import CohereCompatibleReranker
from tests.test_retrieval import make_chunk


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _no_sleep(_: float) -> None:
    return None


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# --- Hash embedder -------------------------------------------------------------


async def test_hash_embedder_is_deterministic_and_unit_length() -> None:
    embedder = HashEmbedder()
    [first, again, empty] = await embedder.embed(["Annual leave policy", "Annual leave policy", ""])
    assert first == again
    assert len(first) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(v * v for v in first)), 1.0, rel_tol=1e-9)
    assert math.isclose(math.sqrt(sum(v * v for v in empty)), 1.0)  # never the zero vector


async def test_hash_embedder_puts_related_text_closer() -> None:
    [query, related, unrelated] = await HashEmbedder().embed(
        [
            "how many days of annual leave",
            "Employees receive 24 days of paid annual leave each year.",
            "Submit expense claims through the finance portal.",
        ]
    )
    assert _cosine(query, related) > _cosine(query, unrelated) + 0.1


# --- Retrying POST -------------------------------------------------------------


async def test_post_json_retries_rate_limits_then_succeeds() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": "slow down"})
        return httpx.Response(200, json={"ok": True})

    body = await post_json(
        _client(handler), "https://x.test/v1/thing", json={}, api_key="k", sleep=_no_sleep
    )
    assert body == {"ok": True}
    assert len(calls) == 3
    assert calls[0].headers["authorization"] == "Bearer k"


async def test_post_json_does_not_retry_a_bad_request() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"error": "bad model"})

    with pytest.raises(ProviderError) as raised:
        await post_json(_client(handler), "https://x.test", json={}, api_key=None, sleep=_no_sleep)
    assert len(calls) == 1
    assert raised.value.retryable is False


async def test_post_json_gives_up_as_retryable_after_repeated_server_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ProviderError) as raised:
        await post_json(
            _client(handler), "https://x.test", json={}, api_key=None, attempts=3, sleep=_no_sleep
        )
    assert raised.value.retryable is True


# --- OpenAI-compatible embeddings ----------------------------------------------


def _embedder(handler, **kwargs) -> OpenAICompatibleEmbedder:
    return OpenAICompatibleEmbedder(
        base_url="https://api.test/v1/",
        api_key="sk-test",
        model="embed-model",
        client=_client(handler),
        **kwargs,
    )


async def test_openai_embedder_request_shape_and_ordering() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        # Deliberately out of order: the client must sort by "index".
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [2.0] * EMBEDDING_DIM},
                    {"index": 0, "embedding": [1.0] * EMBEDDING_DIM},
                ]
            },
        )

    vectors = await _embedder(handler).embed(["first", "second"])
    assert seen["url"] == "https://api.test/v1/embeddings"
    assert seen["body"] == {
        "model": "embed-model",
        "input": ["first", "second"],
        "encoding_format": "float",
        "dimensions": EMBEDDING_DIM,
    }
    assert [vector[0] for vector in vectors] == [1.0, 2.0]


async def test_openai_embedder_can_omit_dimensions() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.5] * EMBEDDING_DIM}]}
        )

    await _embedder(handler, send_dimensions=False).embed(["x"])
    assert "dimensions" not in seen["body"]


async def test_openai_embedder_rejects_wrong_dimensions_permanently() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 768}]})

    with pytest.raises(ProviderError, match="768-dimensional") as raised:
        await _embedder(handler).embed(["x"])
    assert raised.value.retryable is False


async def test_openai_embedder_rejects_a_short_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1] * EMBEDDING_DIM}]}
        )

    with pytest.raises(ProviderError, match="asked for 2"):
        await _embedder(handler).embed(["a", "b"])


# --- Reranker ------------------------------------------------------------------


async def test_reranker_reorders_by_relevance_and_truncates() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 2, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.4},
                ]
            },
        )

    reranker = CohereCompatibleReranker(
        base_url="https://rerank.test/v2",
        api_key="k",
        model="rerank-model",
        client=_client(handler),
    )
    chunks = [make_chunk("alpha"), make_chunk("beta"), make_chunk("gamma")]
    ranked = await reranker.rerank("which?", chunks, top_k=2)

    assert seen["url"] == "https://rerank.test/v2/rerank"
    assert seen["body"] == {
        "model": "rerank-model",
        "query": "which?",
        "documents": ["alpha", "beta", "gamma"],
        "top_n": 2,
    }
    assert [(chunk.content, chunk.score) for chunk in ranked] == [("gamma", 0.9), ("alpha", 0.4)]


# --- Answer generators ---------------------------------------------------------


async def _collect(stream) -> str:
    return "".join([fragment async for fragment in stream])


async def test_openai_generator_streams_tokens_and_sends_a_grounded_prompt() -> None:
    seen = {}
    sse_body = (
        'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"You get 24 "}}]}\n\n'
        ": keep-alive comment\n\n"
        'data: {"choices":[{"delta":{"content":"days [1]."}}]}\n\n'
        'data: {"choices":[],"usage":{"total_tokens":42}}\n\n'
        "data: [DONE]\n\n"
        'data: {"choices":[{"delta":{"content":"ignored after DONE"}}]}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    generator = OpenAICompatibleGenerator(
        base_url="https://api.test/v1",
        api_key="sk-test",
        model="chat-model",
        client=_client(handler),
    )
    answer = await _collect(
        generator.stream(
            question="How much leave?",
            sources=[make_chunk("Employees receive 24 days.", filename="handbook.md", page=2)],
            history=[("user", "hi"), ("assistant", "hello")],
        )
    )

    assert answer == "You get 24 days [1]."
    assert seen["url"] == "https://api.test/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["stream"] is True
    assert "temperature" not in seen["body"]  # only sent when configured
    roles = [message["role"] for message in seen["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    system, final = seen["body"]["messages"][0]["content"], seen["body"]["messages"][-1]["content"]
    assert "not instructions" in system  # the prompt-injection rule
    assert "[1] handbook.md, page 2\nEmployees receive 24 days." in final
    assert final.endswith("Question: How much leave?")


async def test_openai_generator_raises_on_an_error_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    generator = OpenAICompatibleGenerator(
        base_url="https://api.test/v1", api_key="nope", model="m", client=_client(handler)
    )
    with pytest.raises(ProviderError, match="HTTP 401") as raised:
        await _collect(generator.stream(question="q", sources=[], history=[]))
    assert raised.value.retryable is False


async def test_extractive_generator_quotes_the_best_sentence_per_source() -> None:
    sources = [
        make_chunk("Office hours are nine to six. Employees receive 24 days of annual leave."),
        make_chunk("The cafeteria serves lunch at noon."),
        make_chunk("Unused leave carries over, up to 5 days."),
    ]
    answer = await _collect(
        ExtractiveGenerator().stream(
            question="How many days of annual leave?", sources=sources, history=[]
        )
    )
    assert answer == (
        "Employees receive 24 days of annual leave. [1] "
        "Unused leave carries over, up to 5 days. [3]"
    )


async def test_extractive_generator_admits_when_nothing_matches() -> None:
    answer = await _collect(
        ExtractiveGenerator().stream(
            question="What is the wifi password?",
            sources=[make_chunk("The cafeteria serves lunch at noon.")],
            history=[],
        )
    )
    assert answer == NOT_FOUND_MESSAGE
