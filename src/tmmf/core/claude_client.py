from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

import anthropic
from dotenv import load_dotenv
from tmmf.core.console import print_token_summary

load_dotenv()

_SKILL_PATH = Path(__file__).parents[3] / "skills" / "munger-company-researcher.md"
_SYSTEM_PROMPT = _SKILL_PATH.read_text(encoding="utf-8")
_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")

_client: Optional[anthropic.Anthropic] = None

logger = logging.getLogger(__name__)


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def call(
    messages: list[dict],
    thinking: bool = False,
    budget_tokens: int = 3000,
    model: Optional[str] = None,
) -> anthropic.types.Message:
    resolved_model = model or _MODEL
    kwargs: dict = {
        "model": resolved_model,
        "max_tokens": budget_tokens + 8000 if thinking else 8192,
        "system": [
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": messages,
    }
    if thinking:
        kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget_tokens}

    response = _get_client().messages.create(**kwargs)
    u = response.usage
    cache_read = getattr(u, "cache_read_input_tokens", 0)
    cache_write = getattr(u, "cache_creation_input_tokens", 0)
    logger.info(
        "model: %s | tokens — input: %d | output: %d | cache_read: %d | cache_write: %d",
        resolved_model,
        u.input_tokens,
        u.output_tokens,
        cache_read,
        cache_write,
    )
    print_token_summary(
        model=resolved_model,
        input_tokens=u.input_tokens,
        output_tokens=u.output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )
    return response
