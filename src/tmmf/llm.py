"""Provider-agnostic LLM seam for the graph nodes.

Wraps the free multi-provider client (``tmmf.tools.free_llm_client``) so nodes
depend on one interface, not a specific backend.

``task`` routes the two-brain split: ``judge`` for load-bearing reasoning
(Munger score, thesis), ``summarize`` for mechanical extraction.

``SKILL`` is the researcher skill markdown, used verbatim as every grader's
system prompt — editing that file changes every grader.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional, Union

from tmmf.tools import free_llm_client

SKILL = (Path(__file__).parents[2] / "skills" / "munger-company-researcher.md").read_text(
    encoding="utf-8"
)


def complete(prompt: str, task: str = "judge", system: Optional[str] = None) -> str:
    """Send one prompt to a free provider (routed by ``task``); return the text."""
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return free_llm_client.chat(messages, task=task)


def extract_json(text: str) -> Union[dict, list]:
    """Pull a JSON object/array out of an LLM reply.

    Prefers a ``<json>…</json>`` block (our prompt convention); otherwise takes
    the first ``{``/``[`` and lets ``json.JSONDecoder.raw_decode`` consume one
    balanced value — correct across nesting and braces-inside-strings, unlike a
    hand-rolled bracket scan, and it ignores any trailing prose the model adds.
    """
    m = re.search(r"<json>(.*?)</json>", text, re.DOTALL)
    src = m.group(1) if m else text
    start = min((i for i in (src.find("{"), src.find("[")) if i != -1), default=-1)
    if start == -1:
        raise ValueError("no JSON found in LLM reply")
    obj, _ = json.JSONDecoder().raw_decode(src, start)
    return obj
