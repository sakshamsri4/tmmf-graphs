"""Checkpoints must survive the process that created them.

Live case 2026-08-01: a 4.5-minute BSE research run reached the approval prompt,
the process died on EOFError, and MemorySaver's RAM-only state died with it —
no resume, no approve-later, the whole run had to be redone.
"""

import sqlite3

import pytest
from langgraph.checkpoint.memory import MemorySaver

from tmmf.core import checkpoint


def test_returns_a_saver_backed_by_the_given_file(tmp_path):
    db = tmp_path / "checkpoints.sqlite"

    checkpoint.make_checkpointer(db)

    assert db.exists()


def test_state_written_by_one_saver_is_readable_by_a_fresh_one(tmp_path):
    """The actual point: a second process must see the first one's work."""
    db = tmp_path / "checkpoints.sqlite"
    config = {"configurable": {"thread_id": "BSE_2026-08-01", "checkpoint_ns": ""}}

    first = checkpoint.make_checkpointer(db)
    first.put(
        config,
        {"v": 1, "id": "c1", "ts": "2026-08-01T00:00:00", "channel_values": {"ticker": "BSE"},
         "channel_versions": {}, "versions_seen": {}},
        {"source": "update", "step": 1, "parents": {}},
        {},
    )

    second = checkpoint.make_checkpointer(db)
    restored = second.get(config)

    assert restored is not None
    assert restored["channel_values"]["ticker"] == "BSE"


def test_falls_back_to_memory_when_the_sqlite_package_is_absent(tmp_path, monkeypatch):
    """A missing optional dep degrades to today's behaviour, never a crash."""
    monkeypatch.setattr(checkpoint, "_load_sqlite_saver", lambda: None)

    assert isinstance(checkpoint.make_checkpointer(tmp_path / "x.sqlite"), MemorySaver)


def test_falls_back_to_memory_when_the_db_cannot_be_opened(tmp_path, monkeypatch):
    """An unwritable path must not sink a run that would otherwise work."""
    def _boom(*_a, **_k):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(checkpoint.sqlite3, "connect", _boom)

    assert isinstance(checkpoint.make_checkpointer(tmp_path / "nope.sqlite"), MemorySaver)


def test_default_path_lives_under_the_repo(tmp_path):
    assert checkpoint.DEFAULT_DB.name == "checkpoints.sqlite"
    assert checkpoint.DEFAULT_DB.parent.name == ".checkpoints"


@pytest.mark.parametrize("builder_module,builder", [
    ("tmmf.graphs.researcher", "build_graph"),
    ("tmmf.graphs.auditor", "build_auditor_graph"),
])
def test_both_graphs_use_the_persistent_checkpointer(builder_module, builder, monkeypatch):
    import importlib

    mod = importlib.import_module(builder_module)
    called = []
    monkeypatch.setattr(mod, "make_checkpointer", lambda *a, **k: called.append(1) or MemorySaver())

    getattr(mod, builder)()

    assert called, f"{builder} still builds its own checkpointer"
