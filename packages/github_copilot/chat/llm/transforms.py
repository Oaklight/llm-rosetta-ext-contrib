"""GitHub Copilot Chat Completions body transforms for reasoning.

The Copilot model plane speaks OpenAI Chat Completions, with two observed
extensions (2026-12-20):

* **Request**: reasoning is selected with ``reasoning_effort`` (each model's
  catalog entry lists its supported values under
  ``capabilities.supports.reasoning_effort``).  ``copilot-api`` 0.26.7-era
  clients/proxies also send an Anthropic-style thinking budget to this same
  endpoint as a scalar ``thinking_budget`` field; core's Chat Completions
  converter writes the DeepSeek-style ``thinking: {type, budget_tokens}``
  object instead, so the post-IR request transform maps a budget-bearing
  ``thinking`` object onto ``thinking_budget``.
* **Response**: the trace may arrive on ``reasoning_text``,
  ``reasoning_content`` or ``reasoning`` (community ``copilot-api`` reads them
  in that order, on both non-stream ``message`` and stream ``delta``).  Core's
  Chat Completions converter reads only ``reasoning_content``, so the response
  transform normalizes the three aliases onto that field.  A ``reasoning_opaque``
  signature is left untouched; core has no field for it.

Both transforms are no-ops on bodies that carry no reasoning, so the lane's
non-reasoning models are unaffected.
"""

from __future__ import annotations

import logging
from typing import Any

from llm_rosetta.contracts.transform import NamedTransform

logger = logging.getLogger(__name__)

#: Response aliases in the precedence community ``copilot-api`` reads them.
_REASONING_ALIASES = ("reasoning_text", "reasoning_content", "reasoning")


def _pick_reasoning(holder: dict[str, Any]) -> str | None:
    """Return the first non-empty reasoning string, or ``""`` if one is empty."""
    values = [
        value
        for key in _REASONING_ALIASES
        if isinstance((value := holder.get(key)), str)
    ]
    if not values:
        return None
    for value in values:
        if value:
            return value
    return ""


def normalize_reasoning_fields(body: dict[str, Any]) -> dict[str, Any]:
    """Rename Copilot reasoning aliases to ``reasoning_content``.

    Applies to each choice's ``message`` (non-stream) and ``delta`` (stream).
    An existing non-empty ``reasoning_text`` wins over ``reasoning_content``
    and ``reasoning``, matching the upstream proxy's reader order; an empty
    alias never hides a non-empty value in another alias.
    """
    if not isinstance(body, dict):
        return body
    choices = body.get("choices")
    if not isinstance(choices, list):
        return body
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        for holder_key in ("message", "delta"):
            holder = choice.get(holder_key)
            if not isinstance(holder, dict):
                continue
            picked = _pick_reasoning(holder)
            if picked is not None:
                holder["reasoning_content"] = picked
    return body


def map_thinking_to_budget(body: dict[str, Any]) -> dict[str, Any]:
    """Map a ``thinking`` object to Copilot's scalar ``thinking_budget``.

    A positive integer ``budget_tokens`` becomes ``thinking_budget`` and the
    ``thinking`` object is removed.  A ``thinking`` object without a usable
    budget (for example ``adaptive``) has no Copilot Chat Completions spelling
    in the observed wire, so it is removed with a warning rather than sent as
    an unknown field.
    """
    if not isinstance(body, dict):
        return body
    thinking = body.get("thinking")
    if not isinstance(thinking, dict):
        return body
    body.pop("thinking", None)
    budget = thinking.get("budget_tokens")
    if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0:
        body["thinking_budget"] = budget
        return body
    logger.warning(
        "GitHub Copilot chat: dropped thinking object without a positive "
        "budget_tokens; Copilot expects reasoning_effort or thinking_budget"
    )
    return body


pre_ir_transforms = ()
post_ir_transforms = (
    NamedTransform(map_thinking_to_budget, "map_thinking_to_budget()"),
)
ir_transforms = ()
response_body_transforms = (
    NamedTransform(normalize_reasoning_fields, "normalize_reasoning_fields()"),
)
