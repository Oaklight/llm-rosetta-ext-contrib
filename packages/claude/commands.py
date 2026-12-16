"""The ``llm-rosetta claude`` commands."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from . import config as _config
from . import gateway as _gw


DEFAULT_PROVIDER = "claude"
SHIM_NAME = "claude--messages"


def _load_config(path: Any, prefix: str = DEFAULT_PROVIDER) -> dict[str, Any]:
    row = _gw.config_show(path, filter_prefix=prefix)
    if row.get("ok") is False:
        raise RuntimeError(
            _gw.error_detail(row) or "the gateway could not read its config"
        )
    return row


def _report_error(exc: BaseException) -> int:
    detail = str(exc) or exc.__class__.__name__
    print(f"Error: {detail}", file=sys.stderr)
    return 1


def init(argv: Sequence[str] | None = None) -> int:
    """Add the Claude provider to the gateway config."""
    try:
        return _cmd_init(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (RuntimeError, ValueError, OSError) as exc:
        return _report_error(exc)


def config(argv: Sequence[str] | None = None) -> int:
    try:
        return _cmd_config(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (RuntimeError, ValueError, OSError) as exc:
        return _report_error(exc)


def login(argv: Sequence[str] | None = None) -> int:
    try:
        return _cmd_login(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (RuntimeError, ValueError, OSError) as exc:
        return _report_error(exc)


def _cmd_init(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="llm-rosetta claude init",
        description="Add the Claude provider to the gateway config.",
    )
    parser.add_argument("--provider", default=DEFAULT_PROVIDER, help="provider name")
    args = parser.parse_args(argv)
    path = _config.default_config_path()
    row = _load_config(path, prefix=args.provider)
    providers = row.get("providers")
    existing = providers.get(args.provider) if isinstance(providers, dict) else None
    if existing is not None:
        if isinstance(existing, dict) and existing.get("shim") == SHIM_NAME:
            print(f"Provider '{args.provider}' is already configured; left unchanged.")
            return 0
        print(
            f"Provider '{args.provider}' already exists in the gateway config "
            "with different settings; edit the config or pass a different "
            "--provider.",
            file=sys.stderr,
        )
        return 1
    patch: dict[str, Any] = {
        "providers": {args.provider: {"shim": SHIM_NAME}},
    }
    result = _gw.config_apply(patch, path)
    if not result.get("ok"):
        detail = _gw.error_detail(result) or "the gateway refused the patch"
        print(f"Failed: {detail}", file=sys.stderr)
        return 1
    if result.get("changed") is False:
        print(f"Provider '{args.provider}' is already configured; left unchanged.")
        return 0
    print(f"Provider '{args.provider}' added.")
    return 0


def _cmd_config(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="llm-rosetta claude config",
        description="Show the Claude part of the gateway config.",
    )
    parser.add_argument(
        "--json", action="store_true", help="print the Claude section as JSON"
    )
    args = parser.parse_args(argv)
    row = _load_config(_config.default_config_path())
    view: dict[str, Any] = {
        "path": row.get("path"),
        "migration_pending": bool(row.get("migration_pending")),
        "providers": row.get("providers")
        if isinstance(row.get("providers"), dict)
        else {},
        "models": row.get("models") if isinstance(row.get("models"), dict) else {},
        "references": row.get("references")
        if isinstance(row.get("references"), dict)
        else {},
    }
    if args.json:
        print(json.dumps(view, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    print(f"Config: {view['path']}")
    if view["migration_pending"]:
        print("Migration pending: yes")
    print(f"Providers: {', '.join(sorted(view['providers'])) or '(none)'}")
    print(f"Models: {', '.join(sorted(view['models'])) or '(none)'}")
    return 0


def _cmd_login(argv: Sequence[str] | None = None) -> int:
    """Sign in through the gateway's vendor-managed sign-in flow."""
    parser = argparse.ArgumentParser(
        prog="llm-rosetta claude login",
        description="Sign in the Claude CLI through the gateway.",
    )
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    args = parser.parse_args(argv)
    result = _gw.credential(args.provider, _config.default_config_path())
    if not result.get("ok"):
        detail = _gw.error_detail(result) or "the gateway refused the sign-in"
        hint = (
            "; run `llm-rosetta claude init` first"
            if "Unknown provider" in detail
            else ""
        )
        print(f"Sign-in failed: {detail}{hint}", file=sys.stderr)
        return 1
    record = result.get("record")
    subject = ""
    if isinstance(record, dict):
        subject = str(record.get("subject") or record.get("email") or "")
    suffix = f" ({subject})" if subject else ""
    print(f"Signed in: provider '{args.provider}'{suffix}")
    return 0


COMMANDS = {"init": init, "config": config, "login": login}
