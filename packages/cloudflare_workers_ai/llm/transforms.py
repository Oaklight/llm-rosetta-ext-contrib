"""Cloudflare Workers AI model-list transform.

``GET /accounts/{id}/ai/models/search`` answers the Cloudflare envelope
``{"result": [...], "success": true}``; each entry has ``name`` (the ``@cf/...``
id the chat endpoint accepts) and a ``task`` object whose ``name`` is the task
(``Text Generation``, ``Text Embeddings``, ...).  Only text generation belongs
in a chat picker.
"""

from __future__ import annotations

from typing import Any

from llm_rosetta.contracts.transform import hoist_late_system_messages

CHAT_TASK = "Text Generation"


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the text-generation models.

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; ids pass through unchanged.
    """
    ids = []
    for m in entries:
        task = m.get("task")
        task_name = task.get("name") if isinstance(task, dict) else task
        if task_name == CHAT_TASK and m.get("name"):
            ids.append(m["name"])
    return ids, {}


post_ir_transforms = ()
pre_ir_transforms = ()
ir_transforms = (hoist_late_system_messages(),)
