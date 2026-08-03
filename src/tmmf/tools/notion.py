"""Low-level Notion REST API wrapper.

Covers the operations needed by the researcher and auditor pipelines:
  - search_page      — find an existing page by ticker in a database
  - get_page_content — fetch all block children as plain text
  - create_page      — create a new page with properties + markdown content
  - update_page_properties — PATCH only the page properties
  - replace_page_content   — delete all children, then append new blocks
  - append_page_content    — append blocks after existing ones

Uses NOTION_TOKEN from environment. Raises NotionAPIError on HTTP errors.
"""
from __future__ import annotations

import os
import re
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()

NOTION_VERSION = "2022-06-28"
MUNGER_DB_ID = os.getenv("NOTION_RESEARCH_VAULT_ID", "ef0265d6d98449b697a45180ff7ef3e1")
PORTFOLIO_JOURNAL_DB_ID = os.getenv("NOTION_JOURNAL_DB_ID", "0930bc0f-3603-4eac-9210-4e9fd0bb2c31")

_BASE = "https://api.notion.com/v1"
_BLOCK_CHUNK = 95   # Notion API limit is 100; stay under


class NotionAPIError(Exception):
    pass


def _headers() -> dict[str, str]:
    token = os.getenv("NOTION_TOKEN")
    if not token:
        raise NotionAPIError("NOTION_TOKEN not set in environment")
    return {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def _raise_for_status(resp: requests.Response) -> None:
    if not resp.ok:
        raise NotionAPIError(f"Notion API {resp.status_code}: {resp.text[:400]}")


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def search_page(ticker: str, db_id: str, company_name: str | None = None) -> str | None:
    """Return the first page_id whose Ticker property matches ticker, or None.

    Falls back to a title-contains search using company_name when the Ticker
    property search returns no results. This handles old manually-created pages
    that may not have the Ticker rich_text property set, preventing duplicate
    page creation on subsequent researcher runs.
    """
    resp = requests.post(
        f"{_BASE}/databases/{db_id}/query",
        headers=_headers(),
        json={
            "filter": {
                "property": "Ticker",
                "rich_text": {"equals": ticker},
            },
            "page_size": 1,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    results = resp.json().get("results", [])
    if results:
        return results[0]["id"]

    # Fallback: search by page title for old pages without Ticker property set.
    # Use the first 50 chars of company_name to avoid filter length limits.
    if company_name:
        resp2 = requests.post(
            f"{_BASE}/databases/{db_id}/query",
            headers=_headers(),
            json={
                "filter": {
                    "property": "Name",
                    "title": {"contains": company_name[:50]},
                },
                "page_size": 5,
            },
            timeout=20,
        )
        _raise_for_status(resp2)
        results2 = resp2.json().get("results", [])
        if results2:
            return results2[0]["id"]

    return None


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

def get_page_content(page_id: str) -> str:
    """Fetch all block children as concatenated plain text (for section detection)."""
    blocks: list[dict] = []
    cursor: str | None = None

    while True:
        params: dict[str, Any] = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor

        resp = requests.get(
            f"{_BASE}/blocks/{page_id}/children",
            headers=_headers(),
            params=params,
            timeout=20,
        )
        _raise_for_status(resp)
        data: dict[str, Any] = resp.json()
        blocks.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor") or None

    lines: list[str] = []
    for block in blocks:
        btype = block.get("type", "")
        inner = block.get(btype, {})
        rich = inner.get("rich_text", [])
        text = "".join(t.get("plain_text", "") for t in rich)
        if btype in ("heading_1", "heading_2", "heading_3"):
            prefix = "#" * int(btype[-1])
            lines.append(f"{prefix} {text}")
        elif btype == "paragraph":
            lines.append(text)
        elif btype == "divider":
            lines.append("---")
        elif btype == "table_row":
            cells = inner.get("cells", [])
            row = " | ".join("".join(c.get("plain_text", "") for c in cell) for cell in cells)
            lines.append(f"| {row} |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Block building
# ---------------------------------------------------------------------------

def _md_to_blocks(markdown: str) -> list[dict]:
    """Convert markdown text to a flat list of Notion block dicts.

    Supports: ## headings, --- dividers, | table rows |, and paragraphs.
    Notion has no native markdown rendering — we convert line-by-line.
    """
    blocks: list[dict] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]

        # Heading 2
        if line.startswith("## "):
            blocks.append({
                "type": "heading_2",
                "heading_2": {"rich_text": [{"type": "text", "text": {"content": line[3:]}}]},
            })

        # Heading 1
        elif line.startswith("# "):
            blocks.append({
                "type": "heading_1",
                "heading_1": {"rich_text": [{"type": "text", "text": {"content": line[2:]}}]},
            })

        # Divider
        elif line.strip() == "---":
            blocks.append({"type": "divider", "divider": {}})

        # Table row — collect consecutive table lines into a table block
        elif line.startswith("|"):
            table_lines: list[str] = []
            while i < len(lines) and lines[i].startswith("|"):
                table_lines.append(lines[i])
                i += 1

            # Filter separator rows (e.g. |---|---|)
            data_rows = [l for l in table_lines if not re.match(r"^\|[-: |]+\|$", l)]
            if not data_rows:
                continue

            row_blocks: list[dict[str, Any]] = []
            for tl in data_rows:
                cells = [c.strip() for c in tl.strip("|").split("|")]
                row_blocks.append({
                    "type": "table_row",
                    "table_row": {
                        "cells": [[{"type": "text", "text": {"content": c}}] for c in cells]
                    },
                })

            if row_blocks:
                blocks.append({
                    "type": "table",
                    "table": {
                        "table_width": len(row_blocks[0]["table_row"]["cells"]),
                        "has_column_header": True,
                        "has_row_header": False,
                        "children": row_blocks,
                    },
                })
            continue  # i already advanced

        # Empty line — skip
        elif not line.strip():
            pass

        # Paragraph (everything else, including *italic*, **bold** as plain text)
        else:
            # Notion paragraph rich_text has a 2000-char limit per chunk
            text = line
            while text:
                chunk, text = text[:2000], text[2000:]
                blocks.append({
                    "type": "paragraph",
                    "paragraph": {"rich_text": [{"type": "text", "text": {"content": chunk}}]},
                })

        i += 1

    return blocks


def _append_blocks(page_id: str, blocks: list[dict]) -> None:
    """Append blocks in chunks of _BLOCK_CHUNK to respect Notion's 100-block limit."""
    for start in range(0, len(blocks), _BLOCK_CHUNK):
        chunk = blocks[start: start + _BLOCK_CHUNK]
        resp = requests.patch(
            f"{_BASE}/blocks/{page_id}/children",
            headers=_headers(),
            json={"children": chunk},
            timeout=30,
        )
        _raise_for_status(resp)


# ---------------------------------------------------------------------------
# Create / Update
# ---------------------------------------------------------------------------

def create_page(db_id: str, properties: dict, content_md: str) -> str:
    """Create a new Notion page. Returns the new page_id."""
    resp = requests.post(
        f"{_BASE}/pages",
        headers=_headers(),
        json={
            "parent": {"database_id": db_id},
            "properties": properties,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    page_id: str = resp.json()["id"]

    blocks = _md_to_blocks(content_md)
    if blocks:
        _append_blocks(page_id, blocks)

    return page_id


def update_page_properties(page_id: str, properties: dict) -> None:
    """PATCH a page's properties without touching its content."""
    resp = requests.patch(
        f"{_BASE}/pages/{page_id}",
        headers=_headers(),
        json={"properties": properties},
        timeout=20,
    )
    _raise_for_status(resp)


def _delete_block_children(page_id: str) -> None:
    """Archive (delete) all top-level block children of a page."""
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor

        resp = requests.get(
            f"{_BASE}/blocks/{page_id}/children",
            headers=_headers(),
            params=params,
            timeout=20,
        )
        _raise_for_status(resp)
        data: dict[str, Any] = resp.json()
        block_ids: list[str] = [str(b["id"]) for b in data.get("results", [])]

        for bid in block_ids:
            del_resp = requests.delete(
                f"{_BASE}/blocks/{bid}",
                headers=_headers(),
                timeout=30,
            )
            _raise_for_status(del_resp)

        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor") or None


def replace_page_content(page_id: str, content_md: str) -> None:
    """Delete all existing block children and replace with content_md."""
    _delete_block_children(page_id)
    blocks = _md_to_blocks(content_md)
    if blocks:
        _append_blocks(page_id, blocks)


def append_page_content(page_id: str, content_md: str) -> None:
    """Append markdown content to the end of a page (without deleting existing blocks)."""
    blocks = _md_to_blocks(content_md)
    if blocks:
        _append_blocks(page_id, blocks)


def get_page_url(page_id: str) -> str:
    """Return the canonical Notion page URL for a given page_id."""
    clean_id = page_id.replace("-", "")
    return f"https://www.notion.so/{clean_id}"


# ---------------------------------------------------------------------------
# Standalone (non-database) child pages — used by the Research Queue digest
# ---------------------------------------------------------------------------

def search_page_by_title(title: str) -> str | None:
    """Return the page_id of a standalone page whose title exactly matches.

    Uses the global /search endpoint (filtered to pages). Notion search is
    fuzzy, so we confirm an exact title match before returning an id.
    """
    resp = requests.post(
        f"{_BASE}/search",
        headers=_headers(),
        json={
            "query": title,
            "filter": {"value": "page", "property": "object"},
            "page_size": 10,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    for result in resp.json().get("results", []):
        props = result.get("properties", {})
        for prop in props.values():
            if prop.get("type") == "title":
                text = "".join(t.get("plain_text", "") for t in prop.get("title", []))
                if text.strip() == title.strip():
                    return result["id"]
    return None


def create_child_page(parent_page_id: str, title: str, content_md: str) -> str:
    """Create a standalone page under a parent *page* (not a database)."""
    resp = requests.post(
        f"{_BASE}/pages",
        headers=_headers(),
        json={
            "parent": {"page_id": parent_page_id},
            "properties": {
                "title": {"title": [{"type": "text", "text": {"content": title}}]}
            },
        },
        timeout=20,
    )
    _raise_for_status(resp)
    page_id: str = resp.json()["id"]

    blocks = _md_to_blocks(content_md)
    if blocks:
        _append_blocks(page_id, blocks)

    return page_id


def upsert_child_page(parent_page_id: str, title: str, content_md: str) -> str:
    """Upsert a standalone page by title: replace content if it exists, else create.

    Returns the page_id either way. One page, updated in place — matching the
    Macro Context Cache pattern.
    """
    page_id = search_page_by_title(title)
    if page_id:
        replace_page_content(page_id, content_md)
        return page_id
    return create_child_page(parent_page_id, title, content_md)


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------

def create_database(parent_page_id: str, title: str, properties: dict) -> str:
    """Create a database under a parent *page*. Returns the new database id.

    ``properties`` is the Notion property-schema dict, e.g.
    ``{"Name": {"title": {}}, "Ticker": {"rich_text": {}}, ...}``.
    """
    resp = requests.post(
        f"{_BASE}/databases",
        headers=_headers(),
        json={
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": [{"type": "text", "text": {"content": title}}],
            "properties": properties,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    return resp.json()["id"]


def find_database_by_title(title: str) -> str | None:
    """Return the id of a database whose title exactly matches, or None."""
    resp = requests.post(
        f"{_BASE}/search",
        headers=_headers(),
        json={
            "query": title,
            "filter": {"value": "database", "property": "object"},
            "page_size": 10,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    for result in resp.json().get("results", []):
        text = "".join(t.get("plain_text", "") for t in result.get("title", []))
        if text.strip() == title.strip():
            return result["id"]
    return None


def add_missing_db_properties(db_id: str, schema: dict) -> None:
    """Add any ``schema`` columns not already on ``db_id`` (schema migration for
    DBs created before a column was introduced). Title-type props are never
    patched. No-op when the DB already has every column."""
    resp = requests.get(f"{_BASE}/databases/{db_id}", headers=_headers(), timeout=20)
    _raise_for_status(resp)
    existing = set(resp.json().get("properties", {}).keys())
    missing = {k: v for k, v in schema.items() if k not in existing and "title" not in v}
    if not missing:
        return
    resp2 = requests.patch(
        f"{_BASE}/databases/{db_id}", headers=_headers(), json={"properties": missing}, timeout=20
    )
    _raise_for_status(resp2)


def find_db_row_by_title(db_id: str, title_property: str, value: str) -> str | None:
    """Return the page_id of the row in ``db_id`` whose ``title_property`` equals
    ``value`` (exact), or None. Generic upsert key for DBs keyed by a title other
    than 'Name'/'Ticker' (e.g. Superinvestor Profiles keyed by 'Investor')."""
    resp = requests.post(
        f"{_BASE}/databases/{db_id}/query",
        headers=_headers(),
        json={
            "filter": {"property": title_property, "title": {"equals": value}},
            "page_size": 1,
        },
        timeout=20,
    )
    _raise_for_status(resp)
    results = resp.json().get("results", [])
    return results[0]["id"] if results else None
