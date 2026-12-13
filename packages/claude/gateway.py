"""Call gateway's machine-readable config channel (ext → gateway subprocess)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any


def _bin() -> str:
    import os
    return os.environ.get("LLM_ROSETTA_BIN") or "llm-rosetta"


def config_show(config_path: Path | str | None, *, as_json: bool = True, filter_prefix: str | None = None) -> dict[str, Any]:
    args = [_bin(), "gateway", "config", "show"]
    if config_path:
        args += ["--config", str(config_path)]
    if as_json:
        args += ["--json"]
    if filter_prefix:
        args += ["--filter", filter_prefix]
    try:
        out = subprocess.check_output(args, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError("gateway not installed: pip install llm-rosetta-gateway") from exc
    return json.loads(out) if as_json else {"raw": out}


def config_apply(patch: dict[str, Any], config_path: Path | str | None, *, replace: bool = False) -> dict[str, Any]:
    args = [_bin(), "gateway", "config", "apply", "--json"]
    if replace:
        args.append("--replace")
    if config_path:
        args += ["--config", str(config_path)]
    try:
        proc = subprocess.run(args, input=json.dumps(patch), check=False, text=True, capture_output=True)
    except FileNotFoundError as exc:
        raise RuntimeError("gateway not installed: pip install llm-rosetta-gateway") from exc
    out = proc.stdout or proc.stderr
    try:
        data = json.loads(out) if out.strip().startswith("{") else {"ok": False, "raw": out}
    except Exception:
        data = {"ok": False, "raw": out, "stderr": proc.stderr}
    if proc.returncode != 0 and data.get("ok") is not False:
        data["ok"] = False
    return data


def credential(provider: str, config_path: Path | str | None = None) -> dict[str, Any]:
    """Run the gateway's shim sign-in for *provider* and return its JSON answer."""
    args = [_bin(), "gateway", "credential", provider, "--json"]
    if config_path:
        args += ["--config", str(config_path)]
    try:
        proc = subprocess.run(args, check=False, text=True, capture_output=True)
    except FileNotFoundError as exc:
        raise RuntimeError("gateway not installed: pip install llm-rosetta-gateway") from exc
    out = proc.stdout.strip()
    try:
        data = json.loads(out) if out.startswith("{") else {"ok": False, "raw": out}
    except Exception:
        data = {"ok": False, "raw": out, "stderr": proc.stderr}
    if proc.returncode != 0:
        data["ok"] = False
        data.setdefault("stderr", proc.stderr)
    return data
