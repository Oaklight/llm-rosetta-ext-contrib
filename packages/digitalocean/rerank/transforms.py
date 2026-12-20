"""Model-list transform for the DigitalOcean rerank lane.

The catalogue carries no capability type, so the lane keeps only the ids that
answered ``POST /v1/rerank`` with HTTP 200 in the live probe of 2026-12-20.
"""

from __future__ import annotations

from typing import Any

#: Ids verified live against /v1/rerank on 2026-12-20.
RERANK_IDS = frozenset({"bge-reranker-v2-m3"})


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the verified reranker ids."""
    ids = []
    for entry in entries:
        model_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(model_id, str) and model_id in RERANK_IDS:
            ids.append(model_id)
    return ids, {}
