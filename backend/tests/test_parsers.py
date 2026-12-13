import io

import pytest
from docx import Document as DocxDocument

from app.core.errors import UnsupportedDocumentError
from app.ingestion.parsers import (
    DocumentKind,
    Section,
    UnreadableDocumentError,
    clean_text,
    detect_kind,
    parse_document,
)
from tests.helpers import HANDBOOK, make_pdf


def test_markdown_sections_carry_their_heading_path() -> None:
    sections = parse_document(HANDBOOK.encode(), DocumentKind.MARKDOWN)
    assert [section.heading for section in sections] == [
        "Acme Handbook > Leave policy",
        "Acme Handbook > Expenses",
        "Acme Handbook > Security",
    ]
    assert sections[0].text.startswith("Employees receive 24 days")
    assert "#" not in "".join(section.text for section in sections)


def test_markdown_heading_levels_pop_correctly() -> None:
    text = "# A\nintro\n## B\nb body\n### C\nc body\n## D\nd body\n# E\ne body"
    sections = parse_document(text.encode(), DocumentKind.MARKDOWN)
    assert [(s.heading, s.text) for s in sections] == [
        ("A", "intro"),
        ("A > B", "b body"),
        ("A > B > C", "c body"),
        ("A > D", "d body"),
        ("E", "e body"),
    ]


def test_markdown_ignores_hashes_inside_code_fences() -> None:
    text = "# Setup\n\n```bash\n# not a heading\npip install x\n```\n\nDone."
    [section] = parse_document(text.encode(), DocumentKind.MARKDOWN)
    assert section.heading == "Setup"
    assert "# not a heading" in section.text


def test_pdf_sections_carry_page_numbers() -> None:
    pdf = make_pdf(["Leave policy: 24 days per year.", "Expense claims within 30 days."])
    sections = parse_document(pdf, DocumentKind.PDF)
    assert sections == [
        Section(text="Leave policy: 24 days per year.", page=1),
        Section(text="Expense claims within 30 days.", page=2),
    ]


def test_pdf_without_text_is_unreadable_not_empty() -> None:
    with pytest.raises(UnreadableDocumentError, match="OCR"):
        parse_document(make_pdf(["", ""]), DocumentKind.PDF)


def test_corrupt_pdf_is_unreadable() -> None:
    with pytest.raises(UnreadableDocumentError):
        parse_document(b"%PDF-1.4\nthis is not really a pdf", DocumentKind.PDF)


def test_docx_headings_paragraphs_and_tables_in_order() -> None:
    document = DocxDocument()
    document.add_heading("Acme Handbook", level=0)
    document.add_heading("Leave", level=1)
    document.add_paragraph("Employees receive 24 days.")
    table = document.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, [("Grade", "Days"), ("Senior", "30")], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    document.add_heading("Expenses", level=1)
    document.add_paragraph("Claim within 30 days.")
    buffer = io.BytesIO()
    document.save(buffer)

    sections = parse_document(buffer.getvalue(), DocumentKind.DOCX)
    assert sections == [
        Section(
            text="Employees receive 24 days.\n\nGrade | Days\nSenior | 30",
            heading="Acme Handbook > Leave",
        ),
        Section(text="Claim within 30 days.", heading="Acme Handbook > Expenses"),
    ]


def test_corrupt_docx_is_unreadable() -> None:
    with pytest.raises(UnreadableDocumentError):
        parse_document(b"PK\x03\x04 not a real zip", DocumentKind.DOCX)


def test_clean_text_removes_nul_bytes_and_tidies_whitespace() -> None:
    assert clean_text("a\x00b  \t c\r\n\r\n\r\n\r\nd  \n e") == "ab c\n\nd\ne"


@pytest.mark.parametrize(
    ("filename", "data", "kind"),
    [
        ("notes.txt", b"hello", DocumentKind.TEXT),
        ("README.MD", b"# hi", DocumentKind.MARKDOWN),
        ("report.pdf", b"%PDF-1.7 ...", DocumentKind.PDF),
        ("letter.docx", b"PK\x03\x04...", DocumentKind.DOCX),
    ],
)
def test_detect_kind(filename: str, data: bytes, kind: DocumentKind) -> None:
    assert detect_kind(filename, data) == kind


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("malware.exe", b"MZ..."),
        ("no_extension", b"hello"),
        ("renamed.pdf", b"<html>not a pdf</html>"),  # extension lies about the content
        ("renamed.docx", b"%PDF-1.7"),
        ("binary.txt", b"abc\x00\x01\x02"),
    ],
)
def test_detect_kind_rejects(filename: str, data: bytes) -> None:
    with pytest.raises(UnsupportedDocumentError):
        detect_kind(filename, data)
