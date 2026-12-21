"""Stateful FIM -> Chat Completions adapter.

This module is deliberately independent of the stateless per-chunk body
transform.  A transport call owns one :class:`FIMRequestAdapter` for the
duration of a request, so it can buffer the legacy FIM text (needed to parse
a prompt-level JSON tool call), sanitize forged role delimiters without
hiding text, and emit standard Chat Completions chunks or a full body.

The adapter never claims native tool calling: tool_calls emerge only from a
validated prompt-level JSON envelope and are documented as emulated.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Iterator, Mapping
from typing import Any

META_KEY = "_rosetta_fim"
DEFAULT_MODEL = "gpt-41-copilot"

_ROLE_LIKE_RE = re.compile(r"<\|[^|\n]{1,120}\|>")


def role_marker(nonce: str, role: str) -> str:
    return f"<|rosetta:{nonce}:{role}|>"


def escape_control_markers(text: str) -> str:
    """Visible escaping for role-like markers in model/user text."""

    def repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        return raw.replace("<|", "&lt;|", 1)[:-2] + "|&gt;"

    text = _ROLE_LIKE_RE.sub(repl, text)
    text = text.replace("<|rosetta:", "&lt;|rosetta:")
    return text


def sanitize_output_text(text: str, nonce: str | None = None) -> str:
    """Neutralize forged role delimiters in generated text without truncating it."""
    text = escape_control_markers(text)
    if nonce:
        text = text.replace(f"<|rosetta:{nonce}:", f"&lt;|rosetta:{nonce}:")
    return text


def _normalize_tools(tools: Any) -> list[dict[str, Any]]:
    if not isinstance(tools, list):
        return []
    out: list[dict[str, Any]] = []
    for item in tools:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function" and isinstance(item.get("function"), dict):
            fn = item["function"]
        elif isinstance(item.get("name"), str):
            fn = item
        else:
            continue
        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue
        params = fn.get("parameters")
        spec = {"name": name}
        if fn.get("description") is not None:
            spec["description"] = fn["description"]
        spec["parameters"] = (
            params
            if isinstance(params, dict)
            else {
                "type": "object",
                "properties": {},
            }
        )
        out.append(spec)
    return out


def _schema_error(value: Any, schema: Any, path: str = "$") -> str | None:
    if not isinstance(schema, dict):
        return None
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return f"{path}: expected object"
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if key not in value:
                    return f"{path}: missing required property {key!r}"
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                return f"{path}: unexpected properties {extra}"
        for key, item in value.items():
            ps = props.get(key)
            if ps is not None:
                err = _schema_error(item, ps, f"{path}.{key}")
                if err:
                    return err
    elif kind == "array":
        if not isinstance(value, list):
            return f"{path}: expected array"
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            return f"{path}: expected at least {schema['minItems']} items"
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            return f"{path}: expected at most {schema['maxItems']} items"
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                err = _schema_error(item, items, f"{path}[{i}]")
                if err:
                    return err
    elif kind == "string":
        if not isinstance(value, str):
            return f"{path}: expected string"
    elif kind == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return f"{path}: expected integer"
    elif kind == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return f"{path}: expected number"
    elif kind == "boolean":
        if not isinstance(value, bool):
            return f"{path}: expected boolean"
    elif kind == "null":
        if value is not None:
            return f"{path}: expected null"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return f"{path}: value {value!r} not in enum"
    if isinstance(schema.get("minLength"), int) and isinstance(value, str):
        if len(value) < schema["minLength"]:
            return f"{path}: expected length >= {schema['minLength']}"
    if isinstance(schema.get("maxLength"), int) and isinstance(value, str):
        if len(value) > schema["maxLength"]:
            return f"{path}: expected length <= {schema['maxLength']}"
    return None


def parse_tool_calls(
    text: str,
    tools: list[dict[str, Any]],
    *,
    required_name: str | None = None,
) -> dict[str, Any]:
    """Parse strict/fenced prompt-level JSON into validated tool calls."""
    by_name = {t["name"]: t for t in tools}
    if not by_name:
        return {"valid": False, "reason": "no tools available", "strict_json": False}
    raw = text.strip()
    if not raw:
        return {"valid": False, "reason": "empty output", "strict_json": False}
    candidate = raw
    fenced = False
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1]).strip()
            fenced = True
    try:
        obj = json.loads(candidate)
    except Exception as exc:
        return {"valid": False, "reason": f"invalid JSON: {exc}", "strict_json": False}
    strict = not fenced
    if not isinstance(obj, dict):
        return {
            "valid": False,
            "reason": "top-level JSON must be an object",
            "strict_json": strict,
        }
    if set(obj) == {"tool_call"}:
        raw_calls = [obj["tool_call"]]
    elif set(obj) == {"tool_calls"}:
        if not isinstance(obj["tool_calls"], list) or not obj["tool_calls"]:
            return {
                "valid": False,
                "reason": "tool_calls must be a non-empty array",
                "strict_json": strict,
            }
        raw_calls = obj["tool_calls"]
    else:
        return {
            "valid": False,
            "reason": 'expected {"tool_call": {...}} or {"tool_calls": [...]}',
            "strict_json": strict,
        }
    if len(raw_calls) > 32:
        return {
            "valid": False,
            "reason": "too many tool calls (max 32)",
            "strict_json": strict,
        }
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(raw_calls):
        if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
            return {
                "valid": False,
                "reason": f"call[{index}] must contain exactly name and arguments",
                "strict_json": strict,
            }
        name = call["name"]
        if not isinstance(name, str) or name not in by_name:
            return {
                "valid": False,
                "reason": f"unknown tool {name!r}",
                "strict_json": strict,
            }
        if required_name is not None and name != required_name:
            return {
                "valid": False,
                "reason": f"tool_choice requires {required_name!r}, got {name!r}",
                "strict_json": strict,
                "tool_choice_mismatch": True,
            }
        args = call["arguments"]
        if not isinstance(args, dict):
            return {
                "valid": False,
                "reason": f"call[{index}] arguments must be an object",
                "strict_json": strict,
            }
        err = _schema_error(args, by_name[name]["parameters"])
        if err:
            return {"valid": False, "reason": err, "strict_json": strict}
        calls.append({"name": name, "arguments": args})
    return {"valid": True, "calls": calls, "strict_json": strict, "fenced": fenced}


def _looks_like_tool_attempt(text: str) -> bool:
    stripped = text.strip()
    if not (stripped.startswith("{") or stripped.startswith("```")):
        return False
    return '"tool_call"' in stripped or '"tool_calls"' in stripped


def _choice_parts(choice: Any) -> tuple[str, str | None]:
    if isinstance(choice, Mapping):
        mode = str(choice.get("mode") or "auto")
        name = choice.get("name") if isinstance(choice.get("name"), str) else None
        return mode, name
    if isinstance(choice, str) and choice in {"auto", "none", "required"}:
        return choice, None
    return "auto", None


def preflight_error(metadata: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Reject a tool_choice that cannot be satisfied before calling upstream."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    tools = _normalize_tools(meta.get("tools"))
    mode, required_name = _choice_parts(meta.get("tool_choice"))
    if mode == "none":
        return None
    if mode in {"required", "function"}:
        if not tools:
            return _error_plan(
                "tool_choice requires tools, but no function tools are available",
                code="tool_choice_mismatch",
            )
        if mode == "function" and required_name not in {t["name"] for t in tools}:
            return _error_plan(
                f"tool_choice names unknown tool {required_name!r}",
                code="tool_choice_mismatch",
            )
    return None


def plan_response(
    raw_text: str,
    metadata: Mapping[str, Any] | None,
    upstream_finish: str | None = None,
) -> dict[str, Any]:
    """Decide text vs validated tool calls vs protocol error for one FIM result."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    nonce = meta.get("nonce")
    tools = _normalize_tools(meta.get("tools"))
    mode, required_name = _choice_parts(meta.get("tool_choice"))
    if mode == "none":
        tools = []
        required_name = None
    finish = (
        upstream_finish
        if upstream_finish in {"stop", "length", "content_filter"}
        else "stop"
    )

    blocked = preflight_error(meta)
    if blocked is not None:
        return blocked

    if tools:
        parsed = parse_tool_calls(raw_text, tools, required_name=required_name)
        if parsed.get("valid"):
            calls = parsed["calls"]
            if mode in {"required", "function"} and not calls:
                return _error_plan(
                    "tool_choice requires a tool call but none was produced"
                )
            return {
                "kind": "tool_calls",
                "calls": calls,
                "nonce": nonce,
                "model": meta.get("model"),
            }
        reason = str(parsed.get("reason", "invalid tool call"))
        if mode in {"required", "function"}:
            code = (
                "tool_choice_mismatch"
                if parsed.get("tool_choice_mismatch")
                else "tool_call_validation_failed"
            )
            return _error_plan(f"prompt-level tool call invalid: {reason}", code=code)
        if _looks_like_tool_attempt(raw_text):
            return _error_plan(
                f"prompt-level tool call invalid: {reason}",
                code="tool_call_validation_failed",
            )

    return {
        "kind": "text",
        "text": sanitize_output_text(
            raw_text, nonce if isinstance(nonce, str) else None
        ),
        "finish_reason": finish,
        "model": meta.get("model"),
    }


def _error_plan(
    message: str, *, code: str = "tool_call_validation_failed"
) -> dict[str, Any]:
    return {
        "kind": "error",
        "status_code": 400,
        "error": {
            "message": message,
            "type": "invalid_request_error",
            "code": code,
        },
    }


def _response_meta(
    plan: Mapping[str, Any], *, response_id: str, model: str, created: int
) -> dict[str, Any]:
    return {
        "id": response_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
    }


def _split_chunks(text: str, size: int = 64) -> list[str]:
    if not text:
        return [""]
    return [text[i : i + size] for i in range(0, len(text), size)]


def build_nonstream(
    plan: Mapping[str, Any], *, response_id: str, model: str, created: int | None = None
) -> dict[str, Any]:
    """Build a standard non-streaming Chat Completion body for *plan*."""
    if plan.get("kind") == "error":
        return {"error": dict(plan["error"])}
    created = int(time.time()) if created is None else created
    base = _response_meta(plan, response_id=response_id, model=model, created=created)
    if plan.get("kind") == "tool_calls":
        nonce = str(plan.get("nonce") or secrets.token_hex(6))
        calls = []
        for index, call in enumerate(plan["calls"]):
            calls.append(
                {
                    "id": f"call_{nonce}_{index}",
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(
                            call["arguments"], ensure_ascii=False, separators=(",", ":")
                        ),
                    },
                }
            )
        base["choices"] = [
            {
                "index": 0,
                "message": {"role": "assistant", "content": None, "tool_calls": calls},
                "finish_reason": "tool_calls",
            }
        ]
        return base
    base["choices"] = [
        {
            "index": 0,
            "message": {"role": "assistant", "content": str(plan.get("text", ""))},
            "finish_reason": str(plan.get("finish_reason") or "stop"),
        }
    ]
    return base


def iter_stream_chunks(
    plan: Mapping[str, Any],
    *,
    response_id: str,
    model: str,
    created: int | None = None,
    argument_chunk_size: int = 64,
    text_chunk_size: int = 64,
) -> Iterator[dict[str, Any]]:
    """Yield standard Chat Completions streaming chunks for *plan*."""
    if plan.get("kind") == "error":
        return iter(())
    created = int(time.time()) if created is None else created
    base = {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
    }

    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        out = {
            **base,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return out

    chunks: list[dict[str, Any]] = []
    if plan.get("kind") == "tool_calls":
        nonce = str(plan.get("nonce") or secrets.token_hex(6))
        first = True
        for index, call in enumerate(plan["calls"]):
            args_text = json.dumps(
                call["arguments"], ensure_ascii=False, separators=(",", ":")
            )
            parts = _split_chunks(args_text, argument_chunk_size)
            call_id = f"call_{nonce}_{index}"
            for part_index, part in enumerate(parts):
                fn: dict[str, Any] = {"arguments": part}
                entry: dict[str, Any] = {"index": index, "function": fn}
                if part_index == 0:
                    entry["id"] = call_id
                    entry["type"] = "function"
                    fn["name"] = call["name"]
                delta: dict[str, Any] = {"tool_calls": [entry]}
                if first:
                    delta["role"] = "assistant"
                    delta["content"] = None
                    first = False
                chunks.append(chunk(delta))
        chunks.append(chunk({}, "tool_calls"))
        return iter(chunks)

    text = str(plan.get("text", ""))
    parts = _split_chunks(text, text_chunk_size)
    for i, part in enumerate(parts):
        delta: dict[str, Any] = {"content": part}
        if i == 0:
            delta["role"] = "assistant"
        chunks.append(chunk(delta))
    chunks.append(chunk({}, str(plan.get("finish_reason") or "stop")))
    return iter(chunks)
