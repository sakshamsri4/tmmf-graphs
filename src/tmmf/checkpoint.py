"""Durable graph checkpoints — one place both graphs get their checkpointer.

``MemorySaver`` keeps state in RAM, so a checkpoint only outlives a node, never
the process. On 2026-08-01 a 4.5-minute BSE research run reached its approval
prompt, the process died, and the whole run was gone — nothing to resume, no
approve-later, redo from zero.

``SqliteSaver`` writes the same state to a file, so a run survives a crash, a
closed laptop, or a deliberate "look at it tomorrow before approving the Notion
write". Same ``thread_id`` (``{TICKER}_{date}`` / ``audit_{date}``) resumes it.

Degrades on purpose: if the optional ``langgraph-checkpoint-sqlite`` package is
missing, or the db file can't be opened, this falls back to ``MemorySaver`` —
today's behaviour — rather than failing a run that would otherwise work.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional

from langgraph.checkpoint.memory import MemorySaver

logger = logging.getLogger(__name__)

DEFAULT_DB = Path(__file__).resolve().parents[3] / ".checkpoints" / "checkpoints.sqlite"


def _load_sqlite_saver() -> Optional[type]:
    """Return the SqliteSaver class, or None when the optional dep is absent."""
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError:
        return None
    return SqliteSaver


def make_checkpointer(db_path: Optional[Path] = None) -> Any:
    """A checkpointer that survives the process, falling back to in-memory."""
    saver_cls = _load_sqlite_saver()
    if saver_cls is None:
        logger.warning(
            "langgraph-checkpoint-sqlite not installed — checkpoints are RAM-only "
            "and a run cannot be resumed after the process exits. "
            "Install with: pip install langgraph-checkpoint-sqlite"
        )
        return MemorySaver()

    path = db_path if db_path is not None else DEFAULT_DB
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: LangGraph runs nodes on a worker pool, so the
        # connection is touched from threads other than the one that opened it.
        conn = sqlite3.connect(str(path), check_same_thread=False)
        saver = saver_cls(conn)
        saver.setup()
        return saver
    except Exception as exc:  # noqa: BLE001 — a checkpoint store must never sink the run
        logger.warning("checkpoint db unavailable (%s) — falling back to in-memory", exc)
        return MemorySaver()
