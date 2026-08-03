"""Tests for tmmf.playbook — cross-company Playbook memory.

Pure logic + local file I/O. Every function has at least one failure-case
test alongside the happy path, per the repo testing gate. All file I/O uses
tmp_path — never the real vault/.
"""
from datetime import date
from pathlib import Path

from tmmf import playbook
from tmmf.playbook import PlaybookEntry


def test_format_entry_full():
    e = PlaybookEntry(
        date=date(2026, 7, 5),
        text="Concession businesses structurally cap their multiple",
        sources=["TRAVELFOOD", "GMRINFRA"],
        tags=["valuation", "moat"],
    )
    assert playbook.format_entry(e) == (
        "- [2026-07-05] (TRAVELFOOD, GMRINFRA) "
        "Concession businesses structurally cap their multiple #valuation #moat"
    )


def test_format_entry_no_sources_no_tags():
    e = PlaybookEntry(date=date(2026, 7, 5), text="Watch CFO/OpProfit under 90%")
    assert playbook.format_entry(e) == "- [2026-07-05] Watch CFO/OpProfit under 90%"


def test_parse_entry_round_trip():
    e = PlaybookEntry(
        date=date(2026, 7, 5),
        text="Airport F&B is a slot holder not Coca-Cola",
        sources=["TRAVELFOOD"],
        tags=["moat", "india"],
    )
    parsed = playbook.parse_entry(playbook.format_entry(e))
    assert parsed is not None
    assert parsed.date == e.date
    assert parsed.text == e.text
    assert parsed.sources == e.sources
    assert parsed.tags == e.tags


def test_parse_entry_rejects_non_lesson_lines():
    assert playbook.parse_entry("") is None
    assert playbook.parse_entry("   ") is None
    assert playbook.parse_entry("<!-- header comment -->") is None
    assert playbook.parse_entry("## Some heading") is None
    assert playbook.parse_entry("- just a bullet with no date") is None


def test_parse_entry_rejects_regex_valid_but_impossible_date():
    # Matches the \d{4}-\d{2}-\d{2} shape but is not a real calendar date.
    assert playbook.parse_entry("- [2026-13-45] impossible date") is None


# ---------------------------------------------------------------------------
# Task 2 — read_playbook
# ---------------------------------------------------------------------------

def _seed(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    (root / "global.md").write_text(
        "<!-- Playbook: global lessons -->\n"
        "- [2026-06-01] (AAA) Older global lesson #capital\n"
        "- [2026-07-01] (BBB) Newer global lesson #valuation\n",
        encoding="utf-8",
    )
    (root / "sector").mkdir(parents=True, exist_ok=True)
    (root / "sector" / "Consumer Discretionary.md").write_text(
        "- [2026-06-15] (TRAVELFOOD) Concession multiple cap #moat\n",
        encoding="utf-8",
    )


def test_read_playbook_global_only(tmp_path):
    _seed(tmp_path)
    entries = playbook.read_playbook(tmp_path)
    assert [e.text for e in entries] == ["Newer global lesson", "Older global lesson"]
    assert all(e.scope == "global" for e in entries)


def test_read_playbook_with_sector_merges_and_sorts(tmp_path):
    _seed(tmp_path)
    entries = playbook.read_playbook(tmp_path, sector="Consumer Discretionary")
    # newest first: 2026-07-01, 2026-06-15, 2026-06-01
    assert [e.date.isoformat() for e in entries] == ["2026-07-01", "2026-06-15", "2026-06-01"]
    sector_entry = next(e for e in entries if e.text == "Concession multiple cap")
    assert sector_entry.scope == "Consumer Discretionary"


def test_read_playbook_missing_root_is_empty(tmp_path):
    assert playbook.read_playbook(tmp_path / "nope") == []


def test_sector_filename_strips_slash():
    assert playbook._sector_filename("Financials/REITs") == "Financials-REITs.md"


# ---------------------------------------------------------------------------
# Task 3 — append_lesson
# ---------------------------------------------------------------------------

def test_append_creates_file_and_writes(tmp_path):
    e = PlaybookEntry(date=date(2026, 7, 5), text="New lesson", tags=["x"])
    wrote = playbook.append_lesson(tmp_path, playbook.GLOBAL_SCOPE, e)
    assert wrote is True
    assert (tmp_path / "global.md").is_file()
    entries = playbook.read_playbook(tmp_path)
    assert [x.text for x in entries] == ["New lesson"]


def test_append_dedups_exact_text(tmp_path):
    e1 = PlaybookEntry(date=date(2026, 7, 5), text="Same lesson")
    e2 = PlaybookEntry(date=date(2026, 7, 6), text="  same   LESSON ")  # norm-equal
    assert playbook.append_lesson(tmp_path, playbook.GLOBAL_SCOPE, e1) is True
    assert playbook.append_lesson(tmp_path, playbook.GLOBAL_SCOPE, e2) is False
    assert len(playbook.read_playbook(tmp_path)) == 1


def test_append_sector_scope(tmp_path):
    e = PlaybookEntry(date=date(2026, 7, 5), text="Sector lesson")
    assert playbook.append_lesson(tmp_path, "Industrials", e) is True
    assert (tmp_path / "sector" / "Industrials.md").is_file()
    assert playbook.read_playbook(tmp_path, sector="Industrials")[0].text == "Sector lesson"


# ---------------------------------------------------------------------------
# Task 4 — render_context
# ---------------------------------------------------------------------------

def test_render_context_empty():
    assert playbook.render_context([]) == "_No playbook lessons yet._"


def test_render_context_lists_entries_with_scope():
    entries = [
        PlaybookEntry(date=date(2026, 7, 1), text="Global one", scope="global", tags=["v"]),
        PlaybookEntry(date=date(2026, 6, 15), text="Sector one",
                      sources=["TRAVELFOOD"], scope="Consumer Discretionary"),
    ]
    out = playbook.render_context(entries)
    assert out.startswith("## 📓 Playbook — accumulated cross-company lessons")
    assert "- [GLOBAL] Global one #v" in out
    assert "- [Consumer Discretionary] Sector one (TRAVELFOOD)" in out
