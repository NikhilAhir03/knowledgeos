"""Turn a question and its sources into a streamed answer."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, Protocol

import httpx

from app.chat.prompt import NOT_FOUND_MESSAGE, build_messages
from app.core.config import get_settings
from app.core.http import RETRYABLE_STATUS, ProviderError
from app.retrieval.search import RetrievedChunk

History = Sequence[tuple[str, str]]


@dataclass(slots=True)
class GenerationStats:
    """Filled in by a generator as it runs, for the usage record."""

    model: str = ""
    route: str = "single"  # "single", or "fast" / "strong" when a router chose
    # Reported by the provider. None means it didn't say, and the caller estimates.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class AnswerGenerator(Protocol):
    name: str

    def stream(
        self,
        *,
        question: str,
        sources: Sequence[RetrievedChunk],
        history: History,
        stats: GenerationStats | None = None,
    ) -> AsyncIterator[str]:
        """Yield the answer as text fragments. Cite sources as ``[n]``."""
        ...


_WORD = re.compile(r"[a-z0-9]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "there",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
    }
)


class ExtractiveGenerator:
    """Answers by quoting the sentence in each source that best matches the question.

    No model and no API key, so the whole product runs offline and tests are exact.
    It cannot paraphrase, combine facts or follow a conversation: it is a stand-in for
    development, and the reason ``LLM_PROVIDER`` exists.
    """

    name = "extractive"
    max_quotes = 3

    async def stream(
        self,
        *,
        question: str,
        sources: Sequence[RetrievedChunk],
        history: History,
        stats: GenerationStats | None = None,
    ) -> AsyncIterator[str]:
        if stats is not None:
            stats.model = self.name
        terms = set(_WORD.findall(question.lower())) - _STOP_WORDS
        quotes: list[tuple[int, int, str]] = []  # (overlap, source number, sentence)
        for number, source in enumerate(sources, start=1):
            sentences = [s.strip() for s in _SENTENCE.split(source.content) if s.strip()]
            scored = [(len(terms & set(_WORD.findall(s.lower()))), s) for s in sentences]
            overlap, sentence = max(scored, key=lambda pair: pair[0], default=(0, ""))
            if overlap > 0:
                quotes.append((overlap, number, sentence[:300]))

        best = sorted(quotes, key=lambda quote: -quote[0])[: self.max_quotes]
        if not best:
            yield NOT_FOUND_MESSAGE
            return
        answer = " ".join(
            f"{sentence} [{number}]" for _, number, sentence in sorted(best, key=lambda q: q[1])
        )
        for fragment in re.findall(r"\S+\s*", answer):
            yield fragment


class OpenAICompatibleGenerator:
    """Any service that implements OpenAI's streaming ``POST /chat/completions``."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        temperature: float | None = None,
        report_usage: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._report_usage = report_usage
        self.name = model
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._temperature = temperature
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))

    async def stream(
        self,
        *,
        question: str,
        sources: Sequence[RetrievedChunk],
        history: History,
        stats: GenerationStats | None = None,
    ) -> AsyncIterator[str]:
        if stats is not None:
            stats.model = self._model
        payload: dict[str, object] = {
            "model": self._model,
            "messages": build_messages(question, sources, history),
            "stream": True,
        }
        if self._report_usage:
            # Adds one final event carrying token counts, so cost is exact, not estimated.
            payload["stream_options"] = {"include_usage": True}
        if self._temperature is not None:
            payload["temperature"] = self._temperature
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

        try:
            async with self._client.stream(
                "POST", self._url, json=payload, headers=headers
            ) as response:
                if not response.is_success:
                    body = (await response.aread()).decode(errors="replace")[:300]
                    raise ProviderError(
                        f"HTTP {response.status_code}: {body}",
                        retryable=response.status_code in RETRYABLE_STATUS,
                    )
                # Server-sent events: one JSON object per "data:" line, then "[DONE]".
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    usage = event.get("usage")
                    if usage and stats is not None:
                        stats.prompt_tokens = usage.get("prompt_tokens")
                        stats.completion_tokens = usage.get("completion_tokens")
                    for choice in event.get("choices") or []:
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield text
        except httpx.TransportError as exc:
            raise ProviderError(f"{type(exc).__name__}: {exc}", retryable=True) from exc


Route = Literal["fast", "strong"]

_NEEDS_REASONING = re.compile(
    r"\b(compare|comparison|differences?|differ|versus|vs|why|explain|summari[sz]e|"
    r"trade-?offs?|pros and cons|step by step|walk me through|implications?)\b",
    re.IGNORECASE,
)


def choose_route(question: str, sources: Sequence[RetrievedChunk]) -> Route:
    """Send lookups to the fast model and anything needing synthesis to the strong one.

    A question is treated as hard if it asks for reasoning ("why", "compare",
    "explain"), asks several things at once, or is long. Everything else is a lookup:
    the answer is a sentence sitting in one of the sources, which a small model
    handles as well as a large one at a fraction of the price.

    These are rules of thumb. Whether they are the right ones for a given pair of
    models is an empirical question: run the evals with each model and compare.
    """
    if _NEEDS_REASONING.search(question) or question.count("?") > 1:
        return "strong"
    return "strong" if len(question.split()) > 30 else "fast"


class RoutingGenerator:
    """Picks one of two generators per question."""

    name = "router"

    def __init__(
        self,
        *,
        fast: AnswerGenerator,
        strong: AnswerGenerator,
        choose: Callable[[str, Sequence[RetrievedChunk]], Route] = choose_route,
    ) -> None:
        self._generators: dict[Route, AnswerGenerator] = {"fast": fast, "strong": strong}
        self._choose = choose

    async def stream(
        self,
        *,
        question: str,
        sources: Sequence[RetrievedChunk],
        history: History,
        stats: GenerationStats | None = None,
    ) -> AsyncIterator[str]:
        route = self._choose(question, sources)
        if stats is not None:
            stats.route = route
        async for fragment in self._generators[route].stream(
            question=question, sources=sources, history=history, stats=stats
        ):
            yield fragment


@lru_cache
def get_generator() -> AnswerGenerator:
    settings = get_settings()
    if settings.llm_provider != "openai":
        return ExtractiveGenerator()
    assert settings.llm_model  # noqa: S101  (enforced by Settings validation)

    def openai(model: str) -> OpenAICompatibleGenerator:
        return OpenAICompatibleGenerator(
            base_url=settings.llm_api_base,
            api_key=settings.llm_api_key,
            model=model,
            temperature=settings.llm_temperature,
            report_usage=settings.llm_stream_usage,
        )

    if settings.llm_fast_model:
        return RoutingGenerator(
            fast=openai(settings.llm_fast_model), strong=openai(settings.llm_model)
        )
    return openai(settings.llm_model)
