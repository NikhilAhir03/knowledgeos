import uuid

import pytest
from httpx import AsyncClient

from app.chat.citations import cited_numbers, extract_citations
from app.retrieval.search import RetrievedChunk, reciprocal_rank_fusion
from tests.helpers import bearer, signup, upload_and_ingest

GLOBEX_DOC = """\
# Globex Handbook

## Leave policy

Globex employees receive 12 days of paid annual leave. The launch code is ZEBRA-99.
"""


def make_chunk(
    content: str, *, filename: str = "doc.md", page: int | None = None
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        filename=filename,
        ordinal=0,
        content=content,
        page=page,
        heading=None,
        score=0.0,
        vector_rank=None,
        keyword_rank=None,
    )


async def search(client: AsyncClient, tokens: dict, query: str, **body: object) -> list[dict]:
    response = await client.post(
        "/api/v1/search", json={"query": query, **body}, headers=bearer(tokens["access_token"])
    )
    assert response.status_code == 200, response.text
    return response.json()


# --- Rank fusion (pure) ---------------------------------------------------------


def test_rrf_rewards_agreement_between_retrievers() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["c", "a", "d"]], k=60)
    assert [item for item, _ in fused] == ["a", "c", "b", "d"]
    scores = dict(fused)
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["d"] == pytest.approx(1 / 63)


def test_rrf_handles_empty_and_single_lists() -> None:
    assert reciprocal_rank_fusion([[], []], k=60) == []
    assert [item for item, _ in reciprocal_rank_fusion([["x", "y"], []], k=60)] == ["x", "y"]


# --- Citations (pure) -----------------------------------------------------------


def test_cited_numbers_dedupes_groups_and_drops_invented_sources() -> None:
    answer = "Leave is 24 days [2]. It carries over [1, 2][3]. Also [7] and [0] and [abc]."
    assert cited_numbers(answer, source_count=3) == [2, 1, 3]


def test_extract_citations_points_at_the_right_chunks() -> None:
    sources = [
        make_chunk("alpha " * 100, filename="a.md", page=4),
        make_chunk("beta", filename="b.md"),
    ]
    [citation] = extract_citations("Only the second one matters [2].", sources)
    assert citation["number"] == 2
    assert citation["filename"] == "b.md"
    assert citation["chunk_id"] == str(sources[1].chunk_id)
    long = extract_citations("[1]", sources)[0]
    assert long["page"] == 4
    assert len(long["snippet"]) <= 241 and long["snippet"].endswith("…")


# --- Hybrid search (database) ----------------------------------------------------


async def test_search_finds_the_right_section_and_reports_both_ranks(client: AsyncClient) -> None:
    acme = await signup(client)
    await upload_and_ingest(client, acme["access_token"])

    hits = await search(client, acme, "how many days of annual leave do employees get")
    top = hits[0]
    assert top["heading"] == "Acme Handbook > Leave policy"
    assert "24 days" in top["content"]
    assert top["filename"] == "handbook.md"
    assert top["vector_rank"] == 1 and top["keyword_rank"] == 1
    assert [hit["score"] for hit in hits] == sorted((hit["score"] for hit in hits), reverse=True)


async def test_keyword_search_catches_an_exact_identifier(client: AsyncClient) -> None:
    acme = await signup(client)
    await upload_and_ingest(client, acme["access_token"])

    hits = await search(client, acme, "ERR-4012")
    assert hits[0]["heading"] == "Acme Handbook > Security"
    assert hits[0]["keyword_rank"] == 1


async def test_question_words_missing_from_the_text_do_not_block_keyword_matches(
    client: AsyncClient,
) -> None:
    """OR semantics: "reimbursed" matches even though "kindly" and "tell" appear nowhere."""
    acme = await signup(client)
    await upload_and_ingest(client, acme["access_token"])

    hits = await search(client, acme, "kindly tell me how meals get reimbursed")
    assert hits[0]["heading"] == "Acme Handbook > Expenses"
    assert hits[0]["keyword_rank"] == 1


async def test_search_never_returns_another_tenants_chunks(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    await upload_and_ingest(client, globex["access_token"], "globex.md", GLOBEX_DOC)

    # A query that matches both tenants' leave sections, and one aimed squarely at
    # Globex's secret. Ask for far more results than either tenant has chunks.
    for query in ("paid annual leave days", "launch code ZEBRA-99"):
        acme_hits = await search(client, acme, query, top_k=50)
        globex_hits = await search(client, globex, query, top_k=50)
        assert {hit["filename"] for hit in acme_hits} == {"handbook.md"}
        assert {hit["filename"] for hit in globex_hits} == {"globex.md"}
        assert not any("ZEBRA" in hit["content"] or "Globex" in hit["content"] for hit in acme_hits)
    assert len(acme_hits) == 3 and len(globex_hits) == 1  # every chunk, and only their own
    # Globex's chunk is the best match for that last query. If it had been considered
    # at all (and merely hidden afterwards), Acme's ranks would start at 2.
    assert sorted(hit["vector_rank"] for hit in acme_hits) == [1, 2, 3]


async def test_document_filter_cannot_reach_into_another_tenant(client: AsyncClient) -> None:
    acme = await signup(client, email="owner@acme.test", organization_name="Acme")
    globex = await signup(client, email="owner@globex.test", organization_name="Globex")
    await upload_and_ingest(client, acme["access_token"])
    globex_doc = await upload_and_ingest(client, globex["access_token"], "globex.md", GLOBEX_DOC)

    hits = await search(client, acme, "launch code", document_ids=[globex_doc["id"]])
    assert hits == []


async def test_document_filter_restricts_results(client: AsyncClient) -> None:
    acme = await signup(client)
    await upload_and_ingest(client, acme["access_token"])
    other = await upload_and_ingest(
        client, acme["access_token"], "travel.txt", "Annual leave for travel must be booked early."
    )

    hits = await search(client, acme, "annual leave", document_ids=[other["id"]])
    assert {hit["filename"] for hit in hits} == {"travel.txt"}


async def test_search_with_no_documents_is_empty(client: AsyncClient) -> None:
    acme = await signup(client)
    assert await search(client, acme, "anything at all") == []


async def test_search_requires_auth_and_a_query(client: AsyncClient) -> None:
    acme = await signup(client)
    assert (await client.post("/api/v1/search", json={"query": "x"})).status_code == 401
    blank = await client.post(
        "/api/v1/search", json={"query": "   "}, headers=bearer(acme["access_token"])
    )
    assert blank.status_code == 422
