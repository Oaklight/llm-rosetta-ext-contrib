"""ChatGPT web lane: the model list the web backend answers.

The web backend answers ``GET /backend-api/models`` with
``{"models": [{slug, title, enabled, is_hidden, ...}]}``.  It lists entries the
account cannot select (disabled or hidden) beside real choices, so the list
offered in the admin is filtered the way the web picker filters it.  The slug
is the id the web conversation call expects, so nothing is renamed.

The shim loader picks this module up by convention (``model_list_transform``)
and the admin's model fetch calls it with the models array.
"""

from __future__ import annotations

from typing import Any


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Return the selectable web model slugs, in the server's order.

    Args:
        entries: Model entries from the web backend's listing.

    Returns:
        ``(model_ids, upstream_map)``.  An id is the web slug itself, so the
        map is empty.
    """
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("enabled") is False
            or entry.get("is_hidden") is True
            or entry.get("disabled") is True
        ):
            continue
        slug = entry.get("slug") or entry.get("id")
        if isinstance(slug, str) and slug and slug not in ids:
            ids.append(slug)
    return ids, {}
