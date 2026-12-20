"""Model-list transform for the Cloudflare Clef decisions lane.

The search catalogue lists the Clef models under the ``Text Generation``
task, mixed in with every chat model.  This lane serves exactly one model,
``@cf/cloudflare/clef`` — the route's ``default_path`` is static
(``/run/@cf/cloudflare/clef``) and core's typed pipeline cannot substitute a
``{model}`` placeholder in ``default_path``, so the sibling variants
(clef-2, clef-flash, clef-omni) are deliberately not listed here until core
supports per-request paths on typed lanes.

``upstream_map`` maps the catalogue id to the short selector the route's
body validator requires (``^\\s*(clef|clef-flash)\\s*$``); the gateway uses it
when the lane is bulk-added, and manual setups must set the upstream model to
``clef``.
"""

from __future__ import annotations

from typing import Any

_CLEF = "@cf/cloudflare/clef"


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Keep only ``@cf/cloudflare/clef``; map it to the upstream selector.

    Args:
        entries: Search entries (the ``result`` list).

    Returns:
        ``(model_ids, upstream_map)``; the id passes through unchanged, the
        upstream name is the short ``clef`` selector the route requires.
    """
    ids = [
        entry["name"]
        for entry in entries
        if isinstance(entry, dict) and entry.get("name") == _CLEF
    ]
    return ids, {_CLEF: "clef"}
