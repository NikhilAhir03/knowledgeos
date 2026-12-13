"""Turn a follow-up into a question that can be searched for on its own.

"And for contractors?" retrieves nothing useful: the subject is in the previous turn.
Before searching, a follow-up is rewritten into a standalone query. The answer
generator still receives the person's actual words, plus the history.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

import httpx

from app.core.config import get_settings
from app.core.http import ProviderError, post_json

History = Sequence[tuple[str, str]]


class QueryRewriter(Protocol):
    async def rewrite(self, question: str, history: History) -> str:
        """Return the query to search with. Must never raise: fall back to ``question``."""
        ...


class NoRewriter:
    async def rewrite(self, question: str, history: History) -> str:
        return question


_WORD = re.compile(r"[a-z0-9']+")
_REFERS_BACK = frozenset(
    {"it", "its", "they", "them", "their", "that", "those", "this", "these", "one", "ones"}
)
_CONTINUES = re.compile(r"^\s*(and|or|but|also|what about|how about|same for|then)\b", re.I)


class HeuristicRewriter:
    """No model: prepend the previous question when this one can't stand alone.

    A follow-up is judged dependent if it opens like a continuation ("and...",
    "what about..."), points back with a pronoun, or is very short. It is crude (it
    only looks one turn back) but it is free, instant, and measurably better than
    searching for the fragment as written. See the follow-up rows of the eval report.
    """

    short_question_words = 5

    def depends_on_context(self, question: str) -> bool:
        words = _WORD.findall(question.lower())
        return (
            bool(_CONTINUES.match(question))
            or any(word in _REFERS_BACK for word in words)
            or len(words) <= self.short_question_words
        )

    async def rewrite(self, question: str, history: History) -> str:
        previous = next((text for role, text in reversed(history) if role == "user"), None)
        if previous is None or not self.depends_on_context(question):
            return question
        return f"{previous} {question}"


_REWRITE_PROMPT = (
    "Rewrite the final user message as a single standalone search query, using the "
    "conversation only to resolve what it refers to. Keep every specific term. "
    "Reply with the query alone: no quotes, no explanation. If it is already "
    "standalone, repeat it unchanged."
)


class LLMRewriter:
    """Ask a (cheap) chat model for the standalone query."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._client = client or httpx.AsyncClient(timeout=20.0)

    async def rewrite(self, question: str, history: History) -> str:
        if not history:
            return question
        messages = [
            {"role": "system", "content": _REWRITE_PROMPT},
            *({"role": role, "content": content} for role, content in history),
            {"role": "user", "content": question},
        ]
        try:
            body = await post_json(
                self._client,
                self._url,
                json={"model": self._model, "messages": messages},
                api_key=self._api_key,
                attempts=2,
            )
            rewritten = str(body["choices"][0]["message"]["content"]).strip().strip('"')
        except (ProviderError, KeyError, IndexError, TypeError):
            return question  # a failed rewrite must not fail the chat
        # Guard against a model that answers the question instead of rewriting it.
        return rewritten if 0 < len(rewritten) <= 500 else question


@lru_cache
def get_rewriter() -> QueryRewriter:
    settings = get_settings()
    if settings.query_rewriter == "llm":
        model = settings.llm_fast_model or settings.llm_model
        assert model  # noqa: S101  (enforced by Settings validation)
        return LLMRewriter(
            base_url=settings.llm_api_base, api_key=settings.llm_api_key, model=model
        )
    return HeuristicRewriter() if settings.query_rewriter == "heuristic" else NoRewriter()
