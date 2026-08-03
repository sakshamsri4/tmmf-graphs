"""Lightweight PDF → text extraction (pypdf) — replaces the heavy Docling converter.

Used by annual_report.py and concall.py to turn report/transcript PDFs into plain
text for section-narrowing + Munger summarisation. pypdf is pure-Python and installs
in seconds, so this path runs anywhere — including an unattended cloud routine where a
torch-class Docling install is too heavy.

Table fidelity is lower than Docling, but that does not matter here: the structured
numbers come from bselib, and these PDFs are mined only for narrative (MD&A, auditor /
director commentary, concall Q&A).

`sections_by_keyword` recovers the same narrowing `extract_ar_sections` /
`extract_concall_sections` used to get from Docling's `##` markdown headers — but works
on header-less plain text by locating the section-title patterns anywhere in the text.
"""

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)


class PdfTextError(Exception):
    pass


def extract_pdf_text(pdf_path: Path) -> str:
    """Extract text from a PDF via pypdf, page texts joined by blank lines.

    May return an empty string for image-only / scanned PDFs (callers check `.strip()`).
    Raises PdfTextError if pypdf is missing or the PDF cannot be read.
    """
    try:
        from pypdf import PdfReader  # type: ignore[import-untyped]
    except ImportError as exc:
        raise PdfTextError("pypdf not installed. Run: pip install pypdf") from exc

    try:
        reader = PdfReader(str(pdf_path))
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise PdfTextError(f"pypdf failed to read {pdf_path}: {exc}") from exc

    return "\n\n".join(pages)


def sections_by_keyword(
    text: str,
    patterns: "list[re.Pattern[str]]",
    max_chars_per_section: int = 4000,
) -> str:
    """Recover narrative sections from header-less plain text.

    For each pattern, take its LAST occurrence (real sections come after the
    table-of-contents entry near the front), then capture a window from that position
    up to the next section start or `max_chars_per_section`, whichever is smaller — so
    windows never overlap. Returns the windows joined as `## ...` blocks, or an empty
    string if no pattern matched (caller applies its own fallback).
    """
    starts: list[int] = []
    for pattern in patterns:
        last_start = None
        for m in pattern.finditer(text):
            last_start = m.start()
        if last_start is not None:
            starts.append(last_start)

    if not starts:
        return ""

    starts = sorted(set(starts))
    blocks: list[str] = []
    for i, start in enumerate(starts):
        nxt = starts[i + 1] if i + 1 < len(starts) else len(text)
        end = min(start + max_chars_per_section, nxt)
        chunk = text[start:end].strip()
        if chunk:
            blocks.append("## " + chunk)
    return "\n\n".join(blocks)
