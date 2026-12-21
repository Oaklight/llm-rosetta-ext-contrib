"""GitHub Copilot device sign-in, token exchange/refresh and key handling.

The exchange is loaded flat by path, the way the shim loader executes
``auth.py``.  Every HTTP answer is faked: nothing here reaches the network.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
from pathlib import Path
from typing import Any

import pytest
from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    InteractiveSetupRequired,
)

_AUTH_PATH = Path(__file__).resolve().parents[1] / "auth.py"
_spec = importlib.util.spec_from_file_location(
    "github_copilot_auth_under_test", _AUTH_PATH
)
assert _spec is not None and _spec.loader is not None
auth = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(auth)

_GH = "gho_testgithubtoken000000000000000000000000"
_COPILOT = "tid=copilottoken000000000000000000000000000"
_DEVICE = "device-secret-code-that-must-not-escape"


class Clock:
    """Fake wall clock and sleep so polling runs without waiting."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.moment = start

    def __call__(self) -> float:
        return self.moment

    def sleep(self, seconds: float) -> None:
        self.moment += seconds


class Transport:
    """Stand-in for ``auth._request``: records calls, replays answers."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url, *, data=None, headers=None, method=None, secrets=()):
        self.calls.append(
            {"url": url, "data": data, "headers": headers, "secrets": secrets}
        )
        if not self.answers:
            raise AssertionError(f"unexpected request to {url}")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture(name="auth")
def auth_fixture():
    return auth


@pytest.fixture()
def ctx(tmp_path):
    return AuthContext(provider="copilot", state_dir=str(tmp_path / "state"))


def _record_path(ctx: AuthContext) -> Path:
    return Path(ctx.state_dir) / "credential.json"


def _pending_path(ctx: AuthContext) -> Path:
    return Path(ctx.state_dir) / "pending-login.json"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _device_start(expires_in: float = 900.0, interval: float = 5.0) -> dict[str, Any]:
    return {
        "device_code": _DEVICE,
        "user_code": "ABCD-1234",
        "verification_uri": "https://github.com/login/device",
        "expires_in": expires_in,
        "interval": interval,
    }


def _access_token() -> dict[str, Any]:
    return {
        "access_token": _GH,
        "token_type": "bearer",
        "scope": "read:user",
    }


def _copilot_token(
    now: float = 1_700_000_000.0, refresh_in: float = 1500.0
) -> dict[str, Any]:
    return {
        "token": _COPILOT,
        "expires_at": int(now + 1800),
        "refresh_in": int(refresh_in),
        "token_type": "bearer",
    }


def _user() -> dict[str, Any]:
    return {"login": "octocat", "id": 583231, "name": "The Octocat"}


@pytest.fixture()
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(auth, "_now", clock)
    monkeypatch.setattr(auth, "_sleep", clock.sleep)
    return clock


# ---------------------------------------------------------------------------
# Module shape / endpoints
# ---------------------------------------------------------------------------


def test_the_exchange_declares_the_device_flow_and_key_input(auth):
    exchange = auth.EXCHANGE
    assert exchange.kind == "device"
    assert exchange.consumes_key is True
    for capability in (
        "can_install",
        "can_login",
        "can_begin_login",
        "can_complete_login",
        "can_revoke",
    ):
        assert getattr(exchange, capability)() is True, capability


def test_wire_endpoints_match_the_referenced_clients(auth):
    assert auth.GITHUB_CLIENT_ID == "Iv1.b507a08c87ecfe98"
    assert auth.GITHUB_SCOPE == "read:user"
    assert auth.DEVICE_CODE_URL == "https://github.com/login/device/code"
    assert auth.ACCESS_TOKEN_URL == "https://github.com/login/oauth/access_token"
    assert auth.COPILOT_TOKEN_URL == "https://api.github.com/copilot_internal/v2/token"
    assert auth.GITHUB_ROLE == "github"
    assert auth.DEVICE_GRANT_TYPE == "urn:ietf:params:oauth:grant-type:device_code"


# ---------------------------------------------------------------------------
# begin_login / complete_login
# ---------------------------------------------------------------------------


def test_begin_login_persists_the_device_code_privately(auth, ctx, clock, monkeypatch):
    transport = Transport(_device_start())
    monkeypatch.setattr(auth, "_request", transport)

    result = auth.begin_login(ctx)

    assert result["authorization_url"] == "https://github.com/login/device"
    assert result["display_code"] == "ABCD-1234"
    assert result["expires_at"] == 1_700_000_900.0
    assert result["interval"] == 5.0
    assert "ABCD-1234" in result["paste_label"]
    assert result["paste_placeholder"] == "ABCD-1234"
    assert _DEVICE not in json.dumps(result)
    pending = json.loads(_pending_path(ctx).read_text(encoding="utf-8"))
    assert pending["device_code"] == _DEVICE
    assert _mode(_pending_path(ctx)) == 0o600

    call = transport.calls[0]
    assert call["url"] == "https://github.com/login/device/code"
    assert call["data"] == {"client_id": auth.GITHUB_CLIENT_ID, "scope": "read:user"}


def test_begin_login_prefers_verification_uri_complete_when_present(
    auth, ctx, monkeypatch
):
    start = _device_start()
    start["verification_uri_complete"] = (
        "https://github.com/login/device?user_code=ABCD-1234"
    )
    monkeypatch.setattr(auth, "_request", Transport(start))

    result = auth.begin_login(ctx)

    assert result["authorization_url"].endswith("?user_code=ABCD-1234")


def test_begin_login_refuses_an_answer_without_a_device(auth, ctx, monkeypatch):
    monkeypatch.setattr(auth, "_request", Transport({"user_code": "ABCD-1234"}))
    with pytest.raises(AuthExchangeError, match="did not return a device code"):
        auth.begin_login(ctx)


def test_begin_login_reports_a_refused_start(auth, ctx, monkeypatch):
    monkeypatch.setattr(
        auth,
        "_request",
        Transport(auth._Refused(500, '{"message":"boom"}', {"message": "boom"})),
    )
    with pytest.raises(AuthExchangeError, match="could not start.*boom"):
        auth.begin_login(ctx)


def test_complete_login_says_so_while_pending(auth, ctx, monkeypatch):
    monkeypatch.setattr(
        auth, "_request", Transport(_device_start(), {"error": "authorization_pending"})
    )
    auth.begin_login(ctx)
    with pytest.raises(AuthExchangeError, match="not approved yet"):
        auth.complete_login(ctx, "")
    assert _pending_path(ctx).exists()
    assert not _record_path(ctx).exists()


def test_slow_down_increases_the_poll_interval(auth, ctx, monkeypatch):
    monkeypatch.setattr(
        auth, "_request", Transport(_device_start(interval=5), {"error": "slow_down"})
    )
    auth.begin_login(ctx)

    with pytest.raises(AuthExchangeError, match="not approved yet"):
        auth.complete_login(ctx, "")

    pending = json.loads(_pending_path(ctx).read_text(encoding="utf-8"))
    assert pending["interval"] == 10.0


def test_complete_login_stores_the_record_when_approved(auth, ctx, clock, monkeypatch):
    transport = Transport(_device_start(), _access_token(), _copilot_token(), _user())
    monkeypatch.setattr(auth, "_request", transport)
    auth.begin_login(ctx)

    summary = auth.complete_login(ctx, "ABCD-1234")

    assert summary["connected"] is True
    assert summary["login"] == "octocat"
    assert summary["id"] == 583231
    assert summary["expires_at"] == 1_700_001_800.0
    assert _GH not in json.dumps(summary)
    assert _COPILOT not in json.dumps(summary)

    record = json.loads(_record_path(ctx).read_text(encoding="utf-8"))
    assert record["github_token"] == _GH
    assert record["copilot_token"] == _COPILOT
    assert record["expires_at"] == 1_700_001_800.0
    assert record["refresh_at"] == 1_700_001_440.0  # now + 1500 - 60
    assert record["user"] == {"login": "octocat", "id": 583231, "name": "The Octocat"}
    assert _mode(_record_path(ctx)) == 0o600
    assert not _pending_path(ctx).exists()

    # Device poll payload is exactly the device grant flow.
    poll = transport.calls[1]
    assert poll["url"] == "https://github.com/login/oauth/access_token"
    assert poll["data"] == {
        "client_id": auth.GITHUB_CLIENT_ID,
        "device_code": _DEVICE,
        "grant_type": auth.DEVICE_GRANT_TYPE,
    }
    # Copilot exchange is a GET with the GitHub token as a token-scheme header.
    exchange = transport.calls[2]
    assert exchange["url"] == "https://api.github.com/copilot_internal/v2/token"
    assert exchange["data"] is None
    assert exchange["headers"]["authorization"] == f"token {_GH}"
    assert exchange["headers"]["editor-version"].startswith("vscode/")


def test_a_failure_after_token_mint_still_clears_pending(auth, ctx, clock, monkeypatch):
    transport = Transport(
        _device_start(),
        _access_token(),
        auth._Refused(403, '{"message":"no copilot"}', {"message": "no copilot"}),
    )
    monkeypatch.setattr(auth, "_request", transport)
    auth.begin_login(ctx)

    with pytest.raises(AuthExchangeError, match="no copilot"):
        auth.complete_login(ctx, "")

    assert not _pending_path(ctx).exists()
    assert not _record_path(ctx).exists()


@pytest.mark.parametrize(
    "error", ["access_denied", "expired_token", "device_flow_disabled"]
)
def test_terminal_device_errors_clear_pending(auth, ctx, monkeypatch, error):
    monkeypatch.setattr(
        auth,
        "_request",
        Transport(_device_start(), {"error": error, "error_description": "stopped"}),
    )
    auth.begin_login(ctx)
    with pytest.raises(AuthExchangeError, match=error):
        auth.complete_login(ctx, "")
    assert not _pending_path(ctx).exists()


def test_an_expired_pending_record_is_refused_and_removed(
    auth, ctx, clock, monkeypatch
):
    monkeypatch.setattr(auth, "_request", Transport(_device_start(expires_in=5)))
    auth.begin_login(ctx)
    clock.moment += 5
    with pytest.raises(AuthExchangeError, match="expired"):
        auth.complete_login(ctx, "")
    assert not _pending_path(ctx).exists()


def test_secrets_are_scrubbed_from_vendor_error_text(auth, ctx, monkeypatch):
    refusal = auth._Refused(
        400,
        json.dumps({"error": "invalid_grant", "error_description": f"bad {_DEVICE}"}),
        {"error": "invalid_grant", "error_description": f"bad {_DEVICE}"},
    )
    monkeypatch.setattr(auth, "_request", Transport(_device_start(), refusal))
    auth.begin_login(ctx)
    with pytest.raises(AuthExchangeError) as caught:
        auth.complete_login(ctx, "")
    assert _DEVICE not in str(caught.value)
    assert "bad ***" in str(caught.value)


# ---------------------------------------------------------------------------
# login loop
# ---------------------------------------------------------------------------


def test_login_polls_until_approved(auth, ctx, clock, monkeypatch, capsys):
    transport = Transport(
        _device_start(interval=2),
        {"error": "authorization_pending"},
        _access_token(),
        _copilot_token(),
        _user(),
    )
    monkeypatch.setattr(auth, "_request", transport)

    record = auth.login(ctx)

    assert record["github_token"] == _GH
    assert len(transport.calls) == 5
    assert clock.moment == 1_700_000_002.0
    out = capsys.readouterr().out
    assert "ABCD-1234" in out
    assert _DEVICE not in out
    assert _GH not in out


def test_login_stops_at_the_device_expiry(auth, ctx, clock, monkeypatch):
    pending = [{"error": "authorization_pending"}] * 10
    monkeypatch.setattr(
        auth, "_request", Transport(_device_start(expires_in=5, interval=2), *pending)
    )
    with pytest.raises(AuthExchangeError, match="expired"):
        auth.login(ctx)
    assert clock.moment >= 1_700_000_005.0
    assert not _pending_path(ctx).exists()


# ---------------------------------------------------------------------------
# credential / refresh / input-key paths
# ---------------------------------------------------------------------------


def test_credential_requires_a_sign_in_without_input_key(auth, ctx):
    assert auth.EXCHANGE.needs_interactive_setup(ctx) is True
    with pytest.raises(InteractiveSetupRequired):
        asyncio.run(auth.EXCHANGE.credential(ctx))


def test_install_and_fresh_credential_do_not_touch_the_network(
    auth, ctx, clock, monkeypatch
):
    transport = Transport()  # any call fails the test
    monkeypatch.setattr(auth, "_request", transport)

    # A record produced by login includes a fresh Copilot token.
    summary = auth.EXCHANGE.install(
        ctx,
        {
            "github_token": _GH,
            "copilot_token": _COPILOT,
            "expires_at": clock.moment + 1800,
            "refresh_at": clock.moment + 1440,
            "user": {"login": "octocat", "id": 583231},
        },
    )

    assert summary["connected"] is True
    assert summary["login"] == "octocat"
    assert _GH not in json.dumps(summary)
    assert _COPILOT not in json.dumps(summary)
    assert auth.EXCHANGE.needs_interactive_setup(ctx) is False
    assert asyncio.run(auth.EXCHANGE.credential(ctx)) == _COPILOT
    assert transport.calls == []
    assert auth.EXCHANGE.next_refresh_at(ctx) == clock.moment + 1440
    assert auth.EXCHANGE.account_id(ctx) == "octocat"


def test_expired_copilot_token_is_re_exchanged_with_the_stored_github_token(
    auth, ctx, clock, monkeypatch
):
    auth.EXCHANGE.install(
        ctx,
        {
            "github_token": _GH,
            "copilot_token": _COPILOT,
            "expires_at": clock.moment + 10,
            "refresh_at": clock.moment,
            "user": {"login": "octocat"},
        },
    )
    new_copilot = "tid=newcopilottoken000000000000000000000"
    transport = Transport(
        {"token": new_copilot, "expires_at": clock.moment + 1800, "refresh_in": 900}
    )
    monkeypatch.setattr(auth, "_request", transport)

    token = asyncio.run(auth.EXCHANGE.credential(ctx))

    assert token == new_copilot
    call = transport.calls[0]
    assert call["url"] == "https://api.github.com/copilot_internal/v2/token"
    assert call["data"] is None
    assert call["headers"]["authorization"] == f"token {_GH}"
    record = json.loads(_record_path(ctx).read_text(encoding="utf-8"))
    assert record["github_token"] == _GH
    assert record["copilot_token"] == new_copilot
    assert record["refresh_at"] == clock.moment + 840  # 900 - 60
    assert record["user"]["login"] == "octocat"


def test_401_on_the_copilot_exchange_asks_for_interactive_setup(
    auth, ctx, clock, monkeypatch
):
    auth.EXCHANGE.install(ctx, {"github_token": _GH})
    refusal = auth._Refused(401, json.dumps({"message": "Bad credentials"}))
    monkeypatch.setattr(auth, "_request", Transport(refusal))

    with pytest.raises(InteractiveSetupRequired) as caught:
        asyncio.run(auth.EXCHANGE.credential(ctx))

    assert _GH not in str(caught.value)


def test_403_on_the_copilot_exchange_is_an_exchange_error(
    auth, ctx, clock, monkeypatch
):
    auth.EXCHANGE.install(ctx, {"github_token": _GH})
    refusal = auth._Refused(403, json.dumps({"message": f"no copilot for {_GH}"}))
    monkeypatch.setattr(auth, "_request", Transport(refusal))

    with pytest.raises(AuthExchangeError) as caught:
        asyncio.run(auth.EXCHANGE.credential(ctx))

    message = str(caught.value)
    assert "403" in message
    assert "no copilot" in message
    assert _GH not in message


def test_an_existing_github_token_is_used_as_input_and_never_persisted(
    auth, clock, monkeypatch, tmp_path
):
    ctx = AuthContext(
        provider="copilot", state_dir=str(tmp_path / "state"), input_key=_GH
    )
    transport = Transport(_copilot_token(), _copilot_token())
    monkeypatch.setattr(auth, "_request", transport)

    assert auth.EXCHANGE.needs_interactive_setup(ctx) is False
    assert auth.EXCHANGE.account_id(ctx) is None
    assert auth.EXCHANGE.next_refresh_at(ctx) is None
    assert asyncio.run(auth.EXCHANGE.credential(ctx)) == _COPILOT
    assert asyncio.run(auth.EXCHANGE.credential_for(ctx, "github")) == _GH
    assert asyncio.run(auth.EXCHANGE.credential_for(ctx, "api_key")) == _COPILOT
    assert not _record_path(ctx).exists()
    summary = auth.EXCHANGE.describe(ctx)
    assert summary == {"connected": True, "source": "configured GitHub token"}
    assert _GH not in json.dumps(summary)
    assert _COPILOT not in json.dumps(summary)
    assert transport.calls[0]["headers"]["authorization"] == f"token {_GH}"
    assert _GH in transport.calls[0]["secrets"]


def test_credential_for_serves_the_github_role_and_refuses_unknown_roles(auth, ctx):
    auth.EXCHANGE.install(ctx, {"github_token": _GH, "user": {"login": "octocat"}})
    assert asyncio.run(auth.EXCHANGE.credential_for(ctx, "github")) == _GH
    with pytest.raises(AuthExchangeError, match="serves no 'other'"):
        asyncio.run(auth.EXCHANGE.credential_for(ctx, "other"))


def test_next_refresh_at_is_none_without_a_record_or_valid_deadline(auth, ctx):
    assert auth.EXCHANGE.next_refresh_at(ctx) is None
    auth.EXCHANGE.install(ctx, {"github_token": _GH})
    assert auth.EXCHANGE.next_refresh_at(ctx) is None


def test_describe_returns_none_without_a_record(auth, ctx):
    assert auth.EXCHANGE.describe(ctx) is None


# ---------------------------------------------------------------------------
# install validation / revoke / profile isolation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record, message",
    [
        ("not-an-object", "not an object"),
        ({}, "no GitHub token"),
        ({"github_token": ""}, "no GitHub token"),
        ({"github_token": "has space"}, "no GitHub token"),
        ({"access_token": _GH}, "no GitHub token"),
    ],
)
def test_install_refuses_malformed_records(auth, ctx, record, message):
    with pytest.raises(AuthExchangeError, match=message):
        auth.EXCHANGE.install(ctx, record)
    assert not _record_path(ctx).exists()


def test_install_of_a_partial_record_mints_on_first_use(auth, ctx, clock, monkeypatch):
    summary = auth.EXCHANGE.install(ctx, {"github_token": _GH})
    assert summary == {"connected": True}
    transport = Transport(_copilot_token())
    monkeypatch.setattr(auth, "_request", transport)

    assert asyncio.run(auth.EXCHANGE.credential(ctx)) == _COPILOT
    assert transport.calls


def test_revoke_forgets_record_and_pending_and_claims_no_upstream_revocation(auth, ctx):
    auth.EXCHANGE.install(ctx, {"github_token": _GH})
    _pending_path(ctx).parent.mkdir(parents=True, exist_ok=True)
    _pending_path(ctx).write_text("{}", encoding="utf-8")
    assert auth.EXCHANGE.revoke(ctx) is False
    assert not _record_path(ctx).exists()
    assert not _pending_path(ctx).exists()
    assert auth.EXCHANGE.needs_interactive_setup(ctx) is True
    assert auth.EXCHANGE.revoke(ctx) is False


def test_two_providers_do_not_share_a_record_directory(auth, tmp_path):
    one = AuthContext(provider="copilot-a", state_dir=str(tmp_path / "a"))
    two = AuthContext(provider="copilot-b", state_dir=str(tmp_path / "b"))
    auth.EXCHANGE.install(one, {"github_token": _GH, "user": {"login": "a"}})
    assert auth.EXCHANGE.needs_interactive_setup(one) is False
    assert auth.EXCHANGE.needs_interactive_setup(two) is True


def test_the_exchange_does_not_log_tokens(auth, ctx, clock, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    transport = Transport(_device_start(), _access_token(), _copilot_token(), _user())
    monkeypatch.setattr(auth, "_request", transport)
    auth.begin_login(ctx)
    auth.complete_login(ctx, "")
    assert _GH not in caplog.text
    assert _COPILOT not in caplog.text
    assert _DEVICE not in caplog.text


def test_token_times_apply_margin_and_fallbacks(auth):
    now = 1_000.0
    expires_at, refresh_at = auth._token_times(
        {"expires_at": 1_800, "refresh_in": 900}, now
    )
    assert expires_at == 1_800.0
    assert refresh_at == 1_740.0  # min(1000+900-60, 1800-60)
    expires_at, refresh_at = auth._token_times({"expires_at": 1_800}, now)
    assert refresh_at == 1_740.0
    expires_at, refresh_at = auth._token_times({"refresh_in": 900}, now)
    assert expires_at == 1_900.0
    assert refresh_at == 1_840.0
    expires_at, refresh_at = auth._token_times({}, now)
    assert refresh_at == now + auth.DEFAULT_REFRESH_SECONDS
