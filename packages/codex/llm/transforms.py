"""Codex backend: the request-side fields its route requires.

The Codex backend keeps no server-side conversation state and rejects a
request that omits ``store`` or sets it true (``400 Store must be set to
false``).  The response echo's ``store`` is the shim's ``store_default``;
this transform is the request side of the same fact.
"""

from __future__ import annotations

from llm_rosetta.contracts.transform import force_fields, hoist_late_system_messages

#: The route answers ``400 {"detail":"System messages are not allowed"}`` for a
#: ``system``/``developer`` item anywhere in ``input``, the first one included.
#: A Responses client that sends its prompt as an input item (Claude Agent SDK
#: does) trips it, as does a mid-conversation system message converted from
#: another format.  Leading items move into ``instructions`` and late ones
#: become ``<system>`` user turns, so this lane cannot do without the hoist.
ir_transforms = (hoist_late_system_messages(),)

#: Applied after IR conversion, so the body is already in Responses shape.
post_ir_transforms = (force_fields(store=False),)
