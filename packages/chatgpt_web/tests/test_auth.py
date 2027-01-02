"""The ChatGPT web credential exchange: cookie in, web token out."""

from __future__ import annotations

import asyncio
import base64
import json
import time

import pytest
from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    InteractiveSetupRequired,
)

from llm_rosetta_ext.chatgpt_web import auth as auth_module
from llm_rosetta_ext.chatgpt_web.auth import (
    ChatGPTWebAuth,
    _normalize_source,
    _record_from_token,
)


def _jwt(claims: dict, *, exp_offset: float = 3600.0) -> str:
    payload = dict(claims)
    payload.setdefault("exp", int(time.time() + exp_offset))
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode())
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{raw}.sig"


def _ctx(tmp_path, *, key: str = "") -> AuthContext:
    return AuthContext(provider="chatgpt-web", state_dir=str(tmp_path), input_key=key)


def test_normalize_source_accepts_cookie_export_header_and_jwt():
    export = json.dumps(
        [
            {"name": "__Secure-next-auth.session-token", "value": "abc"},
            {"name": "oai-did", "value": "did-1"},
        ]
    )
    kind, value = _normalize_source(export)
    assert kind == "cookie"
    assert value == "__Secure-next-auth.session-token=abc; oai-did=did-1"

    kind, value = _normalize_source("__Secure-next-auth.session-token=xyz")
    assert (kind, value) == ("cookie", "__Secure-next-auth.session-token=xyz")

    kind, value = _normalize_source("opaque-token-value")
    assert kind == "cookie"
    assert "__Secure-next-auth.session-token=opaque-token-value" in value
    assert "__Secure-authjs.session-token=opaque-token-value" in value

    token = _jwt({"sub": "user-1"})
    assert _normalize_source(token) == ("access_token", token)
    assert _normalize_source("   ") == ("", "")


def test_chunked_session_cookie_is_joined_in_order():
    header = (
        "__Secure-next-auth.session-token.0=aaa; oai-did=did; "
        "__Secure-next-auth.session-token.1=bbb"
    )
    kind, value = _normalize_source(header)
    assert kind == "cookie"
    assert value == "__Secure-next-auth.session-token=aaabbb; oai-did=did"


def test_chunked_cookie_export_is_joined_numerically():
    export = json.dumps(
        [
            {"name": "__Secure-next-auth.session-token.10", "value": "c"},
            {"name": "__Secure-next-auth.session-token.2", "value": "b"},
            {"name": "__Secure-next-auth.session-token.1", "value": "a"},
        ]
    )
    kind, value = _normalize_source(export)
    assert kind == "cookie"
    assert value == "__Secure-next-auth.session-token=abc"


def test_base_cookie_wins_over_stray_chunks():
    header = (
        "__Secure-next-auth.session-token=full; "
        "__Secure-next-auth.session-token.0=chunk"
    )
    kind, value = _normalize_source(header)
    assert kind == "cookie"
    assert value == header


def test_session_cookie_is_exchanged_and_cached(tmp_path, monkeypatch):
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return {
            "accessToken": _jwt(
                {"https://api.openai.com/auth": {"chatgpt_account_id": "acct-1"}}
            ),
            "user": {"id": "user-1", "email": "a@example.com", "name": "A"},
        }

    monkeypatch.setattr(auth_module, "_fetch_session", fake_fetch)
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path, key="__Secure-next-auth.session-token=abc")
    assert exchange.needs_interactive_setup(ctx) is False
    token = asyncio.run(exchange.credential(ctx))
    assert token.count(".") == 2
    assert len(calls) == 1
    # A second read reuses the stored token without another session call.
    assert asyncio.run(exchange.credential(ctx)) == token
    assert len(calls) == 1
    assert exchange.account_id(ctx) == "acct-1"
    summary = exchange.describe(ctx)
    assert summary["connected"] is True
    assert summary["email"] == "a@example.com"
    assert "token" not in json.dumps(summary).lower() or "accessToken" not in summary


def test_expired_record_is_refreshed_from_the_stored_cookie(tmp_path, monkeypatch):
    calls = []

    def fake_fetch(cookie):
        calls.append(cookie)
        return {"accessToken": _jwt({"sub": "u"}), "user": {"email": "a@example.com"}}

    monkeypatch.setattr(auth_module, "_fetch_session", fake_fetch)
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path, key="__Secure-next-auth.session-token=abc")
    asyncio.run(exchange.credential(ctx))
    record_path = tmp_path / "credential.json"
    record = json.loads(record_path.read_text())
    record["expires_at"] = time.time() - 10
    record_path.write_text(json.dumps(record))

    ctx2 = _ctx(tmp_path)  # no input key: the stored cookie refreshes the token
    token = asyncio.run(exchange.credential(ctx2))
    assert token.count(".") == 2
    assert len(calls) == 2
    assert calls[1] == "__Secure-next-auth.session-token=abc"


def test_missing_credential_asks_for_setup(tmp_path):
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path)
    assert exchange.needs_interactive_setup(ctx) is True
    with pytest.raises(InteractiveSetupRequired):
        asyncio.run(exchange.credential(ctx))


def test_expired_access_token_without_cookie_asks_for_setup(tmp_path):
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path, key=_jwt({"sub": "u"}, exp_offset=-10))
    with pytest.raises(InteractiveSetupRequired):
        asyncio.run(exchange.credential(ctx))


def test_rejected_cookie_is_an_exchange_error(tmp_path, monkeypatch):
    def fake_fetch(cookie):
        raise auth_module._Refused(401)

    monkeypatch.setattr(auth_module, "_fetch_session", fake_fetch)
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path, key="__Secure-next-auth.session-token=bad")
    with pytest.raises(AuthExchangeError):
        asyncio.run(exchange.credential(ctx))


def test_install_adopts_a_cookie_and_reports_without_tokens(tmp_path, monkeypatch):
    def fake_fetch(cookie):
        return {
            "accessToken": _jwt({"sub": "u", "email": "a@example.com"}),
            "user": {"id": "u", "email": "a@example.com", "name": "A"},
        }

    monkeypatch.setattr(auth_module, "_fetch_session", fake_fetch)
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path)
    summary = exchange.install(
        ctx, {"session_cookie": "__Secure-next-auth.session-token=abc"}
    )
    assert summary["connected"] is True
    assert summary["email"] == "a@example.com"
    assert "abc" not in json.dumps(summary)
    assert exchange.needs_interactive_setup(ctx) is False
    assert asyncio.run(exchange.credential(ctx)).count(".") == 2


def test_install_adopts_a_bare_access_token(tmp_path):
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path)
    token = _jwt({"sub": "u"})
    summary = exchange.install(ctx, {"access_token": token})
    assert summary["source"] == "access token"
    assert asyncio.run(exchange.credential(ctx)) == token


def test_fields_are_empty_so_the_panel_uses_the_record_textarea():
    # A chatgpt.com session cookie is ~4 KB; the panel's setup fields are
    # capped at 200 characters, so the exchange declares none and takes a
    # JSON record through the credential install path instead.
    assert ChatGPTWebAuth().fields() == ()


def test_install_accepts_the_api_key_spelling(tmp_path, monkeypatch):
    monkeypatch.setattr(
        auth_module,
        "_fetch_session",
        lambda cookie: {"accessToken": _jwt({"sub": "u"}), "user": {}},
    )
    exchange = ChatGPTWebAuth()
    summary = exchange.install(
        _ctx(tmp_path), {"api_key": "__Secure-next-auth.session-token=abc"}
    )
    assert summary["connected"] is True


def test_install_refuses_an_empty_record(tmp_path):
    exchange = ChatGPTWebAuth()
    with pytest.raises(AuthExchangeError):
        exchange.install(_ctx(tmp_path), {})


def test_revoke_removes_the_record(tmp_path, monkeypatch):
    monkeypatch.setattr(
        auth_module,
        "_fetch_session",
        lambda cookie: {"accessToken": _jwt({"sub": "u"}), "user": {}},
    )
    exchange = ChatGPTWebAuth()
    ctx = _ctx(tmp_path, key="__Secure-next-auth.session-token=abc")
    asyncio.run(exchange.credential(ctx))
    assert (tmp_path / "credential.json").exists()
    assert exchange.revoke(ctx) is False
    assert not (tmp_path / "credential.json").exists()
    assert exchange.revoke(ctx) is False


def test_record_from_token_reads_account_and_email():
    token = _jwt(
        {
            "sub": "user-1",
            "email": "a@example.com",
            "https://api.openai.com/auth": {"chatgpt_account_id": "acct-9"},
        }
    )
    record = _record_from_token(token, token)
    assert record["account_id"] == "acct-9"
    assert record["user"]["email"] == "a@example.com"


def test_record_template_is_a_json_skeleton_the_panel_can_prefill():
    # The panel pre-fills the install box with this text so the operator
    # edits the record's own keys instead of guessing them.
    exchange = ChatGPTWebAuth()
    template = exchange.record_template()
    record = json.loads(template)
    assert list(record) == ["session_cookie"]
    assert "__Secure-next-auth.session-token" in record["session_cookie"]
    assert "..." in record["session_cookie"]


def test_record_help_explains_copying_the_cookie_in_both_languages():
    help_text = ChatGPTWebAuth().record_help()
    assert "F12" in help_text["en"]
    assert "Cookie" in help_text["en"]
    assert "F12" in help_text["zh"]
    assert "Cookie" in help_text["zh"]


def test_install_refuses_the_unedited_template_placeholder(tmp_path):
    exchange = ChatGPTWebAuth()
    with pytest.raises(AuthExchangeError, match="placeholder"):
        exchange.install(
            _ctx(tmp_path),
            {
                "session_cookie": json.loads(exchange.record_template())[
                    "session_cookie"
                ]
            },
        )
