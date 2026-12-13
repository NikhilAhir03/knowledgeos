"""Split parsed sections into chunks sized for embedding and retrieval.

Rules, in order of priority:

1. A chunk never exceeds ``max_tokens``.
2. A chunk never crosses a section boundary, so its page and heading are exact.
3. Splits fall on paragraph breaks where possible, then sentence ends, then words.
4. Consecutive chunks of one section share up to ``overlap_tokens`` of trailing
   text, so a fact that straddles a split is still whole in one of them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.ingestion.parsers import Section

_TOKEN = re.compile(r"\w+|[^\w\s]")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def estimate_tokens(text: str) -> int:
    """Approximate a model's token count as words plus punctuation marks.

    Real tokenizers are model-specific. This estimate tracks them closely enough for
    budgeting English prose, and the default budget leaves a wide margin below any
    embedding model's input limit.
    """
    return len(_TOKEN.findall(text))


@dataclass(frozen=True, slots=True)
class ChunkPiece:
    text: str
    page: int | None
    heading: str | None
    token_count: int


@dataclass(frozen=True, slots=True)
class _Unit:
    """The smallest thing the packer moves around: a paragraph, sentence, or word run."""

    text: str
    paragraph: int  # units of one paragraph are rejoined with a space
    tokens: int


def _split_long_word(word: str, max_tokens: int) -> Iterable[str]:
    """A single "word" over budget, such as a long URL or an encoded blob."""
    matches = list(_TOKEN.finditer(word))
    for start in range(0, len(matches), max_tokens):
        group = matches[start : start + max_tokens]
        yield word[group[0].start() : group[-1].end()]


def _split_words(text: str, max_tokens: int) -> Iterable[str]:
    """Last resort for a "sentence" longer than a whole chunk (tables, minified text)."""
    words: list[str] = []
    tokens = 0
    pieces = (
        piece
        for word in text.split()
        for piece in (
            [word] if estimate_tokens(word) <= max_tokens else _split_long_word(word, max_tokens)
        )
    )
    for word in pieces:
        word_tokens = max(estimate_tokens(word), 1)
        if words and tokens + word_tokens > max_tokens:
            yield " ".join(words)
            words, tokens = [], 0
        words.append(word)
        tokens += word_tokens
    if words:
        yield " ".join(words)


def _units(text: str, max_tokens: int) -> list[_Unit]:
    units: list[_Unit] = []
    for index, paragraph in enumerate(_PARAGRAPH_BREAK.split(text)):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if estimate_tokens(paragraph) <= max_tokens:
            pieces: Iterable[str] = [paragraph]
        else:
            pieces = (
                part
                for sentence in _SENTENCE_END.split(paragraph)
                for part in (
                    [sentence]
                    if estimate_tokens(sentence) <= max_tokens
                    else _split_words(sentence, max_tokens)
                )
            )
        units.extend(
            _Unit(text=piece, paragraph=index, tokens=estimate_tokens(piece))
            for piece in pieces
            if piece.strip()
        )
    return units


def _join(units: Sequence[_Unit]) -> str:
    parts: list[str] = []
    for index, unit in enumerate(units):
        if index:
            parts.append(" " if units[index - 1].paragraph == unit.paragraph else "\n\n")
        parts.append(unit.text)
    return "".join(parts)


def _pack(units: Sequence[_Unit], max_tokens: int, overlap_tokens: int) -> list[str]:
    chunks: list[str] = []
    current: list[_Unit] = []
    current_tokens = 0
    for unit in units:
        if current and current_tokens + unit.tokens > max_tokens:
            chunks.append(_join(current))
            # Carry the tail of the finished chunk into the next one as overlap.
            tail: list[_Unit] = []
            tail_tokens = 0
            for previous in reversed(current):
                if tail_tokens + previous.tokens > overlap_tokens:
                    break
                tail.insert(0, previous)
                tail_tokens += previous.tokens
            if tail_tokens + unit.tokens > max_tokens:
                tail, tail_tokens = [], 0  # the overlap must never crowd out new text
            current, current_tokens = tail, tail_tokens
        current.append(unit)
        current_tokens += unit.tokens
    if current:
        chunks.append(_join(current))
    return chunks


def chunk_sections(
    sections: Sequence[Section], *, max_tokens: int, overlap_tokens: int
) -> list[ChunkPiece]:
    if overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens must be smaller than max_tokens")
    return [
        ChunkPiece(
            text=text,
            page=section.page,
            heading=section.heading,
            token_count=estimate_tokens(text),
        )
        for section in sections
        for text in _pack(_units(section.text, max_tokens), max_tokens, overlap_tokens)
    ]
