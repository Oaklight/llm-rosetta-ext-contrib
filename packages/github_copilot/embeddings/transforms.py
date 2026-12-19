"""Model-list filter for the Copilot embeddings lane.

The account's `/models` call returns every capability type (chat, embeddings,
decisions).  The embeddings picker should show only entries whose
`capabilities.type` is ``embeddings``.
"""

from __future__ import annotations

from typing import Any


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep the `capabilities.type == "embeddings"` slice, ids unchanged."""
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        caps = entry.get("capabilities")
        if not isinstance(caps, dict) or caps.get("type") != "embeddings":
            continue
        model_id = entry.get("id")
        if isinstance(model_id, str) and model_id:
            ids.append(model_id)
    return ids, {}
