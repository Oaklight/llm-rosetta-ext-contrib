"""Codex backend: the request-side fields its route requires.

The Codex backend keeps no server-side conversation state and rejects a
request that omits ``store`` or sets it true (``400 Store must be set to
false``).  The response echo's ``store`` is the shim's ``store_default``;
this transform is the request side of the same fact.
"""

from __future__ import annotations

from llm_rosetta.contracts.transform import force_fields

#: Applied after IR conversion, so the body is already in Responses shape.
post_ir_transforms = (force_fields(store=False),)
