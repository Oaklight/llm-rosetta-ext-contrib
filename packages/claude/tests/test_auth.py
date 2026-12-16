"""Tests for the Claude exchange's terminal login and refresh deadline."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm_rosetta.contracts.auth import AuthContext
from llm_rosetta_ext.claude import auth


def _ctx(tmp_path: Path) -> AuthContext:
    return AuthContext(
        provider="claude",
        config={"transport_options": {"env": {"CLAUDE_CONFIG_DIR": str(tmp_path)}}},
    )


def test_the_exchange_drives_the_terminal_login(monkeypatch):
    ctx = _ctx(Path("/tmp"))
    assert auth.EXCHANGE.can_login()

    monkeypatch.setattr(
        auth.ClaudeCliExchange,
        "begin_login",
        lambda self, ctx: {
            "authorization_url": "https://example.test/auth",
            "paste_label": "Paste the code",
        },
    )
    seen: dict[str, str] = {}

    def complete(self, ctx, code):
        seen["code"] = code
        return {"connected": True, "subject": "me@example.com"}

    monkeypatch.setattr(auth.ClaudeCliExchange, "complete_login", complete)
    monkeypatch.setattr(auth, "_ask_for_code", lambda pending: "code-123")

    assert auth.EXCHANGE.login(ctx) == {
        "connected": True,
        "subject": "me@example.com",
    }
    assert seen["code"] == "code-123"


def test_an_empty_login_code_cancels_the_pending_flow(monkeypatch):
    ctx = _ctx(Path("/tmp"))
    cancelled: list[str] = []

    monkeypatch.setattr(
        auth.ClaudeCliExchange,
        "begin_login",
        lambda self, ctx: {"authorization_url": "https://example.test/auth"},
    )
    monkeypatch.setattr(auth, "_ask_for_code", lambda pending: "")
    monkeypatch.setattr(auth, "cancel_cli_login", lambda key: cancelled.append(key))

    with pytest.raises(auth.AuthExchangeError, match="code or callback URL"):
        auth.EXCHANGE.login(ctx)
    assert cancelled == ["claude"]


def test_next_refresh_at_reads_status_milliseconds(monkeypatch):
    ctx = _ctx(Path("/tmp"))
    monkeypatch.setattr(auth, "_status", lambda ctx: {"expiresAt": 1797414790631})

    assert auth.EXCHANGE.next_refresh_at(ctx) == pytest.approx(1797414790.631)


def test_next_refresh_at_reads_credentials_file_milliseconds(
    tmp_path: Path, monkeypatch
):
    ctx = _ctx(tmp_path)
    (tmp_path / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"expiresAt": 1797414790631}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(auth, "_status", lambda ctx: None)

    assert auth.EXCHANGE.next_refresh_at(ctx) == pytest.approx(1797414790.631)


def test_next_refresh_at_accepts_seconds(tmp_path: Path, monkeypatch):
    ctx = _ctx(tmp_path)
    (tmp_path / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"expiresAt": 1797414790.631}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(auth, "_status", lambda ctx: None)

    assert auth.EXCHANGE.next_refresh_at(ctx) == pytest.approx(1797414790.631)


def test_next_refresh_at_returns_none_for_missing_or_broken_stores(
    tmp_path: Path, monkeypatch
):
    ctx = _ctx(tmp_path)
    monkeypatch.setattr(auth, "_status", lambda ctx: None)

    assert auth.EXCHANGE.next_refresh_at(ctx) is None

    (tmp_path / ".credentials.json").write_text("not json", encoding="utf-8")
    assert auth.EXCHANGE.next_refresh_at(ctx) is None

    (tmp_path / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"expiresAt": "bad"}}), encoding="utf-8"
    )
    assert auth.EXCHANGE.next_refresh_at(ctx) is None
