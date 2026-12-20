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


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the text-generation models.

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; ids pass through unchanged. Paid-gated
        models (``require_workers_paid`` in ``properties``) are kept: the
        property cannot be mapped onto the picker, and paid accounts need
        them.  Free-plan callers see them fail with HTTP 403 / code 5035.
    """
    ids = []
    for m in entries:
        task = m.get("task")
        task_name = task.get("name") if isinstance(task, dict) else task
        if task_name == CHAT_TASK and m.get("name"):
            ids.append(m["name"])
    return ids, {}


post_ir_transforms = (default_message_field("content", ""),)
pre_ir_transforms = ()
ir_transforms = (hoist_late_system_messages(),)
