"""Lossy Chat Completions -> FIM prototype transforms for GitHub Copilot.

The leaf is an explicit, experimental opt-in lane.  It maps Chat Completions
requests to the FIM proxy body and provides a simple raw-chunk fallback for
pipelines without the stateful ``fim_bridge`` transport.  Real tool-call
protocol adaptation and per-request buffering live in
``llm_rosetta_ext.github_copilot.transport``.

Honest boundaries:

* ``messages`` are flattened into one ``prompt`` using an unpredictable
  per-request role delimiter (``<|rosetta:<nonce>:role|>``); role-like markers
  inside content are escaped so a message cannot forge a turn boundary.
* ``suffix`` is always empty (a chat request has no cursor/suffix).
* Function tools are rendered as prompt-level JSON instructions; the lane has
  no native tool-calling channel.  A transport-side adapter can turn strictly
  validated prompt JSON into standard Chat Completions ``tool_calls``, but that
  remains emulation and never claims native model support.
* Images have no FIM wire field: they become an explicit visible placeholder
  and a warning (no silent fallback).
* The engine is fixed by the lane path (``gpt-41-copilot``); the response has
  no model/usage fields from FIM, and no token counts are invented.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from typing import Any

from llm_rosetta.contracts.transform import NamedTransform

logger = logging.getLogger(__name__)

FIM_ENGINE_MODEL = "gpt-41-copilot"
FIM_DEFAULT_MAX_TOKENS = 500
META_KEY = "_rosetta_fim"

_ROLE_LIKE_RE = re.compile(r"<\|[^|\n]{1,120}\|>")
_SAFE_ROLE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def role_marker(nonce: str, role: str) -> str:
    """Return the per-request role delimiter."""
    return f"<|rosetta:{nonce}:{role}|>"


def _escape_match(match: re.Match[str]) -> str:
    raw = match.group(0)
    # Escape only the delimiter edges; preserve the visible inner text.
    return raw.replace("<|", "&lt;|", 1)[:-2] + "|&gt;"


def escape_role_markers(text: str) -> str:
    """Escape role-like delimiters in untrusted content while keeping the text."""
    text = _ROLE_LIKE_RE.sub(_escape_match, text)
    return text.replace("<|rosetta:", "&lt;|rosetta:")


def sanitize_role_markers(text: str, nonce: str | None = None) -> str:
    """Neutralize forged delimiters in model output without dropping content."""
    text = escape_role_markers(text)
    if nonce:
        text = text.replace(f"<|rosetta:{nonce}:", f"&lt;|rosetta:{nonce}:")
    return text


def _content_text(content: Any) -> str:
    """Render one message content value as plain text, escaping role markers."""
    if content is None:
        return ""
    if isinstance(content, str):
        return escape_role_markers(content)
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(escape_role_markers(part))
            elif not isinstance(part, dict):
                parts.append(escape_role_markers(str(part)))
            elif part.get("type") in ("text", "input_text"):
                parts.append(escape_role_markers(str(part.get("text", ""))))
            elif part.get("type") in ("image", "image_url", "input_image"):
                logger.warning(
                    "github_copilot FIM prototype: image content omitted on the "
                    "text-only FIM lane (no native vision, no silent fallback)"
                )
                parts.append("[image omitted: FIM prototype is text-only]")
            else:
                parts.append(
                    escape_role_markers(
                        json.dumps(
                            part, ensure_ascii=False, sort_keys=True, default=str
                        )
                    )
                )
        return "\n".join(parts)
    return escape_role_markers(
        json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
    )


def _render_tool_calls(tool_calls: Any) -> str:
    """Render prior assistant tool calls as escaped plain text."""
    if not isinstance(tool_calls, list):
        return ""
    rendered: list[str] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            rendered.append(escape_role_markers(str(call)))
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = fn.get("name") or call.get("name") or "unknown"
        arguments = fn.get("arguments", call.get("arguments", ""))
        ident = call.get("id") or ""
        if not isinstance(arguments, str):
            arguments = json.dumps(
                arguments, ensure_ascii=False, sort_keys=True, default=str
            )
        rendered.append(
            escape_role_markers(f"[tool_call id={ident!r} name={name!r}] {arguments}")
        )
    return "\n".join(rendered)


def serialize_messages(messages: Any, *, nonce: str | None = None) -> str:
    """Flatten Chat Completions messages into a FIM prompt prefix.

    Delimiters include a per-request nonce so ordinary content cannot forge a
    role marker; any role-like marker in content is escaped visibly.
    """
    nonce = nonce or secrets.token_hex(8)
    if not isinstance(messages, list):
        return role_marker(nonce, "assistant")
    blocks: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        raw_role = str(message.get("role") or "user")
        role = _SAFE_ROLE_RE.sub("_", raw_role).strip("_")[:32] or "user"
        blocks.append(role_marker(nonce, role))
        if role == "tool":
            extras: list[str] = []
            if message.get("name"):
                extras.append(f"name={message['name']!r}")
            if message.get("tool_call_id"):
                extras.append(f"id={message['tool_call_id']!r}")
            if extras:
                blocks.append(escape_role_markers("[tool " + " ".join(extras) + "]"))
        body = _content_text(message.get("content"))
        if body:
            blocks.append(body)
        calls = _render_tool_calls(message.get("tool_calls"))
        if calls:
            blocks.append(calls)
    blocks.append(role_marker(nonce, "assistant"))
    return "\n".join(blocks)


def _normalize_tool_specs(tools: Any) -> list[dict[str, Any]]:
    """Return function tools as flat name/description/schema dicts."""
    if not isinstance(tools, list):
        return []
    normalized: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
        elif "type" not in tool and isinstance(tool.get("name"), str):
            fn = tool
        else:
            logger.warning(
                "github_copilot FIM prototype: ignoring unsupported tool entry "
                "(only function tools can be rendered in prompt text)"
            )
            continue
        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue
        spec: dict[str, Any] = {"name": name}
        if fn.get("description") is not None:
            spec["description"] = fn["description"]
        parameters = fn.get("parameters")
        spec["parameters"] = (
            parameters
            if isinstance(parameters, dict)
            else {"type": "object", "properties": {}}
        )
        normalized.append(spec)
    return normalized


def serialize_tool_prompt(tools: Any, *, requirement: str | None = None) -> str:
    """Render function tool schemas as explicit prompt-level JSON instructions."""
    specs = _normalize_tool_specs(tools)
    if not specs:
        return ""
    lines = [
        "Available tools (JSON schemas):",
        escape_role_markers(json.dumps(specs, ensure_ascii=False, sort_keys=True)),
        "If tool use is needed, reply ONLY with one JSON object of the form "
        '{"tool_calls":[{"name":"<tool name>","arguments":{...}}]} '
        '(one or more entries; a single {"tool_call":{"name":...,"arguments":{...}}} is also accepted). '
        "If no tool is needed, reply with plain text and do not output a tool_calls object. "
        "This is prompt-level text emulation, not a native tool call.",
    ]
    if requirement:
        lines.append(escape_role_markers(requirement))
    return "\n".join(lines)


def _inject_before_cue(prompt: str, block: str, nonce: str) -> str:
    cue = role_marker(nonce, "assistant")
    if prompt.endswith(cue):
        return prompt[: -len(cue)] + block + "\n" + cue
    return prompt + "\n" + block


def _schema_error(value: Any, schema: Any, path: str = "$") -> str | None:
    """Validate *value* against the JSON-Schema subset used by tool parameters."""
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
        properties = schema.get("properties")
        props = properties if isinstance(properties, dict) else {}
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                return f"{path}: unexpected properties {extra}"
        for key, item in value.items():
            prop_schema = props.get(key)
            if prop_schema is not None:
                error = _schema_error(item, prop_schema, f"{path}.{key}")
                if error:
                    return error
    elif kind == "array":
        if not isinstance(value, list):
            return f"{path}: expected array"
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(value) < min_items:
            return f"{path}: expected at least {min_items} items"
        max_items = schema.get("maxItems")
        if isinstance(max_items, int) and len(value) > max_items:
            return f"{path}: expected at most {max_items} items"
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                error = _schema_error(item, items, f"{path}[{index}]")
                if error:
                    return error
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
    min_length = schema.get("minLength")
    if (
        isinstance(min_length, int)
        and isinstance(value, str)
        and len(value) < min_length
    ):
        return f"{path}: expected length >= {min_length}"
    max_length = schema.get("maxLength")
    if (
        isinstance(max_length, int)
        and isinstance(value, str)
        and len(value) > max_length
    ):
        return f"{path}: expected length <= {max_length}"
    return None


def parse_prompt_tool_calls(
    text: str, tools: Any, *, required_name: str | None = None
) -> dict[str, Any]:
    """Parse strict/fenced prompt-level JSON into one or more validated calls."""
    specs = _normalize_tool_specs(tools)
    by_name = {spec["name"]: spec for spec in specs}
    if not by_name:
        return {"valid": False, "strict_json": False, "reason": "no function tools"}
    if not isinstance(text, str):
        return {"valid": False, "strict_json": False, "reason": "text is not a string"}
    raw = text.strip()
    if not raw:
        return {"valid": False, "strict_json": False, "reason": "empty text"}
    candidate = raw
    extracted_fence = False
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1]).strip()
            extracted_fence = True
    try:
        obj = json.loads(candidate)
    except Exception as exc:
        return {"valid": False, "strict_json": False, "reason": f"invalid JSON: {exc}"}
    strict = not extracted_fence
    if not isinstance(obj, dict):
        return {
            "valid": False,
            "strict_json": strict,
            "reason": "top-level JSON must be an object",
        }
    if set(obj) == {"tool_call"}:
        raw_calls = [obj["tool_call"]]
    elif set(obj) == {"tool_calls"}:
        if not isinstance(obj["tool_calls"], list) or not obj["tool_calls"]:
            return {
                "valid": False,
                "strict_json": strict,
                "reason": "tool_calls must be a non-empty array",
            }
        raw_calls = obj["tool_calls"]
    else:
        return {
            "valid": False,
            "strict_json": strict,
            "reason": 'top-level must be {"tool_call": ...} or {"tool_calls": [...]}',
        }
    if len(raw_calls) > 32:
        return {
            "valid": False,
            "strict_json": strict,
            "reason": "too many tool calls (max 32)",
        }
    calls: list[dict[str, Any]] = []
    for index, call in enumerate(raw_calls):
        if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
            return {
                "valid": False,
                "strict_json": strict,
                "reason": f"call[{index}] must contain exactly name and arguments",
            }
        name = call["name"]
        if not isinstance(name, str) or name not in by_name:
            return {
                "valid": False,
                "strict_json": strict,
                "reason": f"unknown tool {name!r}",
            }
        if required_name is not None and name != required_name:
            return {
                "valid": False,
                "strict_json": strict,
                "reason": f"tool_choice requires {required_name!r}, got {name!r}",
                "tool_choice_mismatch": True,
            }
        arguments = call["arguments"]
        if not isinstance(arguments, dict):
            return {
                "valid": False,
                "strict_json": strict,
                "reason": f"call[{index}] arguments must be an object",
            }
        error = _schema_error(arguments, by_name[name]["parameters"])
        if error:
            return {"valid": False, "strict_json": strict, "reason": error}
        calls.append({"name": name, "arguments": arguments})
    result: dict[str, Any] = {
        "valid": True,
        "strict_json": strict,
        "extracted_fence": extracted_fence,
        "calls": calls,
    }
    if len(calls) == 1:
        result["name"] = calls[0]["name"]
        result["arguments"] = calls[0]["arguments"]
    return result


def validate_prompt_tool_call(text: str, tools: Any) -> dict[str, Any]:
    """Validate a prompt-level JSON tool call (wrapper over parse_prompt_tool_calls)."""
    return parse_prompt_tool_calls(text, tools)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _combine_stops(raw_stop: Any, nonce: str) -> list[str]:
    stops: list[str] = []
    if isinstance(raw_stop, str) and raw_stop:
        stops.append(raw_stop)
    elif isinstance(raw_stop, list):
        stops.extend(item for item in raw_stop if isinstance(item, str) and item)
    internal = f"<|rosetta:{nonce}:"
    if internal not in stops:
        stops.append(internal)
    seen: set[str] = set()
    ordered: list[str] = []
    for item in stops:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _tool_choice_meta(
    raw: Any, tools: list[dict[str, Any]]
) -> tuple[dict[str, Any], str | None]:
    if raw is None:
        return {"mode": "auto"}, None
    if isinstance(raw, str):
        if raw == "none":
            return {"mode": "none"}, None
        if raw == "required":
            return {"mode": "required"}, None
        return {"mode": "auto"}, None
    if isinstance(raw, dict) and raw.get("type") == "function":
        fn = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        name = fn.get("name")
        if isinstance(name, str) and name:
            return {"mode": "function", "name": name}, name
    return {"mode": "auto"}, None


def chat_to_fim(body: dict[str, Any], *, nonce: str | None = None) -> dict[str, Any]:
    """Rewrite a Chat Completions request body into the FIM proxy body."""
    if "prompt" in body and "messages" not in body:
        return body  # already FIM-shaped (idempotent)
    nonce = nonce or secrets.token_hex(8)
    normalized_tools = _normalize_tool_specs(body.get("tools"))
    choice_meta, required_name = _tool_choice_meta(
        body.get("tool_choice"), normalized_tools
    )
    mode = choice_meta["mode"]
    prompt = serialize_messages(body.get("messages"), nonce=nonce)

    if normalized_tools and mode != "none":
        render_tools = normalized_tools
        requirement = None
        if mode == "function" and required_name:
            selected = [t for t in normalized_tools if t["name"] == required_name]
            render_tools = selected or normalized_tools
            requirement = f'You MUST call the tool "{required_name}"; do not reply with plain text or another tool.'
        elif mode == "required":
            requirement = "You MUST call at least one tool in this reply; do not reply with plain text."
        tool_prompt = serialize_tool_prompt(render_tools, requirement=requirement)
        if tool_prompt:
            prompt = _inject_before_cue(prompt, tool_prompt, nonce)
            logger.warning(
                "github_copilot FIM prototype: tools rendered as prompt-level JSON "
                "instructions only; no native tool_calls and tool_choice is enforced by the adapter"
            )
    else:
        if mode == "function" and required_name:
            choice_meta = {"mode": "function", "name": required_name}
        elif mode == "none":
            choice_meta = {"mode": "none"}

    unsupported = [
        key
        for key in (
            "tools",
            "tool_choice",
            "functions",
            "function_call",
            "response_format",
            "stream_options",
            "logprobs",
            "top_logprobs",
            "presence_penalty",
            "frequency_penalty",
            "logit_bias",
            "seed",
            "user",
        )
        if key in body and key not in {"tools", "tool_choice"}
    ]
    if unsupported:
        logger.warning(
            "github_copilot FIM prototype: dropping unsupported Chat Completions "
            "field(s) %s; there is no native tool_calls, role isolation or usage",
            ", ".join(unsupported),
        )

    fim: dict[str, Any] = {
        "prompt": prompt,
        "suffix": "",
        "stream": True,
    }
    max_tokens = body.get("max_completion_tokens")
    if not _is_int(max_tokens) or max_tokens <= 0:
        max_tokens = body.get("max_tokens")
    if not _is_int(max_tokens) or max_tokens <= 0:
        max_tokens = FIM_DEFAULT_MAX_TOKENS
    fim["max_tokens"] = max_tokens
    for key in ("temperature", "top_p"):
        if (
            key in body
            and isinstance(body[key], (int, float))
            and not isinstance(body[key], bool)
        ):
            fim[key] = body[key]
    n = body.get("n")
    fim["n"] = n if _is_int(n) and n > 0 else 1
    if fim["n"] > 1:
        logger.warning(
            "github_copilot FIM prototype: n=%d is passed upstream, but the "
            "fim_bridge adapter emits only choice index 0",
            fim["n"],
        )
    if "stop" in body and body["stop"] is not None:
        fim["stop"] = _combine_stops(body["stop"], nonce)
    else:
        fim["stop"] = [f"<|rosetta:{nonce}:"]
    fim[META_KEY] = {
        "engine": FIM_ENGINE_MODEL,
        "model": body.get("model")
        if isinstance(body.get("model"), str) and body.get("model")
        else FIM_ENGINE_MODEL,
        "nonce": nonce,
        "tools": normalized_tools,
        "tool_choice": choice_meta,
    }
    return fim


def fim_to_chat_chunk(chunk: dict[str, Any]) -> dict[str, Any]:
    """Fallback raw FIM chunk -> Chat Completions text chunk transform.

    Used when the pipeline is exercised without the stateful transport.  It
    is idempotent for already-converted Chat Completion chunks.
    """
    if not isinstance(chunk, dict):
        return chunk
    choices = chunk.get("choices")
    if not isinstance(choices, list):
        return chunk
    if any(
        isinstance(choice, dict) and ("delta" in choice or "message" in choice)
        for choice in choices
    ):
        return chunk
    if not any(isinstance(choice, dict) and "text" in choice for choice in choices):
        return chunk
    out_choices: list[dict[str, Any]] = []
    for position, choice in enumerate(choices):
        if not isinstance(choice, dict):
            continue
        text = choice.get("text")
        delta: dict[str, Any] = {}
        if isinstance(text, str) and text:
            delta["content"] = sanitize_role_markers(text)
        out_choices.append(
            {
                "index": choice.get("index", position),
                "delta": delta,
                "finish_reason": choice.get("finish_reason"),
            }
        )
    return {
        "id": str(chunk.get("id") or "chatcmpl-fim"),
        "object": "chat.completion.chunk",
        "created": chunk.get("created") if _is_int(chunk.get("created")) else 0,
        "model": str(chunk.get("model") or FIM_ENGINE_MODEL),
        "choices": out_choices,
    }


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Offer only catalog completion models on this experimental lane."""
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        caps = entry.get("capabilities")
        if not isinstance(caps, dict) or caps.get("type") != "completion":
            continue
        model_id = entry.get("id")
        if isinstance(model_id, str) and model_id:
            ids.append(model_id)
    return ids, {}


post_ir_transforms = (NamedTransform(chat_to_fim, "chat_to_fim()"),)
response_body_transforms = (NamedTransform(fim_to_chat_chunk, "fim_to_chat_chunk()"),)
