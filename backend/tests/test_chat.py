import uuid
from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient

from app.api.routes import chat as chat_routes
from app.chat.prompt import NOT_FOUND_MESSAGE
from app.core.http import ProviderError
from tests.helpers import bearer, invite, join, parse_sse, signup, upload_and_ingest
from tests.test_retrieval import GLOBEX_DOC

CHAT = "/api/v1/chat"
CONVERSATIONS = "/api/v1/conversations"


async def ask(
    client: AsyncClient, tokens: dict, question: str, **body: object
) -> list[tuple[str, dict]]:
    response = await client.post(
        CHAT, json={"question": question, **body}, headers=bearer(tokens["access_token"])
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


def answer_text(events: list[tuple[str, dict]]) -> str:
    return "".join(data["text"] for event, data in events if event == "token")


class ScriptedGenerator:
    """Stands in for an LLM: records what it was given and replies with a fixed script."""

    name = "scripted"

    def __init__(self, fragments: list[str], fail_after: int | None = None) -> None:
        self.fragments = fragments
        self.fail_after = fail_after
        self.calls: list[dict] = []

    async def stream(self, **kwargs: object) -> AsyncIterator[str]:
        self.calls.append(kwargs)
        for index, fragment in enumerate(self.fragments):
            if self.fail_after is not None and index == self.fail_after:
                raise ProviderError("upstream went away", retryable=True)
            yield fragment


async def test_answer_streams_sources_then_tokens_then_done(client: AsyncClient) -> None:
    owner = await signup(client)
    document = await upload_and_ingest(client, owner["access_token"])

    events = await ask(client, owner, "How many days of annual leave do employees receive?")

    kinds = [event for event, _ in events]
    assert kinds[0] == "sources" and kinds[-1] == "done"
    assert set(kinds[1:-1]) == {"token"} and len(kinds) > 5  # really streamed in pieces

    sources = events[0][1]["sources"]
    assert [source["number"] for source in sources] == [1, 2, 3]
    assert sources[0]["heading"] == "Acme Handbook > Leave policy"
    assert sources[0]["document_id"] == document["id"]

    answer = answer_text(events)
    assert "24 days of paid annual leave" in answer and "[1]" in answer

    done = events[-1][1]
    assert done["grounded"] is True
    assert done["model"] == "extractive"
    assert done["citations"][0]["number"] == 1
    assert done["citations"][0]["filename"] == "handbook.md"
    assert done["citations"][0]["chunk_id"] == sources[0]["chunk_id"]
    assert done["conversation_id"] == events[0][1]["conversation_id"]


async def test_unanswerable_question_is_flagged_as_not_grounded(client: AsyncClient) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])

    events = await ask(client, owner, "Which zoo has pandas?")
    assert answer_text(events) == NOT_FOUND_MESSAGE
    assert events[-1][1]["grounded"] is False
    assert events[-1][1]["citations"] == []


async def test_chat_with_no_documents_still_answers_honestly(client: AsyncClient) -> None:
    owner = await signup(client)
    events = await ask(client, owner, "What is our leave policy?")
    assert events[0][1]["sources"] == []
    assert answer_text(events) == NOT_FOUND_MESSAGE


async def test_conversation_is_saved_and_continued(client: AsyncClient) -> None:
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])
    headers = bearer(owner["access_token"])

    first = await ask(client, owner, "How many days of annual leave do employees receive?")
    conversation_id = first[-1][1]["conversation_id"]
    second = await ask(
        client, owner, "When must expense claims be submitted?", conversation_id=conversation_id
    )
    assert second[-1][1]["conversation_id"] == conversation_id

    [listed] = (await client.get(CONVERSATIONS, headers=headers)).json()
    assert listed["id"] == conversation_id
    assert listed["title"] == "How many days of annual leave do employees receive?"

    detail = (await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=headers)).json()
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"] * 2
    assert detail["messages"][1]["content"] == answer_text(first)
    assert detail["messages"][1]["id"] == first[-1][1]["message_id"]
    assert detail["messages"][1]["citations"] == first[-1][1]["citations"]
    assert "30 days" in detail["messages"][3]["content"]


async def test_generator_receives_history_and_numbered_sources(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = ScriptedGenerator(["Leave is ", "24 days [1]", " and claims take 30 days [2][9]."])
    monkeypatch.setattr(chat_routes, "get_generator", lambda: generator)
    owner = await signup(client)
    await upload_and_ingest(client, owner["access_token"])

    first = await ask(client, owner, "annual leave days?")
    await ask(client, owner, "and expenses?", conversation_id=first[-1][1]["conversation_id"])

    assert generator.calls[0]["history"] == []
    assert generator.calls[1]["history"] == [
        ("user", "annual leave days?"),
        ("assistant", "Leave is 24 days [1] and claims take 30 days [2][9]."),
    ]
    assert generator.calls[1]["question"] == "and expenses?"
    assert len(generator.calls[1]["sources"]) == 3
    # [9] was never a source: it is dropped, not turned into a fake citation.
    assert [citation["number"] for citation in first[-1][1]["citations"]] == [1, 2]
    assert first[-1][1]["model"] == "scripted"


async def test_generation_failure_ends_the_stream_with_an_error_event(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = ScriptedGenerator(["Partial ", "answer ", "never finished"], fail_after=2)
    monkeypatch.setattr(chat_routes, "get_generator", lambda: generator)
    owner = await signup(client)

    events = await ask(client, owner, "anything")
    assert [event for event, _ in events] == ["sources", "token", "token", "error"]
    assert "upstream went away" not in str(events[-1][1])  # internals stay in the logs

    # The half-written answer was not saved as if it were complete.
    conversation_id = events[0][1]["conversation_id"]
    detail = (
        await client.get(
            f"{CONVERSATIONS}/{conversation_id}", headers=bearer(owner["access_token"])
        )
    ).json()
    assert [message["role"] for message in detail["messages"]] == ["user"]


async def test_answers_never_draw_on_another_tenants_documents(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    await upload_and_ingest(client, globex["access_token"], "globex.md", GLOBEX_DOC)

    events = await ask(client, acme, "What is the launch code?")
    assert {source["filename"] for source in events[0][1]["sources"]} == {"handbook.md"}
    assert "ZEBRA" not in str(events)

    theirs = await ask(client, globex, "What is the launch code?")
    assert "ZEBRA-99" in answer_text(theirs)  # the fact exists; Acme just can't reach it


async def test_conversations_are_private_to_their_user(client: AsyncClient) -> None:
    owner = await signup(client, email="owner@acme.test", organization_name="Acme")
    colleague = await join(client, await invite(client, owner["access_token"], "dev@acme.test"))
    outsider = await signup(client, email="owner@globex.test", organization_name="Globex")
    conversation_id = (await ask(client, owner, "hello there"))[-1][1]["conversation_id"]

    for other in (colleague, outsider):  # same org or not, it's not theirs
        headers = bearer(other["access_token"])
        assert (await client.get(CONVERSATIONS, headers=headers)).json() == []
        assert (
            await client.get(f"{CONVERSATIONS}/{conversation_id}", headers=headers)
        ).status_code == 404
        hijack = await client.post(
            CHAT, json={"question": "continue", "conversation_id": conversation_id}, headers=headers
        )
        assert hijack.status_code == 404

    detail = (
        await client.get(
            f"{CONVERSATIONS}/{conversation_id}", headers=bearer(owner["access_token"])
        )
    ).json()
    assert len(detail["messages"]) == 2  # nobody else's question was appended


async def test_chat_validates_input_before_streaming(client: AsyncClient) -> None:
    owner = await signup(client)
    headers = bearer(owner["access_token"])
    assert (await client.post(CHAT, json={"question": "hi"})).status_code == 401
    assert (await client.post(CHAT, json={"question": ""}, headers=headers)).status_code == 422
    unknown = await client.post(
        CHAT, json={"question": "hi", "conversation_id": str(uuid.uuid4())}, headers=headers
    )
    assert unknown.status_code == 404


async def test_long_first_question_becomes_a_truncated_title(client: AsyncClient) -> None:
    owner = await signup(client)
    await ask(client, owner, "word " * 60)
    [conversation] = (await client.get(CONVERSATIONS, headers=bearer(owner["access_token"]))).json()
    assert len(conversation["title"]) == 80 and conversation["title"].endswith("…")
