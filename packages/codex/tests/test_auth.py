"""Codex CLI credential reuse: read-only, fail-closed."""

from __future__ import annotations

import asyncio
import base64
import json
import stat
import time
from pathlib import Path

import pytest

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    InteractiveSetupRequired,
)

from llm_rosetta_ext.codex import auth as codex_auth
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


# ---------------------------------------------------------------------------
# The lane's own device sign-in
# ---------------------------------------------------------------------------


class _Net:
    """Scripted stand-in for ``auth._request``: one answer per URL, in order."""

    def __init__(self, script: dict[str, list]):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, *, data, form=False, secrets=()):
        self.calls.append((url, dict(data)))
        step = self.script[url].pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _tokens(account="acct-9", exp_in=3600, refresh="r1"):
    auth = {
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account,
            "chatgpt_plan_type": "pro",
        }
    }
    return {
        "access_token": _jwt({"exp": time.time() + exp_in, **auth}),
        "id_token": _jwt({"sub": "u", **auth}),
        "refresh_token": refresh,
    }


@pytest.fixture()
def lane_ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nohome"))
    return AuthContext(provider="codex", state_dir=str(tmp_path / "state"))


def _start():
    return {"device_auth_id": "da-secret", "user_code": "ABCD-EFGH", "interval": "5"}


def test_begin_login_returns_the_user_code_and_hides_the_device_id(
    lane_ctx, monkeypatch
):
    net = _Net({codex_auth.USERCODE_URL: [_start()]})
    monkeypatch.setattr(codex_auth, "_request", net)
    info = EXCHANGE.begin_login(lane_ctx)
    assert info["user_code"] == "ABCD-EFGH"
    assert info["authorization_url"] == codex_auth.VERIFICATION_URI
    assert "da-secret" not in json.dumps(info)
    pending = Path(lane_ctx.state_dir) / "pending-login.json"
    assert stat.S_IMODE(pending.stat().st_mode) == 0o600


def test_complete_login_waits_then_stores_a_private_record(lane_ctx, monkeypatch):
    refused = codex_auth._Refused(403, "pending")
    grant = {"authorization_code": "code-x", "code_verifier": "ver-x"}
    net = _Net(
        {
            codex_auth.USERCODE_URL: [_start()],
            codex_auth.DEVICE_TOKEN_URL: [refused, grant],
            codex_auth.TOKEN_URL: [_tokens()],
        }
    )
    monkeypatch.setattr(codex_auth, "_request", net)
    EXCHANGE.begin_login(lane_ctx)
    with pytest.raises(AuthExchangeError, match="not approved yet"):
        EXCHANGE.complete_login(lane_ctx, "")
    summary = EXCHANGE.complete_login(lane_ctx, "")
    assert summary["connected"] is True and summary["account_id"] == "acct-9"
    assert summary["plan"] == "pro"
    assert "access_token" not in summary and "refresh_token" not in summary
    record = Path(lane_ctx.state_dir) / "credential.json"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert not (Path(lane_ctx.state_dir) / "pending-login.json").exists()
    exchange = net.calls[-1][1]
    assert (
        exchange["grant_type"] == "authorization_code"
        and exchange["code_verifier"] == "ver-x"
    )
    assert EXCHANGE.needs_interactive_setup(lane_ctx) is False
    assert EXCHANGE.account_id(lane_ctx) == "acct-9"


def test_a_hard_polling_error_fails_with_scrubbed_context(lane_ctx, monkeypatch):
    net = _Net(
        {
            codex_auth.USERCODE_URL: [_start()],
            codex_auth.DEVICE_TOKEN_URL: [codex_auth._Refused(500, "boom")],
        }
    )
    monkeypatch.setattr(codex_auth, "_request", net)
    EXCHANGE.begin_login(lane_ctx)
    with pytest.raises(AuthExchangeError, match="failed \\(500\\)"):
        EXCHANGE.complete_login(lane_ctx, "")


def test_complete_without_begin_and_expired_pending_are_errors(lane_ctx, monkeypatch):
    with pytest.raises(AuthExchangeError, match="no sign-in is in progress"):
        EXCHANGE.complete_login(lane_ctx, "")
    monkeypatch.setattr(
        codex_auth, "_request", _Net({codex_auth.USERCODE_URL: [_start()]})
    )
    EXCHANGE.begin_login(lane_ctx)
    monkeypatch.setattr(codex_auth, "_now", lambda: time.time() + 10_000)
    with pytest.raises(AuthExchangeError, match="expired"):
        EXCHANGE.complete_login(lane_ctx, "")


def test_a_start_without_a_device_code_is_refused(lane_ctx, monkeypatch):
    monkeypatch.setattr(
        codex_auth, "_request", _Net({codex_auth.USERCODE_URL: [{"user_code": "X"}]})
    )
    with pytest.raises(AuthExchangeError, match="did not return a device code"):
        EXCHANGE.begin_login(lane_ctx)


def _install(ctx, tokens):
    codex_auth._save_record(ctx, codex_auth._record_from(tokens))


def test_a_fresh_record_is_served_without_the_network(lane_ctx, monkeypatch):
    tokens = _tokens()
    _install(lane_ctx, tokens)
    monkeypatch.setattr(codex_auth, "_request", _Net({}))
    assert asyncio.run(EXCHANGE.credential(lane_ctx)) == tokens["access_token"]


def test_a_stale_record_is_refreshed_and_the_rotated_token_kept(lane_ctx, monkeypatch):
    _install(lane_ctx, _tokens(exp_in=10, refresh="old"))
    fresh = _tokens(refresh="new")
    net = _Net({codex_auth.TOKEN_URL: [fresh]})
    monkeypatch.setattr(codex_auth, "_request", net)
    assert asyncio.run(EXCHANGE.credential(lane_ctx)) == fresh["access_token"]
    assert (
        net.calls[0][1]["grant_type"] == "refresh_token"
        and net.calls[0][1]["refresh_token"] == "old"
    )
    stored = json.loads((Path(lane_ctx.state_dir) / "credential.json").read_text())
    assert stored["refresh_token"] == "new"


def test_a_refresh_without_a_new_refresh_token_keeps_the_old_one(lane_ctx, monkeypatch):
    _install(lane_ctx, _tokens(exp_in=10, refresh="keep"))
    answer = _tokens()
    del answer["refresh_token"]
    monkeypatch.setattr(codex_auth, "_request", _Net({codex_auth.TOKEN_URL: [answer]}))
    asyncio.run(EXCHANGE.credential(lane_ctx))
    stored = json.loads((Path(lane_ctx.state_dir) / "credential.json").read_text())
    assert stored["refresh_token"] == "keep"


def test_a_rejected_refresh_asks_for_a_new_sign_in(lane_ctx, monkeypatch):
    _install(lane_ctx, _tokens(exp_in=10))
    monkeypatch.setattr(
        codex_auth,
        "_request",
        _Net({codex_auth.TOKEN_URL: [codex_auth._Refused(400, "invalid_grant")]}),
    )
    with pytest.raises(InteractiveSetupRequired):
        asyncio.run(EXCHANGE.credential(lane_ctx))


def test_the_own_record_wins_over_the_cli_file(lane_ctx, tmp_path, monkeypatch):
    home = tmp_path / "cli"
    _write_codex(home, _chatgpt_auth("cli-acct"))
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert EXCHANGE.account_id(lane_ctx) == "cli-acct"
    assert EXCHANGE.describe(lane_ctx)["source"] == "Codex CLI auth.json"
    _install(lane_ctx, _tokens("own-acct"))
    assert EXCHANGE.account_id(lane_ctx) == "own-acct"
    assert EXCHANGE.describe(lane_ctx)["source"] == "device sign-in"


def test_revoke_removes_only_the_own_record(lane_ctx, tmp_path, monkeypatch):
    home = tmp_path / "cli"
    cli = _write_codex(home, _chatgpt_auth())
    monkeypatch.setenv("CODEX_HOME", str(home))
    _install(lane_ctx, _tokens())
    assert EXCHANGE.revoke(lane_ctx) is False
    assert not (Path(lane_ctx.state_dir) / "credential.json").exists()
    assert cli.exists()


def test_no_record_and_no_cli_file_needs_sign_in(lane_ctx):
    assert EXCHANGE.needs_interactive_setup(lane_ctx) is True
    assert EXCHANGE.describe(lane_ctx) is None
