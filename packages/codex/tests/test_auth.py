"""Codex CLI credential reuse: read-only, fail-closed."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    InteractiveSetupRequired,
)

from llm_rosetta_ext.codex.auth import EXCHANGE


def _b64(payload: dict) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=")
    return raw.decode()


def _jwt(claims: dict) -> str:
    return f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.sig"


def _write_codex(home: Path, body: dict) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "auth.json"
    path.write_text(json.dumps(body))
    return path


def _chatgpt_auth(account: str = "acct-1", exp_in: float = 3600) -> dict:
    exp = time.time() + exp_in
    auth = {
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account,
            "chatgpt_plan_type": "plus",
        }
    }
    return {
        "tokens": {
            "access_token": _jwt({"exp": exp, **auth}),
            "id_token": _jwt({"sub": "user-1", **auth}),
            "refresh_token": "refresh",
            "account_id": account,
        },
        "last_refresh": "2026-12-20T00:00:00Z",
    }


@pytest.fixture()
def codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def _ctx(tmp_path: Path) -> AuthContext:
    return AuthContext(provider="codex", state_dir=str(tmp_path / "state"))


def test_missing_file_needs_login(codex_home, tmp_path):
    ctx = _ctx(tmp_path)
    assert EXCHANGE.needs_interactive_setup(ctx) is True
    with pytest.raises(InteractiveSetupRequired):
        import asyncio

        asyncio.run(EXCHANGE.credential(ctx))


def test_reads_the_access_token_and_account(codex_home, tmp_path):
    _write_codex(codex_home, _chatgpt_auth("acct-42"))
    ctx = _ctx(tmp_path)
    assert EXCHANGE.needs_interactive_setup(ctx) is False
    import asyncio

    token = asyncio.run(EXCHANGE.credential(ctx))
    assert token.count(".") == 2
    assert EXCHANGE.account_id(ctx) == "acct-42"


def test_expired_token_asks_for_login_not_silent_refresh(codex_home, tmp_path):
    _write_codex(codex_home, _chatgpt_auth("acct-1", exp_in=-60))
    ctx = _ctx(tmp_path)
    import asyncio

    with pytest.raises(InteractiveSetupRequired):
        asyncio.run(EXCHANGE.credential(ctx))


def test_api_key_sign_in_is_refused_with_a_pointer(codex_home, tmp_path):
    _write_codex(codex_home, {"OPENAI_API_KEY": "sk-test"})
    ctx = _ctx(tmp_path)
    import asyncio

    with pytest.raises(AuthExchangeError, match="API key"):
        asyncio.run(EXCHANGE.credential(ctx))


def test_describe_reports_plan_without_secrets(codex_home, tmp_path):
    _write_codex(codex_home, _chatgpt_auth("acct-9"))
    ctx = _ctx(tmp_path)
    info = EXCHANGE.describe(ctx)
    assert info["connected"] is True
    assert info["account_id"] == "acct-9"
    assert info["plan"] == "plus"
    assert "access" not in json.dumps(info)


def test_default_role_serves_the_model_credential(codex_home, tmp_path):
    _write_codex(codex_home, _chatgpt_auth())
    ctx = _ctx(tmp_path)
    import asyncio

    assert asyncio.run(EXCHANGE.credential_for(ctx, "api_key"))
