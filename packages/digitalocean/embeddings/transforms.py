"""Model-list transform for the DigitalOcean embeddings lane.

The catalogue carries no capability type, so the lane keeps only the ids that
answered ``POST /v1/embeddings`` with HTTP 200 in the live probe of
2026-12-20.  Ids pass through unchanged.
"""

from __future__ import annotations

from typing import Any

#: Ids verified live against /v1/embeddings on 2026-12-20.
EMBEDDING_IDS = frozenset(
    {
        "all-mini-lm-l6-v2",
        "bge-m3",
        "e5-large-v2",
        "gte-large-en-v1.5",
        "multi-qa-mpnet-base-dot-v1",
        "qwen3-embedding-0.6b",
    }
)


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the verified embedding model ids."""
    ids = []
    for entry in entries:
        model_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(model_id, str) and model_id in EMBEDDING_IDS:
            ids.append(model_id)
    return ids, {}
