"""Zero-screenshot document and PDF full-text extractor."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymupdf  # PyMuPDF

from config.settings import DEFAULT_UIA_LIMITS
from core.uia_reader import WindowContext


@dataclass(frozen=True)
class DocumentContent:
    """Extracted document text and provenance metadata."""

    source_type: str  # "pdf_file" | "uia_text"
    text: str
    page_count: int = 1
    truncated: bool = False
    source_path: str | None = None


_WINDOWS_PDF_PATTERN = re.compile(r"([A-Za-z]:\\[^<>:\"/|?*\n]+\.pdf)", re.IGNORECASE)


def resolve_local_pdf_path(window_title: str, url_hint: str | None = None) -> Path | None:
    """Attempt to resolve a local .pdf file path from a browser file:/// URL or window title."""
    if url_hint and url_hint.lower().startswith("file:///") and ".pdf" in url_hint.lower():
        parsed = urlparse(url_hint)
        raw_path = unquote(parsed.path)
        if len(raw_path) > 2 and raw_path[0] == "/" and raw_path[2] == ":":
            raw_path = raw_path[1:]
        candidate = Path(raw_path)
        if candidate.is_file():
            return candidate

    match = _WINDOWS_PDF_PATTERN.search(window_title or "")
    if match:
        candidate = Path(match.group(1))
        if candidate.is_file():
            return candidate

    return None


def extract_text_from_pdf(
    pdf_path: str | Path,
    max_chars: int = DEFAULT_UIA_LIMITS.max_doc_chars,
) -> DocumentContent:
    """Extract full text from a local PDF file using PyMuPDF without screenshots."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF file not found: {path}")

    chunks: list[str] = []
    total_len = 0
    truncated = False

    with pymupdf.open(path) as doc:
        page_count = len(doc)
        for idx, page in enumerate(doc, start=1):
            page_text = page.get_text("text").strip()
            if not page_text:
                continue
            header = f"[Page {idx}]\n"
            addition = header + page_text
            if total_len + len(addition) > max_chars:
                remaining = max_chars - total_len
                if remaining > 0:
                    chunks.append(addition[:remaining])
                truncated = True
                break
            chunks.append(addition)
            total_len += len(addition) + 2

    return DocumentContent(
        source_type="pdf_file",
        text="\n\n".join(chunks),
        page_count=page_count,
        truncated=truncated,
        source_path=str(path),
    )


def extract_document_from_context(
    context: WindowContext,
    max_chars: int = DEFAULT_UIA_LIMITS.max_doc_chars,
) -> DocumentContent:
    """Extract full document text from a WindowContext (PDF fallback or UIA text)."""
    if context.blocked:
        raise PermissionError("Cannot extract document content from a Tier 1 Blocked window.")

    pdf_path = resolve_local_pdf_path(context.window_title, context.url_hint)
    if pdf_path is not None:
        return extract_text_from_pdf(pdf_path, max_chars=max_chars)

    combined = "\n".join(context.text_blocks)
    truncated = len(combined) > max_chars
    return DocumentContent(
        source_type="uia_text",
        text=combined[:max_chars],
        page_count=1,
        truncated=truncated,
        source_path=context.url_hint,
    )


def chunk_text(text: str, chunk_size: int = 12000, overlap: int = 400) -> list[str]:
    """Split long document text into overlapping chunks for LLM context limits."""
    if not text:
        return []
    if chunk_size <= overlap:
        raise ValueError("chunk_size must be greater than overlap.")
    if len(text) <= chunk_size:
        return [text]

    chunks: list[str] = []
    start = 0
    step = chunk_size - overlap
    while start < len(text):
        chunks.append(text[start : start + chunk_size])
        start += step
    return chunks
