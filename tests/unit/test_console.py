"""Unit tests for src/tmmf/core/console.py — timer pause/resume."""
from __future__ import annotations

import time

import pytest

import tmmf.core.console as console_mod
from tmmf.core.console import (
    pause_timer,
    reset_run,
    resume_timer,
)


def setup_function():
    reset_run()


class TestPauseResumeTimer:
    def test_elapsed_without_pause_is_positive(self):
        reset_run()
        time.sleep(0.02)
        console_mod._force_elapsed = None  # type: ignore[attr-defined]
        elapsed = console_mod._elapsed_seconds()
        assert elapsed > 0

    def test_resume_without_pause_is_noop(self):
        reset_run()
        resume_timer()  # should not raise or affect timing
        time.sleep(0.02)
        elapsed = console_mod._elapsed_seconds()
        assert elapsed >= 0.02

    def test_pause_resume_excludes_wait_time(self):
        reset_run()
        time.sleep(0.02)   # real work
        pause_timer()
        time.sleep(0.05)   # human pause — should NOT count
        resume_timer()
        time.sleep(0.02)   # real work continues

        elapsed = console_mod._elapsed_seconds()
        # Should be ~0.04s (two 0.02s work blocks), not ~0.09s
        assert elapsed < 0.06, f"Expected < 0.06s, got {elapsed:.3f}s"
        assert elapsed >= 0.03, f"Expected >= 0.03s, got {elapsed:.3f}s"

    def test_multiple_pause_resume_cycles(self):
        reset_run()
        pause_timer()
        time.sleep(0.05)
        resume_timer()
        pause_timer()
        time.sleep(0.05)
        resume_timer()

        elapsed = console_mod._elapsed_seconds()
        # Both pauses excluded — elapsed should be near 0
        assert elapsed < 0.02, f"Expected < 0.02s, got {elapsed:.3f}s"

    def test_reset_clears_paused_duration(self):
        pause_timer()
        time.sleep(0.05)
        resume_timer()
        reset_run()  # clears everything

        time.sleep(0.02)
        elapsed = console_mod._elapsed_seconds()
        # Only the post-reset sleep should count
        assert elapsed < 0.06

    def test_pause_without_resume_does_not_count(self):
        reset_run()
        time.sleep(0.02)
        pause_timer()
        time.sleep(0.05)
        # Never resumed — paused duration should still be accumulated on elapsed call
        # (in-flight pause is counted as ongoing pause)
        elapsed = console_mod._elapsed_seconds()
        assert elapsed < 0.06, f"In-flight pause should be excluded; got {elapsed:.3f}s"
