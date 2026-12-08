"""The catalogue helpers: page parsing, pagination and header selection."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from llm_rosetta_ext.claude.transport.model_utils import (
    MAX_MODEL_PAGES,
    ModelListError,
    collect_model_entries,
    models_request_headers,
    page_query,
    parse_models_page,
)


class TestAPage:
    def test_entries_and_cursor(self):
        entries, has_more, last_id = parse_models_page(
            {
                "data": [{"id": "a"}, {"id": "b"}],
                "has_more": True,
                "last_id": "b",
            }
        )

        assert [entry["id"] for entry in entries] == ["a", "b"]
        assert has_more is True and last_id == "b"

    def test_an_entry_without_an_id_is_dropped(self):
        entries, _, _ = parse_models_page(
            {"data": [{"display_name": "x"}, {"id": "a"}]}
        )

        assert [entry["id"] for entry in entries] == ["a"]

    def test_a_page_without_has_more_is_the_last(self):
        _, has_more, last_id = parse_models_page({"data": [{"id": "a"}]})

        assert has_more is False and last_id == "a"

    def test_a_non_list_data_is_empty(self):
        assert parse_models_page({"data": {"id": "a"}})[0] == []


class TestFollowingTheCursor:
    def test_pages_are_followed_and_deduplicated(self):
        pages = {
            None: {
                "data": [{"id": "a"}, {"id": "b"}],
                "has_more": True,
                "last_id": "b",
            },
            "b": {"data": [{"id": "b"}, {"id": "c"}], "has_more": False},
        }
        seen: list[str | None] = []

        async def fetch(cursor: str | None) -> dict[str, Any]:
            seen.append(cursor)
            return pages[cursor]

        entries = asyncio.run(collect_model_entries(fetch))

        assert [entry["id"] for entry in entries] == ["a", "b", "c"]
        assert seen == [None, "b"]

    def test_a_repeated_cursor_ends_the_read(self):
        async def fetch(cursor: str | None) -> dict[str, Any]:
            return {"data": [{"id": "a"}], "has_more": True, "last_id": "a"}

        assert len(asyncio.run(collect_model_entries(fetch))) == 1

    def test_a_runaway_cursor_is_refused(self):
        calls = 0

        async def fetch(cursor: str | None) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return {
                "data": [{"id": f"m{calls}"}],
                "has_more": True,
                "last_id": f"c{calls}",
            }

        with pytest.raises(ModelListError, match=str(MAX_MODEL_PAGES)):
            asyncio.run(collect_model_entries(fetch))

    def test_a_page_that_is_not_an_object_is_refused(self):
        async def fetch(cursor: str | None) -> Any:
            return ["not", "a", "page"]

        with pytest.raises(ModelListError, match="not an object"):
            asyncio.run(collect_model_entries(fetch))


class TestTheQuery:
    def test_the_first_page_asks_for_a_limit(self):
        assert page_query(None) == "?limit=100"

    def test_a_cursor_is_url_encoded(self):
        assert page_query("a/b+c") == "?limit=100&after_id=a%2Fb%2Bc"


class TestTheHeaders:
    def test_the_credential_and_version_markers_are_kept(self):
        headers = models_request_headers(
            {
                "Authorization": "Bearer t",
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "oauth-2025-04-20",
                "user-agent": "claude-cli/2.1.299 (external, cli)",
                "x-app": "cli",
            }
        )

        assert headers["Authorization"] == "Bearer t"
        assert headers["anthropic-beta"] == "oauth-2025-04-20"
        assert headers["x-app"] == "cli"

    def test_body_and_connection_headers_are_dropped(self):
        headers = models_request_headers(
            {
                "authorization": "Bearer t",
                "content-type": "application/json",
                "content-length": "10",
                "accept-encoding": "gzip",
                "host": "relay",
                "connection": "keep-alive",
            }
        )

        assert set(headers) == {"authorization", "anthropic-version"}

    def test_an_api_key_lane_is_accepted(self):
        assert (
            models_request_headers({"x-api-key": "sk-test"})["x-api-key"] == "sk-test"
        )

    def test_no_credential_names_the_sign_in(self):
        with pytest.raises(ModelListError, match="Sign in"):
            models_request_headers({"content-type": "application/json"})
