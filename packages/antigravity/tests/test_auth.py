"""The Antigravity lane's vendor-managed sign-in exchange.

``agy`` owns the Google account; the exchange only drives ``agy acp --login``
and reads the account summary from the keyring entry.  The keyring is faked,
and the CLI is a small script that prints a URL and waits for a code.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from llm_rosetta.contracts.auth import AuthContext, AuthExchangeError

MODULE_PATH = Path(__file__).resolve().parents[2] / "antigravity" / "auth.py"

FAKE_CLI = """#!/usr/bin/env python3
import sys

args = sys.argv[1:]
if "--login" in args:
    print("Open this link in a browser to log in with Google:")
    print()
    print("  https://accounts.google.com/o/oauth2/auth?state=abc")
    print()
    print("Then paste the authorization code, or the full URL of the page "
          "you land on, and press Enter:")
    sys.stdout.flush()
    line = sys.stdin.readline().strip()
    if line != "good-code":
        print("the code was refused: " + line)
        sys.exit(1)
    sys.exit(0)
sys.exit(2)
"""

RECORD = {
    "auth_method": "consumer",
    "id_token_email": "person@example.com",
    "token": {
        "access_token": "must-not-escape",
        "refresh_token": "must-not-escape",
        "expiry": "2026-11-22T22:54:34.220251492-06:00",
    },
}


@pytest.fixture(scope="module")
def exchange_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "antigravity_auth_under_test", MODULE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def cli(tmp_path: Path) -> Path:
    script = tmp_path / "agy"
    script.write_text(FAKE_CLI, encoding="utf-8")
    script.chmod(0o755)
    return script


def _ctx(
    script: Path,
    home: str | None = None,
    argv: list[str] | None = None,
) -> AuthContext:
    config: dict[str, Any] = {"acp_argv": argv or [str(script)]}
    if home is not None:
        config["acp_env"] = {"LLM_ROSETTA_ACP_HOME": home}
    return AuthContext(provider="antigravity", config=config)


def _record(module: ModuleType, monkeypatch: pytest.MonkeyPatch, record) -> None:
    """Fake a readable keyring whose only entry is *record* (or nothing)."""
    monkeypatch.setattr(module, "_keyring_available", lambda: True)
    monkeypatch.setattr(module, "_read_account", lambda *_args, **_kwargs: record)


def _no_keyring(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake a host with no libsecret, where the CLI is the only authority."""
    monkeypatch.setattr(module, "_keyring_available", lambda: False)
    monkeypatch.setattr(module, "_read_account", lambda *_args, **_kwargs: None)


def test_the_exchange_is_vendor_mediated_and_revocable(exchange_module):
    exchange = exchange_module.EXCHANGE

    assert exchange.vendor_managed is True
    assert exchange.kind == "vendor-cli"
    assert exchange.can_revoke() is True


def test_the_status_record_drives_the_summary(exchange_module, monkeypatch):
    _record(exchange_module, monkeypatch, None)
    exchange = exchange_module.EXCHANGE
    ctx = AuthContext(provider="antigravity", config={})

    assert exchange.needs_interactive_setup(ctx) is True
    # Even a keyring lookup failure cannot prove the CLI signed nobody in.
    assert exchange.setup_state_is_authoritative(ctx) is False
    assert exchange.describe(ctx) is None
    assert exchange.account_id(ctx) is None

    _record(exchange_module, monkeypatch, RECORD)

    assert exchange.needs_interactive_setup(ctx) is False
    assert exchange.account_id(ctx) == "person@example.com"
    summary = exchange.describe(ctx)
    assert summary is not None
    assert summary["subject"] == "person@example.com (Google account)"
    assert "access_token" not in summary
    assert "must-not-escape" not in repr(summary)
    expected = datetime(
        2026, 11, 22, 22, 54, 34, 220251, tzinfo=timezone(timedelta(hours=-6))
    ).timestamp()
    assert abs(summary["expires_at"] - expected) < 0.001


def test_a_keyring_lookup_fills_in_the_session_bus(
    exchange_module, monkeypatch, tmp_path
):
    """``agy`` finds its keyring without a login session; ``secret-tool`` does not.

    A gateway started by a bare shell or a service manager may have neither
    variable a login session sets.  The lookup must point libsecret at the bus
    that is still there instead of reporting the account as unreadable.
    """
    bus = tmp_path / "bus"
    bus.write_text("", encoding="utf-8")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setattr(exchange_module, "_keyring_available", lambda: True)
    seen: dict[str, str] = {}

    def fake_run_capture(argv, *, env=None, timeout=15.0):
        seen.update(env or {})
        return 0, json.dumps(RECORD), ""

    monkeypatch.setattr(exchange_module, "run_capture", fake_run_capture)

    assert exchange_module._read_account()["id_token_email"] == "person@example.com"
    assert seen["XDG_RUNTIME_DIR"] == str(tmp_path)
    assert seen["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={bus}"


def test_a_keyring_lookup_derives_the_per_user_bus(exchange_module, monkeypatch):
    """Without ``XDG_RUNTIME_DIR`` the standard per-user socket is the fallback."""
    bus = Path(f"/run/user/{os.getuid()}/bus")
    if not bus.exists():
        pytest.skip("no per-user session bus on this host")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)

    env = exchange_module._session_env()

    assert env["XDG_RUNTIME_DIR"] == str(bus.parent)
    assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={bus}"


def test_begin_returns_the_google_url(exchange_module, cli: Path):
    started = exchange_module.EXCHANGE.begin_login(_ctx(cli))

    assert started["authorization_url"].startswith(
        "https://accounts.google.com/o/oauth2/auth"
    )
    assert started["paste_label"]


def test_login_runs_in_the_lanes_persistent_profile(exchange_module, cli: Path):
    """The login must write the store the ACP agent will later read."""
    ctx = _ctx(cli, home="/data/acp/antigravity")

    assert exchange_module._login_argv(ctx) == [
        str(cli),
        "acp",
        "--login",
        "--gemini-dir",
        "/data/acp/antigravity",
    ]


def test_login_without_a_home_leaves_the_flag_out(exchange_module, cli: Path):
    """A host that names no home keeps the CLI's own default."""
    assert exchange_module._login_argv(_ctx(cli)) == [str(cli), "acp", "--login"]


def test_the_sign_in_drives_the_configured_install(exchange_module, cli: Path):
    """``acp.argv`` names the version; the sign-in must run that one."""
    ctx = _ctx(cli)
    ctx.config["acp"] = {"argv": [str(cli), "acp"]}
    ctx.config["acp_argv"] = ["/wrong/agy"]

    assert exchange_module._login_argv(ctx) == [str(cli), "acp", "--login"]


def test_a_gemini_dir_in_the_command_is_the_sign_in_profile(
    exchange_module, cli: Path, tmp_path
):
    """Another install may keep the profile outside the gateway's default."""
    profile = str(tmp_path / "entry-profile")
    ctx = _ctx(
        cli,
        home="/data/acp/antigravity",
        argv=[str(cli), "acp", "--gemini-dir", profile],
    )

    assert exchange_module._login_argv(ctx) == [
        str(cli),
        "acp",
        "--login",
        "--gemini-dir",
        profile,
    ]


def test_a_wrapped_install_keeps_its_prefix(exchange_module):
    """A wrapper (``npx``, a version shim) signs in through the same wrapper."""
    ctx = AuthContext(
        provider="antigravity",
        config={"acp": {"argv": ["npx", "-y", "antigravity@1.7.0", "acp"]}},
    )

    assert exchange_module._login_argv(ctx) == [
        "npx",
        "-y",
        "antigravity@1.7.0",
        "acp",
        "--login",
    ]


def test_a_wrapper_is_not_owned_until_hardening_is_forced(exchange_module, tmp_path):
    """Core hardens by executable name; a wrapper must opt in explicitly."""
    ctx = _ctx(
        tmp_path / "agy",
        home=str(tmp_path / "gateway-home"),
        argv=["npx", "-y", "antigravity@1.7.0", "acp"],
    )
    ctx.config["acp"] = {"argv": ["npx", "-y", "antigravity@1.7.0", "acp"]}

    assert exchange_module._login_argv(ctx) == [
        "npx",
        "-y",
        "antigravity@1.7.0",
        "acp",
        "--login",
    ]

    ctx.config["acp"]["harden"] = True
    assert exchange_module._login_argv(ctx)[-2:] == [
        "--gemini-dir",
        str(tmp_path / "gateway-home"),
    ]


def test_a_command_with_no_acp_token_and_no_agy_name_is_refused(
    exchange_module, tmp_path
):
    ctx = _ctx(
        tmp_path / "agy",
        argv=["bash", "-lc", "exec /opt/agy acp"],
    )

    with pytest.raises(AuthExchangeError, match="cannot derive a sign-in"):
        exchange_module._login_argv(ctx)


def test_a_flag_value_named_acp_does_not_split_the_command(exchange_module):
    ctx = AuthContext(
        provider="antigravity",
        config={"acp": {"argv": ["agy2", "--label", "acp", "acp"]}},
    )

    assert exchange_module._login_argv(ctx) == [
        "agy2",
        "--label",
        "acp",
        "acp",
        "--login",
    ]


def test_the_underscore_alias_names_the_profile(exchange_module, cli: Path):
    ctx = _ctx(cli, argv=[str(cli), "acp", "--gemini_dir", "/opt/agy-profile"])

    assert exchange_module._login_argv(ctx)[-2:] == [
        "--gemini-dir",
        "/opt/agy-profile",
    ]


def test_the_last_gemini_dir_is_the_one_that_runs(exchange_module, cli: Path):
    """Core's parser takes the last; a valid config has only one anyway."""
    ctx = _ctx(
        cli,
        argv=[
            str(cli),
            "acp",
            "--gemini-dir",
            "/a",
            "--gemini-dir=/b",
        ],
    )

    assert exchange_module._login_argv(ctx)[-2:] == ["--gemini-dir", "/b"]


def test_hardening_off_leaves_the_command_own_store(
    exchange_module, cli: Path, tmp_path
):
    """``acp.harden: false`` starts the agent as written, so sign in there too."""
    ctx = _ctx(cli, home=str(tmp_path / "gateway-home"))
    ctx.config["acp"] = {"harden": False}

    assert exchange_module._login_argv(ctx) == [str(cli), "acp", "--login"]


def test_the_equals_form_of_gemini_dir_is_read_too(exchange_module, cli: Path):
    ctx = _ctx(cli, argv=[str(cli), "acp", "--gemini-dir=/opt/agy-profile"])

    assert exchange_module._login_argv(ctx)[-2:] == [
        "--gemini-dir",
        "/opt/agy-profile",
    ]


def test_complete_waits_for_the_keyring_and_returns_the_account(
    exchange_module, cli: Path, monkeypatch
):
    exchange = exchange_module.EXCHANGE
    ctx = _ctx(cli)
    exchange.begin_login(ctx)
    _record(exchange_module, monkeypatch, RECORD)

    summary = exchange.complete_login(ctx, "good-code")

    assert summary["subject"] == "person@example.com (Google account)"


def test_complete_succeeds_without_a_readable_keyring(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    exchange = exchange_module.EXCHANGE
    ctx = _ctx(cli, home=str(tmp_path / "home"))
    exchange.begin_login(ctx)
    _no_keyring(exchange_module, monkeypatch)

    summary = exchange.complete_login(ctx, "good-code")

    assert summary["connected"] is True
    assert "Google account" in summary["subject"]
    marker = tmp_path / "home" / exchange_module.LOGIN_MARKER
    assert marker.is_file()
    assert "must-not-escape" not in marker.read_text(encoding="utf-8")
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    # A later render must not send the operator through setup again.
    assert exchange.describe(ctx) is not None
    assert exchange.needs_interactive_setup(ctx) is False


def test_a_finished_headless_login_is_scoped_to_its_home(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    exchange = exchange_module.EXCHANGE
    first = _ctx(cli, home=str(tmp_path / "one"))
    exchange.begin_login(first)
    _no_keyring(exchange_module, monkeypatch)
    exchange.complete_login(first, "good-code")

    other = _ctx(cli, home=str(tmp_path / "two"))

    assert exchange.describe(other) is None
    assert exchange.needs_interactive_setup(other) is True
    # No marker is not proof of a sign-out: a terminal sign-in leaves none.
    assert exchange.setup_state_is_authoritative(other) is False


def test_revoke_clears_the_headless_marker(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    exchange = exchange_module.EXCHANGE
    home = tmp_path / "home"
    home.mkdir()
    marker = home / exchange_module.LOGIN_MARKER
    marker.write_text('{"connected": true, "at": 1}\n', encoding="utf-8")
    ctx = _ctx(cli, home=str(home))
    _no_keyring(exchange_module, monkeypatch)
    assert exchange.needs_interactive_setup(ctx) is False

    assert exchange.revoke(ctx) is False

    assert not marker.exists()
    assert exchange.needs_interactive_setup(ctx) is True


def test_revoke_clears_the_keyring_entry(exchange_module, cli: Path, monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(exchange_module, "_keyring_available", lambda: True)
    monkeypatch.setattr(
        exchange_module,
        "run_capture",
        lambda argv, **kwargs: calls.append(argv) or (0, "", ""),
    )

    ctx = _ctx(cli)
    ctx.config["acp"] = {"harden": False}

    assert exchange_module.EXCHANGE.revoke(ctx) is False

    assert calls == [
        [
            "secret-tool",
            "clear",
            "service",
            exchange_module.KEYRING_SERVICE,
            "username",
            exchange_module.KEYRING_USER_UNIFIED,
        ],
        [
            "secret-tool",
            "clear",
            "service",
            exchange_module.KEYRING_SERVICE,
            "username",
            exchange_module.KEYRING_USER,
        ],
    ]


def test_a_refused_code_is_reported_without_echoing_it(
    exchange_module, cli: Path, monkeypatch
):
    exchange = exchange_module.EXCHANGE
    ctx = _ctx(cli)
    exchange.begin_login(ctx)
    _record(exchange_module, monkeypatch, RECORD)

    with pytest.raises(AuthExchangeError) as raised:
        exchange.complete_login(ctx, "bad-code")

    assert "exited with 1" in str(raised.value)
    assert "bad-code" not in str(raised.value)
    assert "<redacted>" in str(raised.value)


def test_the_exchange_never_mints_a_credential(exchange_module, cli: Path):
    import asyncio

    with pytest.raises(AuthExchangeError, match="never mints"):
        asyncio.run(exchange_module.EXCHANGE.credential(_ctx(cli)))


def test_epoch_tolerates_nanoseconds(exchange_module):
    expected = datetime(
        2026, 11, 22, 22, 54, 34, 220251, tzinfo=timezone(timedelta(hours=-6))
    ).timestamp()

    assert abs(exchange_module._epoch(RECORD["token"]["expiry"]) - expected) < 0.001
    assert exchange_module._epoch("not a time") is None


def test_revoke_clears_the_lane_token_files_not_the_host_keyring(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    calls: list[list[str]] = []
    monkeypatch.setattr(exchange_module, "_keyring_available", lambda: True)
    monkeypatch.setattr(
        exchange_module,
        "run_capture",
        lambda argv, **kwargs: calls.append(argv) or (0, "", ""),
    )
    home = tmp_path / "home"
    base = home / "antigravity-cli"
    base.mkdir(parents=True)
    token = base / "antigravity-oauth-token"
    unified = base / "antigravity-oauth-token-unified"
    token.write_text("{}", encoding="utf-8")
    unified.write_text("{}", encoding="utf-8")

    assert exchange_module.EXCHANGE.revoke(_ctx(cli, home=str(home))) is False

    assert not token.exists()
    assert not unified.exists()
    assert calls == []


def test_the_lane_sign_in_environment_is_isolated(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    captured: dict[str, Any] = {}

    def fake_begin(provider, argv, *, env=None, **kwargs):
        captured.update(env or {})
        return {"authorization_url": "https://accounts.google.com/x"}

    monkeypatch.setattr(exchange_module, "begin_cli_login", fake_begin)
    home = tmp_path / "lane"
    exchange_module.EXCHANGE.begin_login(_ctx(cli, home=str(home)))

    assert captured["HOME"] == str(home)
    assert captured["XDG_CONFIG_HOME"] == str(home / ".config")
    assert captured["SSH_CONNECTION"]
    assert captured["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"


def test_an_isolated_lane_reads_its_own_token_file_not_the_keyring(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    home = tmp_path / "lane"
    base = home / "antigravity-cli"
    base.mkdir(parents=True)
    (base / "antigravity-oauth-token").write_text(json.dumps(RECORD), encoding="utf-8")
    monkeypatch.setattr(exchange_module, "_keyring_available", lambda: True)
    monkeypatch.setattr(
        exchange_module,
        "_keyring_lookup",
        lambda user: {"id_token_email": "host@example.com"},
    )

    assert (
        exchange_module._read_account(_ctx(cli, home=str(home)))["id_token_email"]
        == "person@example.com"
    )


def test_begin_login_suppresses_the_cli_browser_opener(
    exchange_module, cli: Path, monkeypatch, tmp_path
):
    captured: dict[str, Any] = {}

    def fake_begin(provider, argv, *, env=None, **kwargs):
        captured.update(env or {})
        return {"authorization_url": "https://accounts.google.com/x"}

    monkeypatch.setattr(exchange_module, "begin_cli_login", fake_begin)
    exchange_module.EXCHANGE.begin_login(_ctx(cli))

    first = captured["PATH"].split(os.pathsep)[0]
    opener = Path(first) / "xdg-open"
    assert opener.is_file()
    assert os.access(opener, os.X_OK)
    assert captured["BROWSER"] == str(opener)
