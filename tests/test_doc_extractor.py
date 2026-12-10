"""Unit tests for the zero-screenshot document & PDF extractor."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from core.doc_extractor import (
    chunk_text,
    extract_document_from_context,
    extract_text_from_pdf,
    resolve_local_pdf_path,
)
from core.uia_reader import WindowContext


def _create_sample_pdf(path: Path) -> None:
    """Generate a 2-page PDF in tmp_path for testing."""
    doc = pymupdf.open()
    page1 = doc.new_page()
    page1.insert_text((72, 72), "Page One: Zero-Screenshot Copilot Paper.")
    page2 = doc.new_page()
    page2.insert_text((72, 72), "Page Two: Evaluation and Metrics.")
    doc.save(path)
    doc.close()


def test_extract_text_from_pdf(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample_paper.pdf"
    _create_sample_pdf(pdf_path)

    result = extract_text_from_pdf(pdf_path)
    assert result.source_type == "pdf_file"
    assert result.page_count == 2
    assert result.truncated is False
    assert "Zero-Screenshot Copilot Paper" in result.text
    assert "Evaluation and Metrics" in result.text


def test_resolve_local_pdf_path(tmp_path: Path) -> None:
    pdf_path = tmp_path / "local doc.pdf"
    _create_sample_pdf(pdf_path)

    file_url = pdf_path.as_uri()
    resolved = resolve_local_pdf_path("Edge", url_hint=file_url)
    assert resolved == pdf_path

    resolved_title = resolve_local_pdf_path(f"{pdf_path} - Adobe Acrobat")
    assert resolved_title == pdf_path


def test_extract_document_from_context_fallback_and_blocked(tmp_path: Path) -> None:
    pdf_path = tmp_path / "paper.pdf"
    _create_sample_pdf(pdf_path)

    ctx_pdf = WindowContext(
        hwnd=123,
        process_name="msedge.exe",
        window_title="paper.pdf",
        url_hint=pdf_path.as_uri(),
        blocked=False,
    )
    doc_pdf = extract_document_from_context(ctx_pdf)
    assert doc_pdf.source_type == "pdf_file"
    assert "Page Two" in doc_pdf.text

    ctx_uia = WindowContext(
        hwnd=456,
        process_name="notepad.exe",
        window_title="notes.txt",
        blocked=False,
        text_blocks=["Hello from UIA TextPattern."],
    )
    doc_uia = extract_document_from_context(ctx_uia)
    assert doc_uia.source_type == "uia_text"
    assert "Hello from UIA TextPattern." in doc_uia.text

    ctx_blocked = WindowContext(
        hwnd=789,
        process_name="bitwarden.exe",
        window_title="Vault",
        blocked=True,
    )
    with pytest.raises(PermissionError):
        extract_document_from_context(ctx_blocked)


def test_chunk_text() -> None:
    text = "A" * 250
    chunks = chunk_text(text, chunk_size=100, overlap=20)
    assert len(chunks) >= 3
    assert chunks[0] == "A" * 100
