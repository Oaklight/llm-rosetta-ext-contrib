"""Reading the Claude model catalogue from the CLI's own upstream request.

The Claude lane never holds a token.  A turn's loopback relay already sees the
request the CLI built and signed; the model listing reuses that request's
headers for one ``GET /v1/models`` against the same upstream, so the credential
stays in the path the CLI itself uses.

This module holds the parts that need no network: the page parser, the
pagination loop and the header selection.  The relay performs the I/O.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import quote

#: Where the Anthropic API lists a token's models.
MODELS_PATH = "/v1/models"

#: Models requested per page; the endpoint caps a page itself.
MODEL_PAGE_LIMIT = 100

#: A hard stop, so a broken ``has_more`` can never loop forever.
MAX_MODEL_PAGES = 20

#: The request headers the listing may reuse.  Everything else belongs to the
#: turn's POST body (content type/length) or to the connection.
_COPIED_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "anthropic-version",
        "anthropic-beta",
        "user-agent",
        "x-app",
    }
)

#: The credential header names a listing needs, at least one of them.
_AUTH_HEADERS = ("authorization", "x-api-key")

#: Sent when the CLI's request carried no version header of its own.
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"


class ModelListError(RuntimeError):
    """The catalogue could not be read, with a message fit for the admin."""


def parse_models_page(
    body: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], bool, str | None]:
    """Split one listing page into its entries and its cursor.

    Args:
        body: The parsed ``/v1/models`` answer.

    Returns:
        ``(entries, has_more, last_id)``.  Entries without an ``id`` are
        dropped; a page that omits ``has_more`` is the last one.
    """
    raw = body.get("data")
    entries = (
        [entry for entry in raw if isinstance(entry, dict) and entry.get("id")]
        if isinstance(raw, list)
        else []
    )
    has_more = bool(body.get("has_more")) and bool(entries)
    last_id = body.get("last_id")
    if not isinstance(last_id, str) or not last_id:
        last_id = entries[-1]["id"] if entries else None
    return entries, has_more, last_id


async def collect_model_entries(
    fetch_page: Callable[[str | None], Awaitable[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Follow the listing's cursor and return every entry, in server order.

    Args:
        fetch_page: Reads one page; called with ``None`` first, then with the
            previous page's ``last_id`` while it reports ``has_more``.

    Returns:
        The entries, deduplicated by ``id`` and preserving the server's order.

    Raises:
        ModelListError: A page is malformed or the pagination never ends
            within :data:`MAX_MODEL_PAGES`.
    """
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(MAX_MODEL_PAGES):
        page = await fetch_page(cursor)
        if not isinstance(page, Mapping):
            raise ModelListError("claude_cli: the model listing is not an object")
        batch, has_more, last_id = parse_models_page(page)
        for entry in batch:
            if entry["id"] not in seen:
                seen.add(entry["id"])
                entries.append(entry)
        if not has_more or not last_id or last_id == cursor:
            return entries
        cursor = last_id
    raise ModelListError(
        f"claude_cli: the model listing did not end within {MAX_MODEL_PAGES} pages"
    )


def page_query(cursor: str | None) -> str:
    """The query string for one listing page.

    Args:
        cursor: The previous page's ``last_id``, or ``None`` for the first.
    """
    query = f"?limit={MODEL_PAGE_LIMIT}"
    if cursor:
        query += f"&after_id={quote(str(cursor), safe='')}"
    return query


def models_request_headers(cli_headers: Mapping[str, str]) -> dict[str, str]:
    """The headers a listing reuses from the CLI's own request.

    Only the credential and the version markers travel: the turn's body
    headers would describe a POST, and the connection headers belong to the
    relay's outbound socket.  ``accept-encoding`` is dropped so the answer
    arrives as the JSON this module parses.

    Args:
        cli_headers: The headers the CLI sent to the relay.

    Returns:
        The headers to send with the listing, under their original names.

    Raises:
        ModelListError: Neither an ``authorization`` nor an ``x-api-key``
            header was present, which means the CLI's request carried no
            credential this lane can reuse.
    """
    selected = {
        name: value
        for name, value in cli_headers.items()
        if name.lower() in _COPIED_HEADERS
    }
    lowered = {name.lower() for name in selected}
    if not any(name in lowered for name in _AUTH_HEADERS):
        raise ModelListError(
            "claude_cli: the CLI's request carried no authorization or "
            "x-api-key header, so its model list cannot be read; sign the "
            "lane in again with the credential panel's Sign in button"
        )
    if "anthropic-version" not in lowered:
        selected["anthropic-version"] = DEFAULT_ANTHROPIC_VERSION
    return selected


__all__ = [
    "DEFAULT_ANTHROPIC_VERSION",
    "MAX_MODEL_PAGES",
    "MODELS_PATH",
    "MODEL_PAGE_LIMIT",
    "ModelListError",
    "collect_model_entries",
    "models_request_headers",
    "page_query",
    "parse_models_page",
]
