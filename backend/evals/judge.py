"""An optional LLM judge for faithfulness: is the answer supported by what it cites?

String checks can tell that an answer mentions "24 days". They can't tell whether a
fluent paragraph is actually backed by its sources. A second model can, imperfectly.
Use its score to compare two versions of the system, not as an absolute truth.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

import httpx

from app.chat.prompt import format_sources
from app.core.http import post_json
from app.retrieval.search import RetrievedChunk

_PROMPT = """You are grading a question-answering system.

Given a question, the sources the answer cited, and the answer, decide how much of the
answer is directly supported by those sources. Ignore style. Reply with JSON only:
{"supported": <number from 0 to 1>, "reason": "<one sentence>"}"""


class LLMJudge:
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
        self._client = client or httpx.AsyncClient(timeout=60.0)

    async def faithfulness(
        self, question: str, answer: str, cited: Sequence[RetrievedChunk]
    ) -> float:
        body = await post_json(
            self._client,
            self._url,
            json={
                "model": self._model,
                "messages": [
                    {"role": "system", "content": _PROMPT},
                    {
                        "role": "user",
                        "content": f"Question: {question}\n\nSources:\n{format_sources(cited)}"
                        f"\n\nAnswer: {answer}",
                    },
                ],
            },
            api_key=self._api_key,
        )
        text = str(body["choices"][0]["message"]["content"])
        match = re.search(r"\{.*\}", text, re.DOTALL)  # tolerate ```json fences and chatter
        try:
            score = float(json.loads(match.group(0))["supported"]) if match else 0.0
        except (ValueError, KeyError, TypeError):
            score = 0.0  # an unparseable verdict counts against the answer, not for it
        return min(max(score, 0.0), 1.0)
