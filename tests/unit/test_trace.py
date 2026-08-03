"""Tests for the local JSONL run tracer (tmmf.core.trace)."""

import json

import pytest

from tmmf.core import trace


@pytest.fixture(autouse=True)
def _no_active_run():
    """Every test starts with no run open and leaves none behind."""
    trace.end_run()
    yield
    trace.end_run()


def _lines(path):
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _events(path):
    """Every line except the run_start header written by start_run."""
    return [r for r in _lines(path) if r["kind"] != "run_start"]


# --- start_run / event -------------------------------------------------------

def test_start_run_returns_a_dated_path_under_the_given_root(tmp_path):
    path = trace.start_run("research_DIXON", root=tmp_path, today="2026-08-01")

    assert path == tmp_path / "research_DIXON_2026-08-01.jsonl"


def test_event_appends_one_json_line_per_call(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    trace.event("llm", provider="deepseek")
    trace.event("llm", provider="groq")

    rows = _events(path)
    assert [r["provider"] for r in rows] == ["deepseek", "groq"]
    assert all(r["kind"] == "llm" for r in rows)


def test_event_without_an_active_run_writes_nothing_and_does_not_raise(tmp_path):
    trace.event("llm", provider="deepseek")  # no start_run called

    assert list(tmp_path.iterdir()) == []


def test_event_stringifies_values_json_cannot_serialise(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    trace.event("node", state=object())

    assert isinstance(_events(path)[0]["state"], str)


def test_a_failing_write_never_propagates_to_the_caller(tmp_path, monkeypatch):
    trace.start_run("run", root=tmp_path, today="2026-08-01")
    monkeypatch.setattr(trace, "_append", _boom)

    trace.event("llm", provider="deepseek")  # must not raise


def _boom(*_args, **_kwargs):
    raise OSError("disk full")


# --- node() context manager --------------------------------------------------

def test_node_records_its_name_and_a_duration(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    with trace.node("synthesis"):
        pass

    row = _events(path)[0]
    assert row["kind"] == "node"
    assert row["node"] == "synthesis"
    assert row["ms"] >= 0


def test_node_records_the_error_and_re_raises_when_the_body_fails(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    with pytest.raises(ValueError, match="bad plan"):
        with trace.node("planner"):
            raise ValueError("bad plan")

    row = _events(path)[0]
    assert row["node"] == "planner"
    assert "bad plan" in row["error"]


# --- wrap() ------------------------------------------------------------------

def test_wrap_returns_the_wrapped_functions_result_untouched(tmp_path):
    trace.start_run("run", root=tmp_path, today="2026-08-01")

    wrapped = trace.wrap("planner", lambda state: {"plan": [state["ticker"]]})

    assert wrapped({"ticker": "DIXON"}) == {"plan": ["DIXON"]}


def test_wrap_traces_the_call_under_the_given_node_name(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    trace.wrap("planner", lambda _state: {})({})

    assert _events(path)[0]["node"] == "planner"


def test_wrap_keeps_the_wrapped_functions_name_for_langgraph(tmp_path):
    def planner_node(state):
        return {}

    assert trace.wrap("planner", planner_node).__name__ == "planner_node"


def test_wrap_marks_the_function_so_wiring_is_verifiable(tmp_path):
    assert trace.wrap("planner", lambda: None)._traced_as == "planner"


# --- traced() decorator ------------------------------------------------------

def test_traced_decorator_traces_the_call_under_its_node_name(tmp_path):
    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    @trace.traced("synthesis")
    def synthesis_node(_state):
        return {"score": 7}

    assert synthesis_node({}) == {"score": 7}
    assert _events(path)[0]["node"] == "synthesis"


def test_traced_decorator_marks_the_function(tmp_path):
    @trace.traced("synthesis")
    def synthesis_node(_state):
        return {}

    assert synthesis_node._traced_as == "synthesis"


# --- LangSmith opt-in --------------------------------------------------------

def test_langsmith_is_off_unless_the_env_var_is_set(monkeypatch):
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)

    assert trace.langsmith_enabled() is False


@pytest.mark.parametrize("var", ["LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"])
def test_langsmith_is_on_when_either_env_var_is_true(monkeypatch, var):
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    monkeypatch.setenv(var, "true")

    assert trace.langsmith_enabled() is True


def test_start_run_records_whether_langsmith_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    path = trace.start_run("run", root=tmp_path, today="2026-08-01")

    header = _lines(path)[0]
    assert header["kind"] == "run_start"
    assert header["langsmith"] is True
