import re
from itertools import pairwise

import pytest

from app.ingestion.chunker import chunk_sections, estimate_tokens
from app.ingestion.parsers import Section


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


def _prose(paragraphs: int, sentences: int = 6) -> str:
    return "\n\n".join(
        " ".join(
            f"Paragraph {p} sentence {s} explains topic number {p * 100 + s} in detail."
            for s in range(sentences)
        )
        for p in range(paragraphs)
    )


def test_short_section_is_one_chunk_with_its_metadata() -> None:
    [chunk] = chunk_sections(
        [Section(text="Rotate passwords every 90 days.", page=3, heading="Security")],
        max_tokens=100,
        overlap_tokens=10,
    )
    assert chunk.text == "Rotate passwords every 90 days."
    assert (chunk.page, chunk.heading) == (3, "Security")
    assert chunk.token_count == estimate_tokens(chunk.text)


@pytest.mark.parametrize(("max_tokens", "overlap"), [(40, 0), (40, 12), (120, 30), (400, 60)])
def test_no_chunk_exceeds_the_budget(max_tokens: int, overlap: int) -> None:
    chunks = chunk_sections(
        [Section(text=_prose(12))], max_tokens=max_tokens, overlap_tokens=overlap
    )
    assert len(chunks) > 1
    assert max(chunk.token_count for chunk in chunks) <= max_tokens


def test_nothing_is_lost_and_order_is_kept() -> None:
    """Without overlap, the chunks concatenated are exactly the source's words."""
    text = _prose(10)
    chunks = chunk_sections([Section(text=text)], max_tokens=50, overlap_tokens=0)
    assert _words(" ".join(chunk.text for chunk in chunks)) == _words(text)


def test_overlap_repeats_the_tail_of_the_previous_chunk() -> None:
    chunks = chunk_sections(
        [Section(text=_prose(1, sentences=30))], max_tokens=60, overlap_tokens=20
    )
    assert len(chunks) > 2
    for previous, current in pairwise(chunks):
        first_sentence = current.text.split(". ")[0]
        assert first_sentence in previous.text  # carried over
        assert current.text != previous.text  # but the chunk still moves forward


def test_every_word_survives_with_overlap() -> None:
    text = _prose(8)
    chunks = chunk_sections([Section(text=text)], max_tokens=45, overlap_tokens=15)
    assert set(_words(text)) == set(_words(" ".join(chunk.text for chunk in chunks)))


def test_chunks_never_cross_a_section_boundary() -> None:
    sections = [
        Section(text="Alpha facts. " * 5, page=1),
        Section(text="Beta facts. " * 5, page=2),
    ]
    chunks = chunk_sections(sections, max_tokens=500, overlap_tokens=50)
    assert [chunk.page for chunk in chunks] == [1, 2]
    assert "Beta" not in chunks[0].text
    assert "Alpha" not in chunks[1].text


def test_prefers_paragraph_breaks() -> None:
    text = "First paragraph is here. It has two sentences.\n\nSecond paragraph follows it."
    chunks = chunk_sections([Section(text=text)], max_tokens=12, overlap_tokens=0)
    assert [chunk.text for chunk in chunks] == [
        "First paragraph is here. It has two sentences.",
        "Second paragraph follows it.",
    ]


def test_a_sentence_longer_than_a_chunk_is_split_on_words() -> None:
    text = " ".join(f"word{n}" for n in range(200))  # no punctuation at all
    chunks = chunk_sections([Section(text=text)], max_tokens=30, overlap_tokens=0)
    assert max(chunk.token_count for chunk in chunks) <= 30
    assert _words(" ".join(chunk.text for chunk in chunks)) == _words(text)


def test_a_single_word_longer_than_a_chunk_is_still_split() -> None:
    blob = "/".join(f"segment{n}" for n in range(300))  # one "word", ~600 tokens
    chunks = chunk_sections([Section(text=blob)], max_tokens=50, overlap_tokens=5)
    assert max(chunk.token_count for chunk in chunks) <= 50
    assert "".join(chunk.text for chunk in chunks).count("segment") >= 300


def test_chunking_is_deterministic() -> None:
    sections = [Section(text=_prose(9), heading="H")]
    first = chunk_sections(sections, max_tokens=70, overlap_tokens=20)
    second = chunk_sections(sections, max_tokens=70, overlap_tokens=20)
    assert first == second


def test_overlap_must_be_smaller_than_the_chunk() -> None:
    with pytest.raises(ValueError, match="smaller"):
        chunk_sections([Section(text="x")], max_tokens=50, overlap_tokens=50)
