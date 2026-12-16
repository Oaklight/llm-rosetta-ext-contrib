"""Tests for the Claude exchange's terminal login."""

from __future__ import annotations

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
