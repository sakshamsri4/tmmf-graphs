import logging
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers — build a fake Anthropic response
# ---------------------------------------------------------------------------

def _make_usage(
    input_tokens=100,
    output_tokens=50,
    cache_read=0,
    cache_write=0,
):
    usage = MagicMock()
    usage.input_tokens = input_tokens
    usage.output_tokens = output_tokens
    usage.cache_read_input_tokens = cache_read
    usage.cache_creation_input_tokens = cache_write
    return usage


def _make_response(text="hello", cache_read=0, cache_write=0):
    block = MagicMock()
    block.type = "text"
    block.text = text

    resp = MagicMock()
    resp.content = [block]
    resp.usage = _make_usage(cache_read=cache_read, cache_write=cache_write)
    return resp


# ---------------------------------------------------------------------------
# Fixture: patch the Anthropic client at module level
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def mock_anthropic():
    """Patch anthropic.Anthropic so no real client is instantiated.

    The real _get_client() runs (covering lines 24-26); Anthropic() returns mock_client.
    """
    import tmmf.core.claude_client as cc

    mock_client = MagicMock()
    mock_client.messages.create.return_value = _make_response()

    cc._client = None  # reset lazy cache before each test
    with patch("tmmf.core.claude_client.anthropic.Anthropic", return_value=mock_client):
        yield mock_client
    cc._client = None  # clean up after


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestCall:
    def test_call_passes_system_with_cache_control(self, mock_anthropic):
        from tmmf.core import claude_client

        claude_client.call([{"role": "user", "content": "hello"}])

        _, kwargs = mock_anthropic.messages.create.call_args
        system = kwargs["system"]
        assert system[0]["cache_control"] == {"type": "ephemeral"}
        assert system[0]["type"] == "text"

    def test_call_no_thinking_by_default(self, mock_anthropic):
        from tmmf.core import claude_client

        claude_client.call([{"role": "user", "content": "hello"}])

        _, kwargs = mock_anthropic.messages.create.call_args
        assert "thinking" not in kwargs

    def test_call_thinking_enabled(self, mock_anthropic):
        from tmmf.core import claude_client

        claude_client.call(
            [{"role": "user", "content": "hello"}],
            thinking=True,
            budget_tokens=8000,
        )

        _, kwargs = mock_anthropic.messages.create.call_args
        assert kwargs["thinking"] == {"type": "enabled", "budget_tokens": 8000}

    def test_call_thinking_raises_max_tokens(self, mock_anthropic):
        from tmmf.core import claude_client

        claude_client.call(
            [{"role": "user", "content": "hello"}],
            thinking=True,
            budget_tokens=4000,
        )

        _, kwargs = mock_anthropic.messages.create.call_args
        # max_tokens must be budget_tokens + 8000 when thinking is on
        assert kwargs["max_tokens"] == 4000 + 8000

    def test_call_returns_response(self, mock_anthropic):
        from tmmf.core import claude_client

        mock_anthropic.messages.create.return_value = _make_response("result text")
        response = claude_client.call([{"role": "user", "content": "q"}])
        assert response.content[0].text == "result text"

    def test_cache_read_tokens_logged(self, mock_anthropic, caplog):
        from tmmf.core import claude_client

        mock_anthropic.messages.create.return_value = _make_response(cache_read=500)

        with caplog.at_level(logging.INFO, logger="tmmf.core.claude_client"):
            claude_client.call([{"role": "user", "content": "q"}])

        assert "cache_read: 500" in caplog.text

    def test_cache_write_tokens_logged(self, mock_anthropic, caplog):
        from tmmf.core import claude_client

        mock_anthropic.messages.create.return_value = _make_response(cache_write=1200)

        with caplog.at_level(logging.INFO, logger="tmmf.core.claude_client"):
            claude_client.call([{"role": "user", "content": "q"}])

        assert "cache_write: 1200" in caplog.text

    def test_call_passes_messages(self, mock_anthropic):
        from tmmf.core import claude_client

        msgs = [{"role": "user", "content": "test message"}]
        claude_client.call(msgs)

        _, kwargs = mock_anthropic.messages.create.call_args
        assert kwargs["messages"] == msgs

    def test_get_client_caches_instance(self, mock_anthropic):
        """_get_client() returns the same instance on repeated calls."""
        from tmmf.core import claude_client

        c1 = claude_client._get_client()
        c2 = claude_client._get_client()
        assert c1 is c2
