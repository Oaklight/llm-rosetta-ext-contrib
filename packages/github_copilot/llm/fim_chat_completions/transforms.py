"""Lossy Chat Completions -> FIM prototype transforms for GitHub Copilot.

This leaf is an explicit, experimental prototype.  It maps a canonical Chat
Completions request body to the FIM proxy body and maps the FIM legacy
completion chunks back to Chat Completions chunks so core's existing
streaming pipeline can carry the text.

Honest loss boundaries (also documented in README.md / RESEARCH.md):

* ``messages`` are flattened into one ``prompt`` using plain-text role markers;
  the native role channel is gone (role isolation is not preserved).
* ``suffix`` is always the empty string: a chat request has no cursor/suffix.
* ``tools``, ``tool_choice``, ``functions``, ``function_call`` and
  ``response_format`` have no FIM equivalent.  Tool definitions may be rendered
  as explicit prompt-level JSON instructions (``serialize_tool_prompt``) with
  a pure validator helper (``validate_prompt_tool_call``), but the upstream
  has no native tool-calling channel: the response never carries native
  ``tool_calls`` and always finishes as plain text (``stop``/``length``).
* The upstream engine is fixed by the path (``gpt-41-copilot``); the request
  ``model`` is not forwarded and the response model is the engine id.
* The FIM response carries no usage; no token counts are invented.
* Image parts have no FIM wire representation: they become an explicit prompt
  placeholder and are logged; there is no silent fallback to another lane.
* Only streaming upstream is used (``connection.stream_required`` and
  ``stream: true``); text is the only content delta translated.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from llm_rosetta.contracts.transform import NamedTransform

logger = logging.getLogger(__name__)

#: Engine id embedded in this lane's upstream path and used as the response
#: model (the FIM wire does not echo a model).
FIM_ENGINE_MODEL = "gpt-41-copilot"

#: Client-side default from the official language server for FIM requests.
FIM_DEFAULT_MAX_TOKENS = 500

#: FIM accepts only these request body keys.
_FIM_KEYS = frozenset(
    {
        "prompt",
        "suffix",
        "max_tokens",
        "temperature",
        "top_p",
        "n",
        "stop",
        "stream",
        "extra",
    }
)

#: Chat fields with no FIM equivalent; their presence is logged as a loss.
_UNSUPPORTED_CHAT_FIELDS = (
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


def _content_text(content: Any) -> str:
    """Render one message content value as plain text without losing structure silently."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif not isinstance(part, dict):
                parts.append(str(part))
            elif part.get("type") in ("text", "input_text"):
                parts.append(str(part.get("text", "")))
            elif part.get("type") in ("image", "image_url", "input_image"):
                logger.warning(
                    "github_copilot FIM prototype: image content omitted on the "
                    "text-only FIM lane (no native vision, no silent fallback)"
                )
                parts.append("[image omitted: FIM prototype is text-only]")
            else:
                parts.append(
                    json.dumps(part, ensure_ascii=False, sort_keys=True, default=str)
                )
        return "\n".join(parts)
    return json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)


def _render_tool_calls(tool_calls: Any) -> str:
    """Render prior assistant tool calls as plain text (they are not native calls)."""
    if not isinstance(tool_calls, list):
        return ""
    rendered: list[str] = []
    for call in tool_calls:
        if not isinstance(call, dict):
            rendered.append(str(call))
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = fn.get("name") or call.get("name") or "unknown"
        arguments = fn.get("arguments", call.get("arguments", ""))
        ident = call.get("id") or ""
        rendered.append(
            f"[tool_call id={ident!r} name={name!r}] "
            + (
                arguments
                if isinstance(arguments, str)
                else json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
            )
        )
    return "\n".join(rendered)


def serialize_messages(messages: Any) -> str:
    """Flatten Chat Completions messages into a FIM prompt prefix.

    The format is deterministic and deliberately visible: each message is a
    ``<|role|>`` marker line followed by its text, prior tool calls are plain
    text, and a final ``<|assistant|>`` cue asks FIM to continue.  This is
    lossy: the upstream sees one text prefix, not separate role channels.
    """
    if not isinstance(messages, list):
        return "<|assistant|>"
    blocks: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        header = f"<|{role}|>"
        if role == "tool":
            extras: list[str] = []
            if message.get("name"):
                extras.append(f"name={message['name']!r}")
            if message.get("tool_call_id"):
                extras.append(f"id={message['tool_call_id']!r}")
            if extras:
                header = f"<|tool {' '.join(extras)}|>"
        body = _content_text(message.get("content"))
        blocks.append(header + ("\n" + body if body else ""))
        calls = _render_tool_calls(message.get("tool_calls"))
        if calls:
            blocks.append(calls)
    blocks.append("<|assistant|>")
    return "\n".join(blocks)


def _normalize_tool_specs(tools: Any) -> list[dict[str, Any]]:
    """Return Chat Completions function tools as flat name/description/schema dicts."""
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
        spec["parameters"] = parameters if isinstance(parameters, dict) else {
            "type": "object",
            "properties": {},
        }
        normalized.append(spec)
    return normalized


def serialize_tool_prompt(tools: Any) -> str:
    """Render function tool schemas as explicit prompt-level JSON instructions.

    This is *not* native tool calling: it only asks a text model to emit a
    single JSON object; the lane cannot return native ``tool_calls`` and does
    not execute or validate tool calls at runtime.  Use
    :func:`validate_prompt_tool_call` for caller-side validation.
    """
    specs = _normalize_tool_specs(tools)
    if not specs:
        return ""
    return (
        "Available tools (JSON schemas):\n"
        + json.dumps(specs, ensure_ascii=False, sort_keys=True)
        + "\nIf a tool is needed, reply ONLY with one JSON object of the form "
        '{"tool_call":{"name":"<tool name>","arguments":{...}}} and nothing else. '
        "If no tool is needed, reply with plain text and do not output a tool_call JSON object. "
        "This is prompt-level text emulation, not a native tool call."
    )


def _inject_before_cue(prompt: str, block: str) -> str:
    cue = "<|assistant|>"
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
    if isinstance(min_length, int) and isinstance(value, str) and len(value) < min_length:
        return f"{path}: expected length >= {min_length}"
    max_length = schema.get("maxLength")
    if isinstance(max_length, int) and isinstance(value, str) and len(value) > max_length:
        return f"{path}: expected length <= {max_length}"
    return None


def validate_prompt_tool_call(text: str, tools: Any) -> dict[str, Any]:
    """Validate a prompt-level JSON tool call against function schemas.

    Accepts either strict JSON or one fenced code block containing JSON.  The
    return value is a small plain dict so callers can log/drive a manual loop;
    it never turns prompt text into native ``tool_calls``.
    """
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
    if not isinstance(obj, dict) or set(obj) != {"tool_call"}:
        return {
            "valid": False,
            "strict_json": strict,
            "reason": 'top-level must be {"tool_call": ...}',
        }
    call = obj["tool_call"]
    if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
        return {
            "valid": False,
            "strict_json": strict,
            "reason": "tool_call must contain exactly name and arguments",
        }
    name = call["name"]
    if not isinstance(name, str) or name not in by_name:
        return {
            "valid": False,
            "strict_json": strict,
            "reason": f"unknown tool {name!r}",
        }
    arguments = call["arguments"]
    if not isinstance(arguments, dict):
        return {
            "valid": False,
            "strict_json": strict,
            "reason": "arguments must be an object",
        }
    error = _schema_error(arguments, by_name[name]["parameters"])
    if error:
        return {"valid": False, "strict_json": strict, "reason": error}
    return {
        "valid": True,
        "strict_json": strict,
        "extracted_fence": extracted_fence,
        "name": name,
        "arguments": arguments,
    }


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def chat_to_fim(body: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a Chat Completions request body into the FIM proxy body."""
    if "prompt" in body and "messages" not in body:
        return body  # already FIM-shaped (idempotent)

    prompt = serialize_messages(body.get("messages"))
    tool_prompt = serialize_tool_prompt(body.get("tools"))
    if tool_prompt:
        prompt = _inject_before_cue(prompt, tool_prompt)
        logger.warning(
            "github_copilot FIM prototype: tools rendered as prompt-level JSON "
            "instructions only; no native tool_calls and tool_choice is not enforced"
        )
    else:
        tool_prompt = ""

    unsupported = [
        key
        for key in _UNSUPPORTED_CHAT_FIELDS
        if key in body and not (key == "tools" and tool_prompt)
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
        if key in body and isinstance(body[key], (int, float)) and not isinstance(
            body[key], bool
        ):
            fim[key] = body[key]
    n = body.get("n")
    fim["n"] = n if _is_int(n) and n > 0 else 1
    if "stop" in body and body["stop"] is not None:
        fim["stop"] = body["stop"]

    dropped = sorted(
        key
        for key in body
        if key
        not in {
            "model",
            "messages",
            "max_tokens",
            "max_completion_tokens",
            "temperature",
            "top_p",
            "n",
            "stop",
            "stream",
            *_UNSUPPORTED_CHAT_FIELDS,
        }
    )
    if dropped:
        logger.warning(
            "github_copilot FIM prototype: dropping other request field(s) %s",
            ", ".join(dropped),
        )
    return fim


def fim_to_chat_chunk(chunk: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one FIM completion chunk into a Chat Completions chunk.

    Idempotent for chunks that already carry Chat Completions ``delta`` or
    ``message`` fields.  Text from FIM ``choices[].text`` becomes
    ``choices[].delta.content``; finish reasons pass through; no model or
    usage is invented beyond the fixed engine id (which core's stream reader
    needs to emit a stream-start event).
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
            delta["content"] = text
        out_choices.append(
            {
                "index": choice.get("index", position),
                "delta": delta,
                "finish_reason": choice.get("finish_reason"),
            }
        )
    result: dict[str, Any] = {
        "id": str(chunk.get("id") or "chatcmpl-fim"),
        "object": "chat.completion.chunk",
        "created": chunk.get("created") if _is_int(chunk.get("created")) else 0,
        "model": str(chunk.get("model") or FIM_ENGINE_MODEL),
        "choices": out_choices,
    }
    return result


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
response_body_transforms = (
    NamedTransform(fim_to_chat_chunk, "fim_to_chat_chunk()"),
)
