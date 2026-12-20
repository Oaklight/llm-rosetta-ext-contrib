"""ModelScope model-list transform.

``GET /v1/models`` answers the OpenAI list envelope with entries shaped
``{"id": "org/Model", "object": "", "owned_by": "system", "created": ...}`` —
no type or capability field, so the chat picker cannot tell a chat model from
an image model by metadata.  As of 2026-12-20 the catalogue carries exactly
two image-editing models, identifiable only by id; they would fail every
chat request, so the transform drops them.  Everything else passes through
unchanged.
"""

from __future__ import annotations

from typing import Any


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Drop image-generation models; keep the rest with ids unchanged."""
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        if "image" in model_id.lower():
            continue
        ids.append(model_id)
    return ids, {}


pre_ir_transforms = ()
post_ir_transforms = ()
ir_transforms = ()
response_body_transforms = ()
