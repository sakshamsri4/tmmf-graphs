"""Annual report pipeline: DOCUMENT_INDEX (Drive) → bselib → DRHP fallback.

PDFs are turned into text with the lightweight pypdf extractor (tools/pdf_text.py),
not Docling — pure-Python, cloud-routine friendly. Numbers come from bselib; these
PDFs are mined only for narrative, so pypdf's lower table fidelity is fine.

Fetch order:
  1. vault/DOCUMENT_INDEX.json annual_reports → Drive download
  2. bselib → direct HTTP download
  3. vault/DOCUMENT_INDEX.json drhp → Drive download (new listings without ARs)

Cache:
  annual-reports/{TICKER}/FY{YEAR}.md         — raw annual report markdown
  annual-reports/{TICKER}/FY{YEAR}-summary.md — Sonnet-generated Munger summary
  annual-reports/{TICKER}/DRHP.md             — raw DRHP markdown (new listings)
  annual-reports/{TICKER}/DRHP-summary.md     — Sonnet-generated DRHP summary

Section extraction:
  extract_ar_sections() — used as input to the Sonnet summariser and as a regex
  fallback when no summary file exists.
"""

import json
import logging
import os
import re
import tempfile
import warnings
from pathlib import Path
from typing import Optional

import requests

from tmmf.tools.bselib_client import BSEFetchError, get_annual_report_links
from tmmf.tools.pdf_text import PdfTextError, extract_pdf_text, sections_by_keyword

logger = logging.getLogger(__name__)

_AR_CACHE_DIR = Path(__file__).parents[3] / "annual-reports"
_INDEX_PATH = Path(__file__).parents[3] / "vault" / "DOCUMENT_INDEX.json"
_TOKEN_PATH = Path(__file__).parents[3] / "vault" / "token.json"
_DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]

_SONNET_MODEL = "claude-sonnet-4-6"


class AnnualReportError(Exception):
    pass


# ---------------------------------------------------------------------------
# Section extraction (moved from nodes/researcher.py — tools layer is correct home)
# ---------------------------------------------------------------------------

_SECTION_PATTERNS = [
    # Annual report sections
    re.compile(r"management.{0,5}discussion", re.IGNORECASE),
    re.compile(r"auditor.{0,5}report", re.IGNORECASE),
    re.compile(r"director.{0,5}report|board of director", re.IGNORECASE),
    # Forensic / incentive sections (the Phase-4 battery reads these)
    re.compile(r"related\s+part(y|ies)", re.IGNORECASE),
    re.compile(r"(managerial\s+)?remuneration|ratio\s+of\s+remuneration", re.IGNORECASE),
    re.compile(r"contingent\s+liabilit", re.IGNORECASE),
    # Auditor's actual warnings — headed separately from the main "Auditor's Report" (B4)
    re.compile(r"key\s+audit\s+matter", re.IGNORECASE),
    re.compile(r"emphasis\s+of\s+matter", re.IGNORECASE),
    re.compile(r"qualified\s+opinion|basis\s+for\s+.{0,12}opinion", re.IGNORECASE),
    # Insider dilution (A4) — previously unsourced
    re.compile(r"employee\s+stock\s+option|\bESOP\b|stock\s+option\s+scheme|sweat\s+equity", re.IGNORECASE),
    # Governance (Phase-4 C)
    re.compile(r"corporate\s+governance", re.IGNORECASE),
    re.compile(r"secretarial\s+audit", re.IGNORECASE),
    # Earnings quality (B5) + revenue concentration (Phase 3)
    re.compile(r"significant\s+accounting\s+polic|revenue\s+recognition", re.IGNORECASE),
    re.compile(r"segment\s+(information|reporting|revenue)", re.IGNORECASE),
    # DRHP / prospectus sections
    re.compile(r"business\s+overview", re.IGNORECASE),
    re.compile(r"risk\s+factors", re.IGNORECASE),
    re.compile(r"objects\s+of\s+the\s+issue", re.IGNORECASE),
    re.compile(r"industry\s+overview", re.IGNORECASE),
]


def extract_ar_sections(markdown: str, max_chars_per_section: int = 4000) -> str:
    """Extract MD&A, Auditor Report, Director's Report (and DRHP equivalents) from text.

    Two-stage narrowing so it works for both Docling-style markdown and the plain text
    pypdf now produces:
      1. Split on ## headers and match target section names (markdown input).
      2. If no ## header matched, scan the raw text for the section-title patterns
         anywhere (header-less plain text from pypdf).
    Caps each section at max_chars_per_section. Falls back to document start if neither
    stage finds a section.
    """
    parts = re.split(r"^##\s+", markdown, flags=re.MULTILINE)
    matched: list[str] = []
    for part in parts:
        if not part.strip():
            continue
        header_line = part.split("\n", 1)[0]
        for pattern in _SECTION_PATTERNS:
            if pattern.search(header_line):
                matched.append("## " + part[:max_chars_per_section])
                break
    if matched:
        return "\n\n".join(matched)

    # Header-less plain text (pypdf): locate section titles anywhere.
    plain = sections_by_keyword(markdown, _SECTION_PATTERNS, max_chars_per_section)
    if plain:
        return plain

    return (
        "## Annual Report (no standard sections found — showing document start)\n"
        + markdown[:max_chars_per_section]
    )


# ---------------------------------------------------------------------------
# Sonnet summarisation
# ---------------------------------------------------------------------------

def summarise_annual_report(ticker: str, raw_markdown: str, label: str) -> str:
    """Summarise annual report markdown using Sonnet into a Munger-focused research note.

    Uses extract_ar_sections with a wider window (15,000 chars/section) to feed
    Sonnet the right content even in large documents. Returns structured markdown
    summary (~3-5K chars).

    label: e.g. "FY2025" or "DRHP"
    """
    try:
        import anthropic
    except ImportError as exc:
        raise AnnualReportError(
            "anthropic not installed. Run: pip install anthropic"
        ) from exc

    extracted = extract_ar_sections(raw_markdown, max_chars_per_section=15000)

    prompt = (
        f"You are an expert equity analyst applying Charlie Munger's investment framework.\n\n"
        f"Summarise this {label} document for {ticker} into a structured research note. "
        f"Extract ONLY what matters for Munger-style analysis. Be direct. Skip boilerplate.\n\n"
        f"1. **Revenue & Profit**: What drove growth/decline? Structural or one-time?\n"
        f"2. **Margin Trend**: OPM/NPM direction and management's explanation.\n"
        f"3. **Capital Allocation**: What was done with free cash flow? "
        f"(dividends, buybacks, capex, acquisitions)\n"
        f"4. **Balance Sheet**: Debt trajectory, CWIP, any red flags?\n"
        f"5. **Key Risks**: Risks explicitly disclosed by management or auditor. "
        f"Any emphasis-of-matter paragraphs?\n"
        f"6. **Forward Outlook**: Any revenue, margin, or capex guidance stated?\n"
        f"7. **Management Tone**: Candid or defensive? Specific or vague? "
        f"Do they acknowledge problems?\n\n"
        f"If a point is absent from the source, skip it. "
        f"Do not reproduce financial tables verbatim.\n\n"
        f"SOURCE DOCUMENT ({label}):\n{extracted}"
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
        "summarise_annual_report: %s %s — input %d tokens, output %d tokens",
        ticker,
        label,
        response.usage.input_tokens,
        response.usage.output_tokens,
    )
    return text


# ---------------------------------------------------------------------------
# Drive helpers (same pattern as concall.py)
# ---------------------------------------------------------------------------

def _get_drive_service():
    """Build a Google Drive API service using vault/token.json credentials."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        try:
            from google.oauth2.credentials import Credentials  # type: ignore[import-untyped]
            from googleapiclient.discovery import build  # type: ignore[import-untyped]
        except ImportError as exc:
            raise AnnualReportError(
                "google-api-python-client not installed. "
                "Run: pip install google-api-python-client google-auth-oauthlib"
            ) from exc

    if not _TOKEN_PATH.exists():
        raise AnnualReportError(
            f"Google OAuth token not found at {_TOKEN_PATH}. "
            "Run scripts/sync_documents.py once to generate vault/token.json."
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        creds = Credentials.from_authorized_user_file(str(_TOKEN_PATH), _DRIVE_SCOPES)
        service = build("drive", "v3", credentials=creds)
    return service


def _download_from_drive(drive_id: str, dest: Path) -> Path:
    """Download a Drive file by ID to dest. Returns dest on success."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            from googleapiclient.http import MediaIoBaseDownload  # type: ignore[import-untyped]

        service = _get_drive_service()
        request = service.files().get_media(fileId=drive_id)
        with open(dest, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        return dest
    except AnnualReportError:
        raise
    except Exception as exc:
        raise AnnualReportError(f"Drive download failed for {drive_id}: {exc}") from exc


# ---------------------------------------------------------------------------
# DOCUMENT_INDEX helpers
# ---------------------------------------------------------------------------

def _parse_year_from_filename(filename: str) -> Optional[str]:
    """Extract 4-digit year from filenames like 'Financial-Year-2025from-nse.pdf'.

    Uses negative lookahead (?!\\d) so '2025' matches in '2025from' but not in '20251234'.
    """
    m = re.search(r"(20\d{2})(?!\d)", filename)
    return m.group(1) if m else None


def _get_ar_from_index(
    ticker: str, year: Optional[str] = None
) -> "Optional[tuple[str, str, str]]":
    """Look up annual report in DOCUMENT_INDEX.json.

    Returns (resolved_year, drive_id, filename) or None if not found.
    Raises AnnualReportError if a specific year is requested but not present.
    """
    if not _INDEX_PATH.exists():
        return None
    try:
        index = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    ar_entries = index.get(ticker, {}).get("annual_reports", {})
    if not ar_entries:
        return None

    candidates: list[tuple[str, str, str]] = []
    for meta in ar_entries.values():
        y = _parse_year_from_filename(meta.get("filename", ""))
        if y:
            candidates.append((y, meta["drive_id"], meta["filename"]))

    if not candidates:
        return None

    if year is not None:
        match = next((c for c in candidates if c[0] == year), None)
        if match is None:
            raise AnnualReportError(
                f"Year {year} not found in DOCUMENT_INDEX for {ticker}. "
                f"Available: {sorted({c[0] for c in candidates}, reverse=True)}"
            )
        return match

    return max(candidates, key=lambda c: c[0])


def _get_drhp_from_index(ticker: str) -> "Optional[tuple[str, str]]":
    """Look up DRHP in DOCUMENT_INDEX.json.

    Returns (drive_id, filename) or None if not found.
    """
    if not _INDEX_PATH.exists():
        return None
    try:
        index = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    drhp_entries = index.get(ticker, {}).get("drhp", {})
    if not drhp_entries:
        return None

    first_meta = next(iter(drhp_entries.values()))
    return first_meta["drive_id"], first_meta["filename"]


# ---------------------------------------------------------------------------
# Fetch helpers
# ---------------------------------------------------------------------------

def get_latest_ar_year(
    links: list[dict],
    target_year: Optional[str] = None,
) -> tuple[str, str]:
    """Return (year, url) from annual report link dicts."""
    if not links:
        raise AnnualReportError("No annual report links found")

    if target_year is not None:
        match = next((r for r in links if str(r.get("year", "")) == target_year), None)
        if match is None:
            raise AnnualReportError(
                f"Year {target_year} not found in links: {[r.get('year') for r in links]}"
            )
        return str(match["year"]), str(match["link"])

    latest = max(links, key=lambda r: str(r.get("year", "")))
    return str(latest["year"]), str(latest["link"])


def _download_pdf(url: str, dest: Path) -> Path:
    """Download PDF from url to dest path. Returns dest on success."""
    try:
        resp = requests.get(url, timeout=60, stream=True)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
        return dest
    except Exception as exc:
        raise OSError(f"Failed to download {url}: {exc}") from exc


def _convert_pdf_to_markdown(pdf_path: Path) -> str:
    """Convert a PDF file to text via pypdf (lightweight; replaces Docling).

    Returns plain text (may be empty for image-only PDFs — the caller checks). Section
    narrowing happens downstream in extract_ar_sections / summarise_annual_report.
    """
    try:
        return extract_pdf_text(pdf_path)
    except PdfTextError as exc:
        raise AnnualReportError(str(exc)) from exc


def _write_summary(markdown: str, cache_file: Path, ticker: str, label: str) -> None:
    """Run Sonnet summarisation and write *-summary.md alongside the raw cache file.

    Failures are logged and silently swallowed — raw markdown is already cached.
    """
    summary_file = cache_file.with_name(cache_file.stem + "-summary.md")
    if summary_file.exists():
        print(f"✓ summary    — {summary_file.relative_to(_AR_CACHE_DIR.parent)} (cached)")
        return
    try:
        print(f"⚙ summarising — Sonnet processing {ticker} {label}...")
        summary = summarise_annual_report(ticker, markdown, label)
        if summary.strip():
            summary_file.write_text(summary, encoding="utf-8")
            print(f"✓ summary    — {summary_file.relative_to(_AR_CACHE_DIR.parent)}")
        else:
            logger.warning("summarise_annual_report returned empty text for %s %s", ticker, label)
    except Exception as exc:
        logger.warning("summarise_annual_report failed for %s %s: %s", ticker, label, exc)
        print(f"⚠ summary    — skipped ({exc})")


# ---------------------------------------------------------------------------
# Main fetch function
# ---------------------------------------------------------------------------

def fetch_annual_report(
    ticker: str, year: Optional[str] = None, summarise: bool = True
) -> str:
    """Return text content of an annual report (or DRHP) for ticker.

    Fetch order:
      1. DOCUMENT_INDEX.json annual_reports → Drive download
      2. bselib get_annual_report_links → direct HTTP download
      3. DOCUMENT_INDEX.json drhp → Drive download (new listings without ARs)

    After caching raw text, runs Sonnet summarisation and writes *-summary.md.
    Cache hits at every step — no re-download or re-summarisation if already cached.
    Raises AnnualReportError if all three paths fail.

    summarise=False skips the Sonnet (paid API) summary entirely — the raw extracted
    text is still cached and returned. Used by the Max-native routine, which summarises
    on the subscription instead of the API.
    """
    def _summary(md: str, cf: Path, lbl: str) -> None:
        if summarise:
            _write_summary(md, cf, ticker, lbl)

    # ---- Path 1: DOCUMENT_INDEX primary → Drive ----
    index_ar = _get_ar_from_index(ticker, year)
    if index_ar:
        resolved_year, drive_id, _ = index_ar
        cache_file = _AR_CACHE_DIR / ticker / f"FY{resolved_year}.md"
        if cache_file.exists():
            print(f"✓ cache hit  — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
            _summary(cache_file.read_text(encoding="utf-8"), cache_file, f"FY{resolved_year}")
            return cache_file.read_text(encoding="utf-8")
        print(f"↓ downloading — {ticker} FY{resolved_year} from Drive ({drive_id[:12]}…)")
        fd, tmp_str = tempfile.mkstemp(suffix=f"_{ticker}_AR_FY{resolved_year}.pdf")
        os.close(fd)
        tmp_pdf = Path(tmp_str)
        try:
            _download_from_drive(drive_id, tmp_pdf)
            print(f"⚙ extracting  — pypdf reading {tmp_pdf.name}...")
            markdown = _convert_pdf_to_markdown(tmp_pdf)
        finally:
            tmp_pdf.unlink(missing_ok=True)
        if not markdown.strip():
            raise AnnualReportError(
                f"Extracted text was empty for {ticker} FY{resolved_year}"
            )
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(markdown, encoding="utf-8")
        print(f"✓ cached     — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
        _summary(markdown, cache_file, f"FY{resolved_year}")
        return markdown

    # ---- Path 2: bselib fallback → direct HTTP download ----
    bselib_links: list[dict] = []
    try:
        bselib_links = get_annual_report_links(ticker)
    except BSEFetchError as exc:
        print(f"⚠ bselib      — {ticker}: {exc} (trying DRHP fallback)")

    if bselib_links:
        resolved_year, url = get_latest_ar_year(bselib_links, target_year=year)
        cache_file = _AR_CACHE_DIR / ticker / f"FY{resolved_year}.md"
        if cache_file.exists():
            print(f"✓ cache hit  — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
            _summary(cache_file.read_text(encoding="utf-8"), cache_file, f"FY{resolved_year}")
            return cache_file.read_text(encoding="utf-8")
        print(f"↓ downloading — {ticker} FY{resolved_year} AR from {url}")
        fd, tmp_str = tempfile.mkstemp(suffix=f"_{ticker}_AR_FY{resolved_year}.pdf")
        os.close(fd)
        tmp_pdf = Path(tmp_str)
        try:
            _download_pdf(url, tmp_pdf)
        except OSError as exc:
            raise AnnualReportError(str(exc)) from exc
        print(f"⚙ extracting  — pypdf reading {tmp_pdf.name}...")
        try:
            markdown = _convert_pdf_to_markdown(tmp_pdf)
        finally:
            tmp_pdf.unlink(missing_ok=True)
        if not markdown.strip():
            raise AnnualReportError(
                f"Extracted text was empty for {ticker} FY{resolved_year}"
            )
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(markdown, encoding="utf-8")
        print(f"✓ cached     — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
        _summary(markdown, cache_file, f"FY{resolved_year}")
        return markdown

    # ---- Path 3: DRHP fallback for new listings ----
    drhp_entry = _get_drhp_from_index(ticker)
    if drhp_entry:
        drive_id, _ = drhp_entry
        cache_file = _AR_CACHE_DIR / ticker / "DRHP.md"
        if cache_file.exists():
            print(f"✓ cache hit  — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
            _summary(cache_file.read_text(encoding="utf-8"), cache_file, "DRHP")
            return cache_file.read_text(encoding="utf-8")
        print(f"↓ downloading — {ticker} DRHP from Drive (no annual reports found)")
        fd, tmp_str = tempfile.mkstemp(suffix=f"_{ticker}_DRHP.pdf")
        os.close(fd)
        tmp_pdf = Path(tmp_str)
        try:
            _download_from_drive(drive_id, tmp_pdf)
            print(f"⚙ extracting  — pypdf reading {tmp_pdf.name}...")
            markdown = _convert_pdf_to_markdown(tmp_pdf)
        finally:
            tmp_pdf.unlink(missing_ok=True)
        if not markdown.strip():
            raise AnnualReportError(f"Extracted text was empty for {ticker} DRHP")
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(markdown, encoding="utf-8")
        print(f"✓ cached     — {cache_file.relative_to(_AR_CACHE_DIR.parent)}")
        _summary(markdown, cache_file, "DRHP")
        return markdown

    raise AnnualReportError(
        f"No annual reports or DRHP found for {ticker}. "
        "Run: python3 scripts/sync_documents.py to populate vault/DOCUMENT_INDEX.json."
    )
