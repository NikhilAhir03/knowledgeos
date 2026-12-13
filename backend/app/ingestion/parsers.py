"""Turn an uploaded file into sections of plain text with their page or heading.

Parsing is CPU-bound and synchronous; the pipeline runs it in a thread.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePath

from docx import Document as DocxDocument
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.core.errors import UnsupportedDocumentError


class DocumentKind(StrEnum):
    TEXT = "text"
    MARKDOWN = "markdown"
    PDF = "pdf"
    DOCX = "docx"


class UnreadableDocumentError(Exception):
    """The file is corrupt, encrypted, or has no extractable text. Retrying won't help."""


@dataclass(frozen=True, slots=True)
class Section:
    text: str
    page: int | None = None  # 1-based, PDFs only
    heading: str | None = None  # e.g. "Guide > Install"


_EXTENSIONS = {
    ".txt": DocumentKind.TEXT,
    ".md": DocumentKind.MARKDOWN,
    ".markdown": DocumentKind.MARKDOWN,
    ".pdf": DocumentKind.PDF,
    ".docx": DocumentKind.DOCX,
}
_MAGIC = {DocumentKind.PDF: b"%PDF-", DocumentKind.DOCX: b"PK\x03\x04"}


def detect_kind(filename: str, data: bytes) -> DocumentKind:
    """Decide the file type from its extension, then check the bytes agree."""
    kind = _EXTENSIONS.get(PurePath(filename).suffix.lower())
    if kind is None:
        raise UnsupportedDocumentError()
    magic = _MAGIC.get(kind)
    if magic is not None and not data.startswith(magic):
        raise UnsupportedDocumentError(f"This file isn't a valid {kind.value.upper()} document.")
    if magic is None and b"\x00" in data[:8192]:
        raise UnsupportedDocumentError("This looks like a binary file, not text.")
    return kind


def clean_text(text: str) -> str:
    """Normalise whitespace and drop NUL bytes (Postgres text columns reject them)."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def parse_document(data: bytes, kind: DocumentKind) -> list[Section]:
    """Return the document's non-empty sections, in reading order."""
    parser = {
        DocumentKind.TEXT: _parse_text,
        DocumentKind.MARKDOWN: _parse_markdown,
        DocumentKind.PDF: _parse_pdf,
        DocumentKind.DOCX: _parse_docx,
    }[kind]
    sections = [
        Section(text=cleaned, page=section.page, heading=section.heading)
        for section in parser(data)
        if (cleaned := clean_text(section.text))
    ]
    if not sections:
        raise UnreadableDocumentError(
            "No text could be extracted. If this is a scanned document, it needs OCR first."
        )
    return sections


def _decode(data: bytes) -> str:
    return data.decode("utf-8-sig", errors="replace")


def _parse_text(data: bytes) -> list[Section]:
    return [Section(text=_decode(data))]


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


class _HeadingPath:
    """Tracks the current position in a heading hierarchy: "Guide > Install > Linux"."""

    def __init__(self) -> None:
        self._levels: list[tuple[int, str]] = []

    def enter(self, level: int, title: str) -> None:
        while self._levels and self._levels[-1][0] >= level:
            self._levels.pop()
        self._levels.append((level, title))

    @property
    def path(self) -> str | None:
        return " > ".join(title for _, title in self._levels)[:500] or None


def _parse_markdown(data: bytes) -> list[Section]:
    sections: list[Section] = []
    headings = _HeadingPath()
    body: list[str] = []
    in_fence = False

    def flush() -> None:
        if any(line.strip() for line in body):
            sections.append(Section(text="\n".join(body), heading=headings.path))
        body.clear()

    for line in _decode(data).splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            flush()
            headings.enter(len(match.group(1)), match.group(2))
        else:
            body.append(line)
    flush()
    return sections


def _parse_pdf(data: bytes) -> list[Section]:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnreadableDocumentError("This PDF is password-protected.")
        return [
            Section(text=page.extract_text() or "", page=number)
            for number, page in enumerate(reader.pages, start=1)
        ]
    except UnreadableDocumentError:
        raise
    except (PyPdfError, ValueError, KeyError, RecursionError) as exc:
        raise UnreadableDocumentError(f"This PDF couldn't be read: {exc}") from exc


def _docx_heading_level(paragraph: Paragraph) -> int | None:
    style = (paragraph.style.name or "") if paragraph.style is not None else ""
    if style == "Title":
        return 1
    match = re.fullmatch(r"Heading (\d)", style)
    return int(match.group(1)) + 1 if match else None


def _docx_table_text(table: Table) -> str:
    rows = (" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows)
    return "\n".join(row for row in rows if row.strip(" |"))


def _parse_docx(data: bytes) -> list[Section]:
    try:
        document = DocxDocument(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several unrelated types on bad files
        raise UnreadableDocumentError(f"This Word document couldn't be read: {exc}") from exc

    sections: list[Section] = []
    headings = _HeadingPath()
    body: list[str] = []

    def flush() -> None:
        if body:
            sections.append(Section(text="\n\n".join(body), heading=headings.path))
        body.clear()

    for block in document.iter_inner_content():  # paragraphs and tables, in order
        if isinstance(block, Table):
            body.append(_docx_table_text(block))
            continue
        text = block.text.strip()
        if not text:
            continue
        level = _docx_heading_level(block)
        if level is not None:
            flush()
            headings.enter(level, text)
        else:
            body.append(text)
    flush()
    return sections
