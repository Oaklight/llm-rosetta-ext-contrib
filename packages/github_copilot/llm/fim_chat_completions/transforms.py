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
  ``response_format`` have no FIM equivalent.  They are removed and the drop
  is logged (field names only, never content); the response can never carry
  native ``tool_calls`` and always finishes as plain text (``stop``/``length``).
* The upstream engine is fixed by the path (``gpt-41-copilot``); the request
  ``model`` is not forwarded and the response model is the engine id.
* The FIM response carries no usage; no token counts are invented.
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


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def chat_to_fim(body: dict[str, Any]) -> dict[str, Any]:
    """Rewrite a Chat Completions request body into the FIM proxy body."""
    if "prompt" in body and "messages" not in body:
        return body  # already FIM-shaped (idempotent)

    unsupported = [key for key in _UNSUPPORTED_CHAT_FIELDS if key in body]
    if unsupported:
        logger.warning(
            "github_copilot FIM prototype: dropping unsupported Chat Completions "
            "field(s) %s; there is no native tool_calls, role isolation or usage",
            ", ".join(unsupported),
        )

    fim: dict[str, Any] = {
        "prompt": serialize_messages(body.get("messages")),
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
