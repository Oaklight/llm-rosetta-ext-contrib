"""Call gateway's machine-readable config channel (ext -> gateway subprocess)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any


def _bin() -> str:
    return os.environ.get("LLM_ROSETTA_BIN") or "llm-rosetta"


def _run(
    args: list[str], *, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the gateway CLI and return its completed process.

    Raises:
        RuntimeError: The gateway CLI is not installed or cannot be started.
    """
    try:
        return subprocess.run(
            args,
            input=input_text,
            check=False,
            text=True,
            capture_output=True,
        )
    except OSError as exc:
        raise RuntimeError(f"could not run the gateway CLI ({args[0]}): {exc}") from exc


def _parse_json(text: str | None) -> dict[str, Any] | None:
    """Parse the JSON object in *text*, skipping any log lines before it."""
    raw = (text or "").strip()
    if not raw:
        return None
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(raw, index)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def error_detail(result: dict[str, Any]) -> str:
    """Return the operator-facing reason carried by a wrapper result."""
    errors = result.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(item) for item in errors)
    for key in ("error", "stderr", "raw"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def config_show(
    config_path: Path | str | None,
    *,
    as_json: bool = True,
    filter_prefix: str | None = None,
) -> dict[str, Any]:
    """Read the gateway config.

    On failure the returned mapping follows the wrapper contract with
    ``ok: False`` and either the gateway's JSON error payload or its message.
    """
    args = [_bin(), "gateway", "config", "show"]
    if config_path:
        args += ["--config", str(config_path)]
    if as_json:
        args += ["--json"]
    if filter_prefix:
        args += ["--filter", filter_prefix]
    proc = _run(args)
    if not as_json:
        if proc.returncode == 0:
            return {"raw": proc.stdout}
        detail = (proc.stderr or proc.stdout).strip()
        return {
            "ok": False,
            "returncode": proc.returncode,
            "error": detail or f"gateway config show exited {proc.returncode}",
            "stderr": proc.stderr,
        }
    data = _parse_json(proc.stdout)
    if proc.returncode != 0:
        error = _parse_json(proc.stderr)
        if error is not None:
            error["ok"] = False
            if proc.stderr and "stderr" not in error:
                error["stderr"] = proc.stderr
            return error
        detail = (proc.stderr or proc.stdout).strip()
        return {
            "ok": False,
            "returncode": proc.returncode,
            "error": detail or f"gateway config show exited {proc.returncode}",
            "stderr": proc.stderr,
        }
    if data is None:
        detail = (proc.stderr or "").strip()
        message = "gateway config show returned invalid JSON"
        if detail:
            message = f"{message}: {detail}"
        return {
            "ok": False,
            "error": message,
            "raw": proc.stdout,
            "stderr": proc.stderr,
        }
    return data


def config_apply(
    patch: dict[str, Any],
    config_path: Path | str | None,
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Apply a JSON patch through the gateway and return its JSON answer."""
    args = [_bin(), "gateway", "config", "apply", "--json"]
    if replace:
        args.append("--replace")
    if config_path:
        args += ["--config", str(config_path)]
    proc = _run(args, input_text=json.dumps(patch))
    data = _parse_json(proc.stdout)
    if data is None:
        data = _parse_json(proc.stderr)
    if data is None:
        detail = (proc.stderr or proc.stdout or "").strip()
        message = "gateway config apply returned invalid JSON"
        if detail:
            message = f"{message}: {detail}"
        data = {
            "ok": False,
            "error": message,
            "raw": proc.stdout,
            "stderr": proc.stderr,
        }
    if proc.returncode != 0:
        data["ok"] = False
        if proc.stderr and not data.get("stderr"):
            data["stderr"] = proc.stderr
    else:
        data.setdefault("ok", True)
    return data


def credential(provider: str, config_path: Path | str | None = None) -> dict[str, Any]:
    """Run the gateway's shim sign-in for *provider* and return its JSON answer."""
    args = [_bin(), "gateway", "credential", provider, "--json"]
    if config_path:
        args += ["--config", str(config_path)]
    proc = _run(args)
    data = _parse_json(proc.stdout)
    if data is None:
        data = _parse_json(proc.stderr)
    if data is None:
        data = {"ok": False, "raw": proc.stdout.strip()}
    if proc.returncode != 0:
        data["ok"] = False
    else:
        data.setdefault("ok", True)
    if proc.stderr and not data.get("stderr"):
        data["stderr"] = proc.stderr
    return data
