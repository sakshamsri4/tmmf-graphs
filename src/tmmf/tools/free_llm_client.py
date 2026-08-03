"""Free, OpenAI-compatible multi-provider LLM client.

Every free-tier provider below exposes the same OpenAI ``chat/completions``
contract, so one thin ``requests``-based caller reaches all of them by swapping
``base_url`` + key + model — no per-provider SDK, no new dependency.

Design mirrors ``tmmf.core.claude_client``: ``load_dotenv()`` at import, keys
read from the environment. Unlike the paid Claude client this one is **free**
and **degrades gracefully** — each task has a fallback chain, and a provider
with no key (or a rate-limited / failing one) is skipped for the next in line.
That matters because every free tier is rate-limited; a 429 on DeepSeek should
quietly fall through to OpenRouter, not abort the run.

Two-brain split (see the fund's routine skills):
  * ``task="judge"``     → reasoning-grade models first (DeepSeek R1 …) for the
                           load-bearing calls (Munger Score, forensic veto).
  * ``task="summarize"`` → fast, huge-context models first (Gemini Flash …) for
                           the mechanical extract/summarise hops.

Get free keys (no card) and drop them in ``.env`` — see ``.env.example``:
  DEEPSEEK_API_KEY    platform.deepseek.com
  GEMINI_API_KEY      aistudio.google.com
  GROQ_API_KEY        console.groq.com
  CEREBRAS_API_KEY    cloud.cerebras.ai
  OPENROUTER_API_KEY  openrouter.ai/keys
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

import requests
from dotenv import load_dotenv

from tmmf.core import trace

load_dotenv()

logger = logging.getLogger(__name__)

_TIMEOUT = 60  # seconds
_RETRIES = 2   # free tiers intermittently 200 with an empty body — retry same provider first


class FreeLLMError(RuntimeError):
    """Raised when no free provider is configured, or every candidate failed."""


@dataclass(frozen=True)
class Provider:
    base_url: str  # no trailing slash; "/chat/completions" is appended
    default_model: str
    env_key: str


# All OpenAI-compatible chat/completions endpoints (verified 2026-07).
PROVIDERS: dict[str, Provider] = {
    "deepseek": Provider(
        "https://api.deepseek.com", "deepseek-reasoner", "DEEPSEEK_API_KEY"
    ),
    "gemini": Provider(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.5-flash",
        "GEMINI_API_KEY",
    ),
    "groq": Provider(
        "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", "GROQ_API_KEY"
    ),
    "cerebras": Provider(
        "https://api.cerebras.ai/v1", "llama-3.3-70b", "CEREBRAS_API_KEY"
    ),
    "openrouter": Provider(
        # Free list churns — verified free 2026-07. Override per call as needed;
        # "openrouter/free" auto-routes to whatever free model is currently up.
        "https://openrouter.ai/api/v1",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "OPENROUTER_API_KEY",
    ),
}

# Ordered fallback chains per task. First keyed + healthy provider wins.
TASK_CHAINS: dict[str, list[str]] = {
    # deepseek dropped 2026-08-02: account 402s on every call (see _is_permanent).
    # Re-add at the head of "judge" when its billing is restored — it is the only
    # reasoning-grade model in the free set.
    "judge": ["openrouter", "groq", "cerebras"],
    # openrouter is the universal free catch-all — last in every chain so a
    # single-openrouter-key setup can serve both task types.
    "summarize": ["gemini", "groq", "cerebras", "openrouter"],
}


def available_providers() -> list[str]:
    """Provider names that currently have a key set in the environment."""
    return [name for name, cfg in PROVIDERS.items() if os.getenv(cfg.env_key)]


def _candidates(task: str, provider: Optional[str]) -> list[str]:
    if provider is not None:
        return [provider]
    if task not in TASK_CHAINS:
        raise FreeLLMError(f"unknown task {task!r} — expected one of {list(TASK_CHAINS)}")
    return TASK_CHAINS[task]


def _post(cfg: Provider, key: str, payload: dict, timeout: int) -> str:
    resp = requests.post(
        f"{cfg.base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    body = resp.json()
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise FreeLLMError(f"no choices in 200 response: {str(body)[:200]}")


# Billing/auth failures: retrying one is pure waste — it can only succeed after a
# human tops up the account or fixes the key. Live case 2026-08-01: DeepSeek 402'd
# on every judge call of a BSE research run, burning 3 round-trips each time while
# the Munger Score was quietly produced by the fallback model instead.
_PERMANENT_STATUS = {401, 402, 403}

_warned_dead: set = set()


def _is_permanent(exc: Exception) -> bool:
    """True for a failure no retry can fix (bad key / no credit / forbidden)."""
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None) in _PERMANENT_STATUS


def _warn_dead_provider(name: str, exc: Exception) -> None:
    """Say it loudly, once per process — a silent fallback changes which model judges."""
    if name in _warned_dead:
        return
    _warned_dead.add(name)
    logger.error(
        "free_llm: %s is DEAD for this session (%s) — check its key/billing. "
        "Every call is falling through to the next provider, so the model behind "
        "your results is NOT the one you configured first.",
        name, exc,
    )


def chat(
    messages: list[dict],
    task: str = "summarize",
    provider: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.3,
    timeout: int = _TIMEOUT,
) -> str:
    """Send an OpenAI-style chat request to a free provider; return the reply text.

    Routes by ``task`` (``"judge"`` / ``"summarize"``) unless ``provider`` pins
    one explicitly. Providers without a key are skipped; a provider that errors
    (rate limit, network, 5xx) falls through to the next in the chain. Raises
    ``FreeLLMError`` if nothing is configured or every keyed candidate fails.
    """
    candidates = _candidates(task, provider)

    tried = False
    last_error: Optional[Exception] = None
    for name in candidates:
        cfg = PROVIDERS[name]
        key = os.getenv(cfg.env_key)
        if not key:
            continue
        tried = True
        payload = {
            "model": model or cfg.default_model,
            "messages": messages,
            "temperature": temperature,
        }
        for attempt in range(_RETRIES + 1):
            try:
                content = _post(cfg, key, payload, timeout)
                logger.info("free_llm: %s answered (task=%s)", name, task)
                trace.event(
                    "llm", provider=name, model=payload["model"], task=task,
                    attempt=attempt, chars=len(content or ""),
                )
                return content
            except Exception as exc:  # noqa: BLE001 — any failure means retry, then next provider
                last_error = exc
                permanent = _is_permanent(exc)
                if permanent:
                    _warn_dead_provider(name, exc)
                more = attempt < _RETRIES and not permanent
                logger.warning(
                    "free_llm: %s failed (%s) — %s",
                    name, exc, "retrying" if more else "falling through",
                )
                trace.event(
                    "llm_error", provider=name, model=payload["model"], task=task,
                    attempt=attempt, error=str(exc), retrying=more, permanent=permanent,
                )
                if permanent:
                    break  # no retry can fix billing/auth — go straight to the next provider

    if not tried:
        raise FreeLLMError(
            "no free LLM provider configured — set one of "
            f"{[PROVIDERS[n].env_key for n in candidates]} in .env"
        )
    raise FreeLLMError(f"all free providers failed; last error: {last_error}")
