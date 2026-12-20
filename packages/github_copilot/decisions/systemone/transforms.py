"""Model-list filter for the Copilot System One Decisions lane."""

from __future__ import annotations

from typing import Any


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep decision models whose `supported_endpoints` names `/v1/systemone`."""
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        endpoints = entry.get("supported_endpoints")
        if not isinstance(endpoints, list) or "/v1/systemone" not in endpoints:
            continue
        model_id = entry.get("id")
        if isinstance(model_id, str) and model_id:
            ids.append(model_id)
    return ids, {}
