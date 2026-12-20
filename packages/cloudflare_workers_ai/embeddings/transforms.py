"""Model-list transform for the Cloudflare Workers AI embeddings lane.

The search catalogue mixes every task.  Only ``Text Embeddings`` entries
answer ``/embeddings`` with an OpenAI-shaped body; the multimodal embedding
models (e.g. ``@cf/google/embeddinggemma-2``) reject the plain-text input
with HTTP 400, so they are excluded.  Verified live 2026-12-20.
"""

from __future__ import annotations

from typing import Any

EMBEDDING_TASK = "Text Embeddings"


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the text-embedding models.

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; ids pass through unchanged.
    """
    ids = []
    for m in entries:
        task = m.get("task")
        task_name = task.get("name") if isinstance(task, dict) else task
        if task_name == EMBEDDING_TASK and m.get("name"):
            ids.append(m["name"])
    return ids, {}
