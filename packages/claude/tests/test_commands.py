"""Tests for the ``llm-rosetta claude`` commands and gateway wrappers."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from llm_rosetta.contracts.extension import parse_extension_manifest
from llm_rosetta_ext.claude import commands, gateway

_FOLDER = Path(__file__).resolve().parents[1]

_FAKE_BODY = r"""
import json, os, sys

args = sys.argv[1:]
mode = os.environ.get("FAKE_MODE", "ok")
log = os.environ.get("FAKE_LOG")


def record(data):
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(data) + "\n")


if mode == "nonzero":
    print(
        json.dumps(
            {
                "ok": False,
                "path": "/tmp/cfg.json",
                "code": "unreadable",
                "errors": ["cannot read the config: nope"],
            }
        ),
        file=sys.stderr,
    )
    sys.exit(2)
if mode == "invalid_json":
    print("not json")
    sys.exit(0)
if mode == "unknown_provider":
    print(
        "Unknown provider 'claude'. Configured providers: (none)",
        file=sys.stderr,
    )
    sys.exit(1)

cmd = next((word for word in args if word in ("show", "apply", "credential")), "")
if cmd == "show":
    print(os.environ.get("FAKE_SHOW", "{}"))
    sys.exit(0)
if cmd == "apply":
    patch = sys.stdin.read()
    record({"cmd": "apply", "argv": args, "patch": patch})
    print(
        os.environ.get(
            "FAKE_APPLY",
            json.dumps({"ok": True, "changed": True, "path": "/tmp/cfg.json"}),
        )
    )
    sys.exit(0)
if cmd == "credential":
    record({"cmd": "credential", "argv": args})
    print(
        os.environ.get(
            "FAKE_CREDENTIAL",
            json.dumps(
                {
                    "ok": True,
                    "provider": "claude",
                    "record": {
                        "connected": True,
                        "subject": "me@example.com",
                    },
                    "auth_state_dir": "/tmp/unused",
                }
            ),
        )
    )
    sys.exit(0)
print("unexpected", file=sys.stderr)
sys.exit(99)
"""


def _fake_gateway(tmp_path: Path) -> Path:
    path = tmp_path / "fake-gateway"
    path.write_text(f"#!{sys.executable}\n{_FAKE_BODY}", encoding="utf-8")
    path.chmod(0o755)
    return path


def _setup_gateway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    show: dict | None = None,
) -> tuple[Path, Path]:
    fake = _fake_gateway(tmp_path)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("LLM_ROSETTA_BIN", str(fake))
    monkeypatch.setenv("LLM_ROSETTA_CONFIG", str(tmp_path / "cfg.json"))
    monkeypatch.setenv("FAKE_LOG", str(log))
    if show is not None:
        monkeypatch.setenv("FAKE_SHOW", json.dumps(show))
    return fake, log


def test_manifest_declares_the_commands_and_help_lists_them():
    document = yaml.safe_load((_FOLDER / "plugin.yaml").read_text(encoding="utf-8"))
    manifest = parse_extension_manifest(document)

    assert list(manifest.commands) == ["init", "config", "login"]
    assert all(item.get("en") for item in manifest.commands.values())
    assert set(commands.COMMANDS) == set(manifest.commands)

    readme = (_FOLDER / "README.md").read_text(encoding="utf-8")
    for verb in manifest.commands:
        assert f"llm-rosetta claude {verb}" in readme


def test_config_prints_only_the_claude_view_and_no_other_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    show = {
        "path": "/tmp/cfg.json",
        "migration_pending": False,
        "document": {
            "providers": {
                "claude": {"shim": "claude--messages"},
                "other": {
                    "shim": "openai--chat_completions",
                    "api_key": "sk-secret-OTHER",
                },
            },
            "models": {
                "claude-sonnet": {"provider": "claude"},
                "gpt-4o": {"provider": "other"},
            },
        },
        "providers": {"claude": {"shim": "claude--messages"}},
        "models": {"claude-sonnet": {"provider": "claude"}},
        "references": {
            "model_to_providers": {"claude-sonnet": ["claude"]},
            "provider_to_models": {"claude": ["claude-sonnet"]},
        },
    }
    _setup_gateway(tmp_path, monkeypatch, show=show)

    assert commands.config(["--json"]) == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["providers"] == {"claude": {"shim": "claude--messages"}}
    assert "document" not in payload
    assert "sk-secret-OTHER" not in out
    assert "other" not in payload["providers"]

    assert commands.config([]) == 0
    text = capsys.readouterr().out
    assert "sk-secret-OTHER" not in text
    assert "Providers: claude" in text
    assert text.lstrip().startswith("Config:")


def test_config_show_handles_gateway_failure_and_malformed_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_MODE", "nonzero")

    row = gateway.config_show("/tmp/cfg.json", filter_prefix="claude")
    assert row["ok"] is False
    assert row["code"] == "unreadable"

    assert commands.config([]) == 1
    err = capsys.readouterr().err
    assert "cannot read the config: nope" in err
    assert "Traceback" not in err

    monkeypatch.setenv("FAKE_MODE", "invalid_json")
    row = gateway.config_show("/tmp/cfg.json")
    assert row["ok"] is False
    assert "invalid JSON" in row["error"]
    assert commands.config([]) == 1
    assert "invalid JSON" in capsys.readouterr().err


def test_config_reports_a_missing_gateway_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.setenv("LLM_ROSETTA_BIN", str(tmp_path / "absent-gateway"))

    with pytest.raises(RuntimeError, match="could not run the gateway CLI"):
        gateway.config_show(None)

    assert commands.config([]) == 1
    err = capsys.readouterr().err
    assert "could not run the gateway CLI" in err
    assert "Traceback" not in err


def test_init_refuses_to_replace_an_existing_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    show = {
        "path": "/tmp/cfg.json",
        "providers": {
            "claude": {
                "shim": "claude--messages",
                "transport_options": {"args": ["--setting-sources", "user"]},
            }
        },
        "models": {},
    }
    _fake, log = _setup_gateway(tmp_path, monkeypatch, show=show)

    assert commands.init([]) == 0
    assert "left unchanged" in capsys.readouterr().out
    assert not log.exists()


def test_init_reports_a_conflicting_existing_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    show = {"providers": {"claude": {"shim": "other--messages"}}, "models": {}}
    _fake, log = _setup_gateway(tmp_path, monkeypatch, show=show)

    assert commands.init([]) == 1
    err = capsys.readouterr().err
    assert "already exists" in err
    assert not log.exists()


def test_init_applies_the_minimal_shim_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _fake, log = _setup_gateway(
        tmp_path, monkeypatch, show={"providers": {}, "models": {}}
    )

    assert commands.init([]) == 0
    assert "added" in capsys.readouterr().out
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 1
    assert calls[0]["cmd"] == "apply"
    assert json.loads(calls[0]["patch"]) == {
        "providers": {"claude": {"shim": "claude--messages"}}
    }


def test_init_reports_an_apply_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_gateway(tmp_path, monkeypatch, show={"providers": {}, "models": {}})
    monkeypatch.setenv(
        "FAKE_APPLY",
        json.dumps({"ok": False, "errors": ["unknown shim 'claude--messages'"]}),
    )

    assert commands.init([]) == 1
    err = capsys.readouterr().err
    assert "unknown shim" in err
    assert "Traceback" not in err


def test_login_reports_the_account_and_no_record_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_gateway(tmp_path, monkeypatch)

    assert commands.login([]) == 0
    captured = capsys.readouterr()
    assert "me@example.com" in captured.out
    assert "auth_state_dir" not in captured.out + captured.err
    assert "/tmp/unused" not in captured.out + captured.err


def test_login_reports_a_provider_failure_with_a_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_MODE", "unknown_provider")

    assert commands.login([]) == 1
    err = capsys.readouterr().err
    assert "Unknown provider" in err
    assert "claude init" in err
    assert "Traceback" not in err


def test_gateway_wrappers_parse_malformed_json_as_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _setup_gateway(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_MODE", "invalid_json")

    assert gateway.credential("claude")["ok"] is False
    assert gateway.config_apply({"providers": {}}, None)["ok"] is False
