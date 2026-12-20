"""Model-list transform for the Cloudflare Workers AI Responses lane.

``POST /ai/v1/responses`` is answered only by the GPT-OSS models (verified
live 2026-12-20: ``@cf/openai/gpt-oss-20b`` 200; Llama gets HTTP 400), so
the picker keeps exactly those entries from the search catalogue.
"""

from __future__ import annotations

from typing import Any

CHAT_TASK = "Text Generation"


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the GPT-OSS text-generation models.

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; ids pass through unchanged.
    """
    ids = []
    for m in entries:
        task = m.get("task")
        task_name = task.get("name") if isinstance(task, dict) else task
        name = m.get("name")
        if task_name == CHAT_TASK and isinstance(name, str) and "gpt-oss" in name:
            ids.append(name)
    return ids, {}
