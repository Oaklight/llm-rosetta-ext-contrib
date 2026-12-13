"""The ``llm-rosetta claude`` commands."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import config as _config
from . import gateway as _gw


DEFAULT_PROVIDER = "claude"


def _load_config(path) -> dict[str, Any]:
    row = _gw.config_show(path, filter_prefix="claude")
    return row.get("document") or {}


def init(argv: Sequence[str] | None = None) -> int:
    """Add the Claude provider to the gateway config."""
    try:
        return _cmd_init(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


def config(argv: Sequence[str] | None = None) -> int:
    try:
        return _cmd_config(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


def login(argv: Sequence[str] | None = None) -> int:
    try:
        return _cmd_login(argv)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


def _cmd_init(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="llm-rosetta claude init", description="Add the Claude provider to the gateway config.")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER, help="provider name")
    args = parser.parse_args(argv)
    patch: dict[str, Any] = {"providers": {args.provider: {"shim": "claude--messages"}}}
    result = _gw.config_apply(patch, _config.default_config_path())
    if not result.get("ok"):
        detail = (result.get("stderr") or json.dumps(result))[:600]
        print(f"Failed: {detail}", file=sys.stderr)
        return 1
    print(f"Provider '{args.provider}' added.")
    return 0


def _cmd_config(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="llm-rosetta claude config", description="Show Claude part of gateway config.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    doc = _load_config(_config.default_config_path())
    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print(json.dumps(doc, indent=2))
    return 0


def _cmd_login(argv: Sequence[str] | None = None) -> int:
    """Sign in through the gateway, which owns credential persistence."""
    parser = argparse.ArgumentParser(prog="llm-rosetta claude login", description="Sign in the Claude CLI via the gateway.")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    args = parser.parse_args(argv)
    result = _gw.credential(args.provider, _config.default_config_path())
    if not result.get("ok"):
        detail = (result.get("stderr") or result.get("raw") or "").strip()
        hint = "; run `llm-rosetta claude init` first" if "Unknown provider" in detail else ""
        print(f"Sign-in failed: {detail or 'the gateway refused the sign-in'}{hint}", file=sys.stderr)
        return 1
    print(f"Provider: {args.provider}")
    if result.get("auth_state_dir"):
        print(f"Record stored by the gateway at {result['auth_state_dir']}")
    return 0


COMMANDS = {"init": init, "config": config, "login": login}
