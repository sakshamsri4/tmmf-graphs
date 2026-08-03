"""Cross-company Playbook memory — accumulated lessons the per-ticker vault can't hold.

The Munger Research Vault stores facts / experiences / instructions *per company*.
This module holds the cross-cutting layer: lessons that generalise ACROSS tickers
(e.g. "concession businesses structurally cap their multiple"), scoped either
GLOBAL or per-SECTOR. Read before research/screening; appended (human-approved) after.

Storage is human-readable, git-tracked markdown under vault/PLAYBOOK/:
    global.md
    sector/<Sector>.md

Each lesson is one line:
    - [YYYY-MM-DD] (TICKER1, TICKER2) lesson text #tag1 #tag2

Pure logic + local file I/O only. No network, no LLM.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

GLOBAL_SCOPE = "global"

_LINE_RE = re.compile(
    r"^-\s+\[(\d{4}-\d{2}-\d{2})\]\s+"   # - [date]
    r"(?:\(([^)]*)\)\s+)?"                # optional (sources)
    r"(\S.*)$"                            # text (must start non-space)
)
_TAG_RE = re.compile(r"#([A-Za-z0-9_-]+)")


@dataclass
class PlaybookEntry:
    """One cross-company lesson. `scope` is set by the reader, not stored in the line."""
    date: date
    text: str
    sources: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    scope: str = ""


def format_entry(entry: PlaybookEntry) -> str:
    parts = [f"- [{entry.date.isoformat()}]"]
    if entry.sources:
        parts.append(f"({', '.join(entry.sources)})")
    text = entry.text.strip()
    if entry.tags:
        text = text + " " + " ".join(f"#{t}" for t in entry.tags)
    parts.append(text)
    return " ".join(parts)


def parse_entry(line: str) -> PlaybookEntry | None:
    m = _LINE_RE.match(line.strip())
    if not m:
        return None
    d_str, src_str, rest = m.group(1), m.group(2), m.group(3)
    try:
        d = date.fromisoformat(d_str)
    except ValueError:
        return None
    sources = [s.strip() for s in src_str.split(",")] if src_str else []
    sources = [s for s in sources if s]
    tags = _TAG_RE.findall(rest)
    text = _TAG_RE.sub("", rest).strip()
    return PlaybookEntry(date=d, text=text, sources=sources, tags=tags)


def _sector_filename(sector: str) -> str:
    return sector.replace("/", "-").strip() + ".md"


def _read_file(path: Path, scope: str) -> list[PlaybookEntry]:
    if not path.is_file():
        return []
    out: list[PlaybookEntry] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = parse_entry(line)
        if entry is not None:
            entry.scope = scope
            out.append(entry)
    return out


def read_playbook(root: Path, sector: str | None = None) -> list[PlaybookEntry]:
    entries = _read_file(root / "global.md", GLOBAL_SCOPE)
    if sector:
        entries += _read_file(root / "sector" / _sector_filename(sector), sector)
    # Newest first; stable so global precedes sector on a date tie (global read first).
    entries.sort(key=lambda e: e.date, reverse=True)
    return entries


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _scope_path(root: Path, scope: str) -> Path:
    if scope == GLOBAL_SCOPE:
        return root / "global.md"
    return root / "sector" / _sector_filename(scope)


def append_lesson(root: Path, scope: str, entry: PlaybookEntry) -> bool:
    path = _scope_path(root, scope)
    existing = _read_file(path, scope)
    if any(_norm(e.text) == _norm(entry.text) for e in existing):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        label = "global" if scope == GLOBAL_SCOPE else scope
        path.write_text(f"<!-- Playbook: {label} lessons -->\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(format_entry(entry) + "\n")
    return True


def render_context(entries: list[PlaybookEntry]) -> str:
    if not entries:
        return "_No playbook lessons yet._"
    lines = ["## 📓 Playbook — accumulated cross-company lessons"]
    for e in entries:
        label = "GLOBAL" if e.scope == GLOBAL_SCOPE else e.scope
        bits = [f"- [{label}]", e.text]
        if e.sources:
            bits.append(f"({', '.join(e.sources)})")
        if e.tags:
            bits.append(" ".join(f"#{t}" for t in e.tags))
        lines.append(" ".join(bits))
    return "\n".join(lines)
