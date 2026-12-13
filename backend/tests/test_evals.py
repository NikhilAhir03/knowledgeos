"""The quality gate, plus unit tests for the pieces it is built from."""

import json

import httpx
import pytest
from httpx import AsyncClient

from app.chat.generator import ExtractiveGenerator
from app.chat.rewrite import HeuristicRewriter, LLMRewriter, NoRewriter
from app.db.session import get_sessionmaker
from evals.judge import LLMJudge
from evals.runner import (
    Report,
    RetrievalScore,
    check_thresholds,
    create_eval_tenant,
    format_report,
    load_cases,
    run_evaluation,
)
from tests.helpers import bearer, parse_sse, signup, upload_and_ingest
from tests.test_retrieval import make_chunk


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_quality_gate() -> None:
    """Runs the whole eval set through the real pipeline and enforces the thresholds.

    If this fails, a change made retrieval or answers measurably worse. Print the
    report with ``python -m evals`` to see where.
    """
    sessions = get_sessionmaker()
    auth = await create_eval_tenant(sessions)
    report = await run_evaluation(sessions, auth, generator=ExtractiveGenerator())

    assert check_thresholds(report) == [], format_report(report)
    scores = report.retrieval
    # The two claims the README makes about this system, kept honest by the build:
    assert scores["hybrid"]["all"].mrr >= scores["vector only"]["all"].mrr
    assert scores["hybrid"]["all"].mrr >= scores["keyword only"]["all"].mrr
    assert (
        scores["hybrid"]["followup"].recall_at_k
        > scores["hybrid, no rewrite"]["followup"].recall_at_k
    )


def test_dataset_is_well_formed() -> None:
    cases = load_cases()
    assert len({case.id for case in cases}) == len(cases) >= 40
    for case in cases:
        assert case.answerable == (case.type != "unanswerable"), case.id
        assert (case.type == "followup") == bool(case.history), case.id
        assert case.facts or not case.answerable, case.id


def test_retrieval_score_from_ranks() -> None:
    score = RetrievalScore.from_ranks([1, 2, None, 4])
    assert score.questions == 4
    assert score.hit_at_1 == 0.25
    assert score.recall_at_3 == 0.5
    assert score.recall_at_k == 0.75
    assert score.mrr == pytest.approx((1 + 1 / 2 + 1 / 4) / 4)
    assert RetrievalScore.from_ranks([]) == RetrievalScore()


def test_check_thresholds_reports_each_miss() -> None:
    report = Report(k=6, embedder="hash", generator="x")
    report.retrieval = {"hybrid": {"all": RetrievalScore(questions=10, recall_at_k=0.7, mrr=0.9)}}
    failures = check_thresholds(
        report,
        {"minimums": {"retrieval.hybrid.all.recall_at_k": 0.9, "retrieval.hybrid.all.mrr": 0.8}},
    )
    assert failures == ["retrieval.hybrid.all.recall_at_k = 0.700, below the minimum of 0.900"]


# --- Query rewriting -------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "dependent"),
    [
        ("And how many carry over?", True),
        ("What about Enterprise?", True),
        ("Does it apply to contractors as well as employees?", True),
        ("For how long?", True),
        ("How many days of sick leave do employees have each year?", False),
    ],
)
def test_heuristic_spots_questions_that_need_context(question: str, dependent: bool) -> None:
    assert HeuristicRewriter().depends_on_context(question) is dependent


async def test_heuristic_rewriter_prepends_the_previous_question() -> None:
    history = [("user", "How much annual leave do we get?"), ("assistant", "24 days [1].")]
    rewriter = HeuristicRewriter()
    assert await rewriter.rewrite("And how many carry over?", history) == (
        "How much annual leave do we get? And how many carry over?"
    )
    standalone = "How many days of sick leave do employees have each year?"
    assert await rewriter.rewrite(standalone, history) == standalone
    assert await rewriter.rewrite("And then?", []) == "And then?"  # nothing to lean on
    assert await NoRewriter().rewrite("And then?", history) == "And then?"


async def test_llm_rewriter_sends_the_conversation_and_uses_the_reply() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '"annual leave carry over limit"'}}]}
        )

    rewriter = LLMRewriter(
        base_url="https://api.test/v1", api_key="k", model="small", client=_client(handler)
    )
    history = [("user", "How much annual leave?"), ("assistant", "24 days [1].")]
    assert await rewriter.rewrite("And carry over?", history) == "annual leave carry over limit"
    assert [m["role"] for m in seen["body"]["messages"]] == ["system", "user", "assistant", "user"]
    assert seen["body"]["model"] == "small"
    assert "stream" not in seen["body"]


async def test_llm_rewriter_falls_back_to_the_question_on_any_failure() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "nope"})

    def rambling(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "x" * 900}}]})

    history = [("user", "a"), ("assistant", "b")]
    for handler in (broken, rambling):
        rewriter = LLMRewriter(
            base_url="https://api.test/v1", api_key="k", model="m", client=_client(handler)
        )
        assert await rewriter.rewrite("And carry over?", history) == "And carry over?"


async def test_chat_searches_with_the_rewritten_follow_up(client: AsyncClient) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    headers = bearer(owner["access_token"])

    first = parse_sse(
        (
            await client.post(
                "/api/v1/chat",
                json={"question": "How many days of annual leave do employees receive?"},
                headers=headers,
            )
        ).text
    )
    assert first[0][1]["search_query"] == "How many days of annual leave do employees receive?"

    follow_up = parse_sse(
        (
            await client.post(
                "/api/v1/chat",
                json={
                    "question": "And how many carry over?",
                    "conversation_id": first[0][1]["conversation_id"],
                },
                headers=headers,
            )
        ).text
    )
    assert follow_up[0][1]["search_query"] == (
        "How many days of annual leave do employees receive? And how many carry over?"
    )
    assert follow_up[0][1]["sources"][0]["heading"] == "Acme Handbook > Leave policy"


# --- LLM judge --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"supported": 0.75, "reason": "mostly"}', 0.75),
        ('```json\n{"supported": 1, "reason": "all of it"}\n```', 1.0),
        ('{"supported": 7}', 1.0),  # clamped
        ("I think it is fine.", 0.0),  # unparseable counts against the answer
    ],
)
async def test_judge_parses_the_verdict(reply: str, expected: float) -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    judge = LLMJudge(
        base_url="https://api.test/v1", api_key="k", model="judge", client=_client(handler)
    )
    score = await judge.faithfulness(
        "How much leave?", "24 days [1].", [make_chunk("24 days of leave.")]
    )
    assert score == expected
    assert "[1] doc.md\n24 days of leave." in seen["body"]["messages"][1]["content"]
