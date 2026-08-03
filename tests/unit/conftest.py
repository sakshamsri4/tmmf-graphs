"""Shared fixtures for unit tests."""

import pytest
import tmmf.tools.bselib_client as _bselib_client_mod
from tmmf.core import trace as _trace


@pytest.fixture(autouse=True)
def _isolate_traces(tmp_path, monkeypatch):  # type: ignore[misc]
    """Keep test runs out of the repo's real traces/ directory.

    Scripts loaded via runpy (test_run_pipeline, test_run_screen) call
    trace.start_run() for real, which otherwise appends to the working
    traces/ dir and leaves test noise in a developer's actual run receipts.
    """
    monkeypatch.setattr(_trace, "_DEFAULT_ROOT", tmp_path / "traces")
    _trace.end_run()
    yield
    _trace.end_run()


@pytest.fixture(autouse=True)
def _isolate_bselib_cache(tmp_path, monkeypatch):  # type: ignore[misc]
    """Redirect bselib-cache to a per-test tmp dir for all unit tests.

    This prevents any test from reading or writing the real bselib-cache/
    directory on disk, and prevents cache bleed-through between tests.
    """
    monkeypatch.setattr(_bselib_client_mod, "_CACHE_DIR", tmp_path / "bselib-cache")
