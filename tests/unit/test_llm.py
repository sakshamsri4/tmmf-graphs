"""Unit tests for the provider-agnostic LLM seam (tmmf.core.llm)."""

from typing import Any, cast

import pytest

from tmmf.core import llm


class TestExtractJson:
    def test_json_block(self):
        assert llm.extract_json("<json>{\"a\": 1}</json>") == {"a": 1}

    def test_bare_object_with_surrounding_prose(self):
        assert llm.extract_json("here you go: {\"a\": 1} thanks") == {"a": 1}

    def test_bare_array(self):
        assert llm.extract_json("noise [1, 2] after") == [1, 2]

    def test_brace_inside_string_not_fooled(self):
        assert cast(dict, llm.extract_json('reply {"k": "a } b"} done'))["k"] == "a } b"

    def test_code_fence_and_nesting(self):
        out = cast(Any, llm.extract_json("```json\n{\"x\": [1, {\"y\": 2}]}\n```"))
        assert out["x"][1]["y"] == 2

    def test_block_wins_over_stray_braces(self):
        assert llm.extract_json("{not json <json>{\"ok\": true}</json>") == {"ok": True}

    def test_no_json_raises(self):
        with pytest.raises(ValueError):
            llm.extract_json("no json here")


class TestComplete:
    def test_routes_task_and_wraps_user_message(self, monkeypatch):
        captured = {}

        def fake_chat(messages, task="summarize"):
            captured["messages"] = messages
            captured["task"] = task
            return "reply"

        monkeypatch.setattr(llm.free_llm_client, "chat", fake_chat)
        assert llm.complete("hi", task="judge") == "reply"
        assert captured["task"] == "judge"
        assert captured["messages"] == [{"role": "user", "content": "hi"}]

    def test_prepends_system_message(self, monkeypatch):
        captured = {}
        monkeypatch.setattr(
            llm.free_llm_client, "chat",
            lambda messages, task="summarize": captured.setdefault("m", messages) or "x",
        )
        llm.complete("hi", system="SYS")
        assert captured["m"][0] == {"role": "system", "content": "SYS"}
        assert captured["m"][1] == {"role": "user", "content": "hi"}
