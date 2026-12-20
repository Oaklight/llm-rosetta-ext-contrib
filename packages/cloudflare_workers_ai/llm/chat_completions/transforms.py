"""Cloudflare Workers AI model-list and request transforms.

``GET /accounts/{id}/ai/models/search`` answers the Cloudflare envelope
``{"result": [...], "success": true}``; each entry has ``name`` (the ``@cf/...``
id the chat endpoint accepts) and a ``task`` object whose ``name`` is the task
(``Text Generation``, ``Text Embeddings``, ...).  Only text generation belongs
in a chat picker.

The request fix-ups live here too.  Workers AI rejects an assistant message
whose ``content`` is JSON null with HTTP 400 ("required properties at
'/messages/N' are 'role,content'"), which is exactly what the OpenAI shape
uses for assistant tool-call turns.  ``default_message_field("content", "")``
on the outgoing body repairs that one field; ``hoist_late_system_messages``
keeps system turns ahead of the conversation.
"""

from __future__ import annotations

from typing import Any

from llm_rosetta.contracts.transform import (
    default_message_field,
    hoist_late_system_messages,
)

CHAT_TASK = "Text Generation"


# The Clef decision models are catalogued as ``Text Generation`` but only the
# native decision route can serve them; a chat call to one always fails 400.
_DECISION_PREFIX = "@cf/cloudflare/clef"


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the text-generation models (minus the Clef decision family).

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; ids pass through unchanged. Paid-gated
        models (``require_workers_paid`` in ``properties``) are kept: the
        property cannot be mapped onto the picker, and paid accounts need
        them.  Free-plan callers see them fail with HTTP 403 / code 5035.
        Clef decision models are excluded: they only serve the decision
        route, which the ``cloudflare_workers_ai--clef`` lane targets.
    """
    ids = []
    for m in entries:
        task = m.get("task")
        task_name = task.get("name") if isinstance(task, dict) else task
        name = m.get("name")
        if task_name == CHAT_TASK and name and not name.startswith(_DECISION_PREFIX):
            ids.append(name)
    return ids, {}


post_ir_transforms = (default_message_field("content", ""),)
pre_ir_transforms = ()
ir_transforms = (hoist_late_system_messages(),)
