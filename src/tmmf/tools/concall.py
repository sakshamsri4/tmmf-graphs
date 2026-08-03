"""Concall transcript pipeline: Drive file ID → PDF download → pypdf text → cache.

Cache location:
  concalls/{TICKER}/{TICKER}-{Mon-YYYY}.md         — raw transcript markdown
  concalls/{TICKER}/{TICKER}-{Mon-YYYY}-summary.md — Sonnet-generated Q&A digest

Section extraction:
  extract_concall_sections() — used as input to the Sonnet summariser and as a regex
  fallback when no summary file exists.
"""

import logging
import os
import re
import tempfile
import warnings
from pathlib import Path

from tmmf.tools.pdf_text import PdfTextError, extract_pdf_text, sections_by_keyword

logger = logging.getLogger(__name__)

_CONCALL_CACHE_DIR = Path(__file__).parents[3] / "concalls"

# Token path for Google OAuth — same as sync_documents.py
_TOKEN_PATH = Path(__file__).parents[3] / "vault" / "token.json"

_SCOPES = ["https://www.googleapis.com/auth/drive.file"]

_SONNET_MODEL = "claude-sonnet-4-6"


class ConcallError(Exception):
    pass


# ---------------------------------------------------------------------------
# Section extraction (moved from nodes/researcher.py — tools layer is correct home)
# ---------------------------------------------------------------------------

_CONCALL_SECTION_PATTERNS = [
    re.compile(r"question.{0,15}answer|Q\.?\s*&\s*A\b", re.IGNORECASE),
    re.compile(r"opening.{0,10}remark|prepared.{0,10}remark", re.IGNORECASE),
    re.compile(r"guidance|outlook|going.{0,5}forward", re.IGNORECASE),
    re.compile(r"moderator|operator", re.IGNORECASE),
]


def extract_concall_sections(markdown: str, max_chars_per_section: int = 4000) -> str:
    """Extract Q&A and management guidance sections from a concall transcript.

    Splits on ## headers and matches against known concall section patterns.
    Falls back to: first 2,000 chars + 2,000 chars from the first Q&A keyword
    occurrence, so there is always something useful even for un-headed transcripts.
    Never raises — always returns a string.
    """
    parts = re.split(r"^##\s+", markdown, flags=re.MULTILINE)
    matched: list[str] = []
    for part in parts:
        if not part.strip():
            continue
        header_line = part.split("\n", 1)[0]
        for pattern in _CONCALL_SECTION_PATTERNS:
            if pattern.search(header_line):
                matched.append("## " + part[:max_chars_per_section])
                break

    if matched:
        return "\n\n".join(matched)

    # Header-less plain text (pypdf): locate concall section titles anywhere.
    plain = sections_by_keyword(markdown, _CONCALL_SECTION_PATTERNS, max_chars_per_section)
    if plain:
        return plain

    # Fallback: opening block + Q&A block (transcripts often lack ## headers)
    opening = markdown[:2000]
    qa_match = re.search(r"question|Q\.?\s*&\s*A|analyst", markdown, re.IGNORECASE)
    if qa_match:
        qa_block = markdown[qa_match.start(): qa_match.start() + 2000]
        return (
            "## Opening Remarks (extracted)\n" + opening
            + "\n\n## Q&A Passages (extracted)\n" + qa_block
        )
    return "## Concall Transcript (no section markers found)\n" + opening


# ---------------------------------------------------------------------------
# Sonnet summarisation
# ---------------------------------------------------------------------------

def summarise_concall(ticker: str, raw_markdown: str, label: str) -> str:
    """Summarise a concall transcript using Sonnet into a Munger-focused Q&A digest.

    Passes the full transcript — concalls are typically <100K chars and fit in one
    Sonnet call. Returns structured markdown summary (~3-5K chars).

    label: e.g. "BSE-May-2026"
    """
    try:
        import anthropic
    except ImportError as exc:
        raise ConcallError(
            "anthropic not installed. Run: pip install anthropic"
        ) from exc

    prompt = (
        f"You are an expert equity analyst applying Charlie Munger's investment framework.\n\n"
        f"Summarise this earnings call transcript for {ticker} ({label}) into a research digest. "
        f"Extract ONLY what matters for investment analysis. "
        f"Skip pleasantries, moderator text, and boilerplate.\n\n"
        f"1. **Reported Numbers**: Revenue, EBITDA/PAT vs guidance and prior year "
        f"(quote exact figures if stated).\n"
        f"2. **Volume & Revenue Drivers**: What actually drove this quarter's result?\n"
        f"3. **Margin Commentary**: Direction, reason, and whether management expects it to continue.\n"
        f"4. **Guidance**: Any explicit numbers or ranges for next quarter/year.\n"
        f"5. **Key Analyst Pushback**: What did analysts challenge? How did management respond?\n"
        f"6. **Red Flags**: Anything hedged, deflected, or conspicuously absent from management answers?\n"
        f"7. **One-Line Thesis Check**: Does management's narrative strengthen or weaken the investment thesis?\n\n"
        f"TRANSCRIPT:\n{raw_markdown}"
    )

    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    client = anthropic.Anthropic()
    response = client.messages.create(
        model=_SONNET_MODEL,
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    text = next(
        (b.text for b in response.content if getattr(b, "type", None) == "text"),  # type: ignore[union-attr]
        "",
    )
    logger.info(
        "summarise_concall: %s %s — input %d tokens, output %d tokens",
        ticker,
        label,
        response.usage.input_tokens,
        response.usage.output_tokens,
    )
    return text


# ---------------------------------------------------------------------------
# Drive helpers
# ---------------------------------------------------------------------------

def _load_drive_service():
    """Build a Google Drive API service using vault/token.json credentials."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        try:
            from google.oauth2.credentials import Credentials  # type: ignore[import-untyped]
            from googleapiclient.discovery import build  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ConcallError(
                "google-api-python-client not installed. "
                "Run: pip install google-api-python-client google-auth-oauthlib"
            ) from exc

    if not _TOKEN_PATH.exists():
        raise ConcallError(
            f"Google OAuth token not found at {_TOKEN_PATH}. "
            "Run scripts/sync_documents.py once to generate vault/token.json."
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        creds = Credentials.from_authorized_user_file(str(_TOKEN_PATH), _SCOPES)
        service = build("drive", "v3", credentials=creds)
    return service


def _download_from_drive(drive_id: str, dest: Path) -> Path:
    """Download a Drive file by ID to dest. Returns dest on success."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            from googleapiclient.http import MediaIoBaseDownload  # type: ignore[import-untyped]

        service = _load_drive_service()
        request = service.files().get_media(fileId=drive_id)
        with open(dest, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        return dest
    except ConcallError:
        raise
    except Exception as exc:
        raise ConcallError(f"Drive download failed for {drive_id}: {exc}") from exc


def _convert_pdf_to_markdown(pdf_path: Path) -> str:
    """Convert a PDF to text via pypdf (lightweight; replaces Docling).

    Returns plain text (may be empty for image-only PDFs — the caller checks). Section
    narrowing happens downstream in extract_concall_sections / summarise_concall.
    """
    try:
        return extract_pdf_text(pdf_path)
    except PdfTextError as exc:
        raise ConcallError(str(exc)) from exc


def _cache_path(ticker: str, filename: str) -> Path:
    """Return local cache path for a concall file.

    filename: Drive filename e.g. 'BSE-May-2026-transcript.pdf'
    cache:    concalls/BSE/BSE-May-2026.md  (strip '-transcript.pdf' suffix)
    """
    stem = filename.replace("-transcript.pdf", "").replace(".pdf", "")
    return _CONCALL_CACHE_DIR / ticker / f"{stem}.md"


def _write_summary(markdown: str, cache_file: Path, ticker: str, label: str) -> None:
    """Run Sonnet summarisation and write *-summary.md alongside the raw cache file.

    Failures are logged and silently swallowed — raw markdown is already cached.
    """
    summary_file = cache_file.with_name(cache_file.stem + "-summary.md")
    if summary_file.exists():
        print(f"✓ summary    — {summary_file.relative_to(_CONCALL_CACHE_DIR.parent)} (cached)")
        return
    try:
        print(f"⚙ summarising — Sonnet processing {ticker} {label}...")
        summary = summarise_concall(ticker, markdown, label)
        if summary.strip():
            summary_file.write_text(summary, encoding="utf-8")
            print(f"✓ summary    — {summary_file.relative_to(_CONCALL_CACHE_DIR.parent)}")
        else:
            logger.warning("summarise_concall returned empty text for %s %s", ticker, label)
    except Exception as exc:
        logger.warning("summarise_concall failed for %s %s: %s", ticker, label, exc)
        print(f"⚠ summary    — skipped ({exc})")


# ---------------------------------------------------------------------------
# Main fetch function
# ---------------------------------------------------------------------------

def fetch_concall(
    ticker: str, drive_id: str, filename: str, summarise: bool = True
) -> str:
    """Download a concall transcript from Drive, extract text via pypdf, write to cache.

    After caching raw text, runs Sonnet summarisation and writes *-summary.md.
    Cache: concalls/{ticker}/{stem}.md
    Returns text content. Raises ConcallError on failure.

    summarise=False skips the Sonnet (paid API) summary entirely — the raw extracted
    text is still cached and returned. Used by the Max-native routine, which summarises
    on the subscription instead of the API.
    """
    cache_file = _cache_path(ticker, filename)
    stem = cache_file.stem  # e.g. "BSE-May-2026"

    def _summary(md: str) -> None:
        if summarise:
            _write_summary(md, cache_file, ticker, stem)

    # Cache hit
    if cache_file.exists():
        print(f"✓ cache hit  — {cache_file.relative_to(_CONCALL_CACHE_DIR.parent)}")
        _summary(cache_file.read_text(encoding="utf-8"))
        return cache_file.read_text(encoding="utf-8")

    # Download
    print(f"↓ downloading — {ticker} concall {filename} from Drive (id={drive_id})")
    fd, tmp_str = tempfile.mkstemp(suffix=f"_{ticker}_concall.pdf")
    os.close(fd)
    tmp_pdf = Path(tmp_str)
    _download_from_drive(drive_id, tmp_pdf)

    # Extract
    print(f"⚙ extracting  — pypdf reading {tmp_pdf.name}...")
    try:
        markdown = _convert_pdf_to_markdown(tmp_pdf)
    finally:
        tmp_pdf.unlink(missing_ok=True)

    if not markdown.strip():
        raise ConcallError(
            f"Extracted text was empty for {ticker} concall {filename}"
        )

    # Write cache
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(markdown, encoding="utf-8")
    print(f"✓ cached     — {cache_file.relative_to(_CONCALL_CACHE_DIR.parent)}")

    # Summarise
    _summary(markdown)

    return markdown
