"""Translation between the Open Responses wire format and ChatGPT's web chat.

Two directions:

* **request** — an Open Responses body becomes the body
  ``POST /backend-api/conversation`` takes (``messages`` with
  ``author``/``content``/``metadata``; a web model slug such as
  ``gpt-5-6-instant``; an optional web ``effort`` of ``standard`` or
  ``extended``).  Instant is the web's no-thought mode: a ``*-instant`` slug,
  or any request whose reasoning effort asks for no thinking.
* **response** — the web app's SSE stream is a patch stream of message
  envelopes and ``{"p": ..., "o": "append", "v": ...}`` deltas.  It is folded
  into the Open Responses event sequence the gateway's pipeline reads
  (``response.created`` → item/part added → ``output_text.delta`` →
  closes → ``response.completed``).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any


class RequestNotSupported(ValueError):
    """The request asks for something this lane cannot carry."""


# ---------------------------------------------------------------------------
# Model slug and web effort
# ---------------------------------------------------------------------------

#: Known web model families: base slug → (instant slug, thinking slug).
#: The web picker exposes mode-specific slugs, not a mode parameter.
_FAMILIES: dict[str, tuple[str, str]] = {
    "gpt-5-6": ("gpt-5-6-instant", "gpt-5-6-thinking"),
    "gpt-5-6-sol": ("gpt-5-6-instant", "gpt-5-6-thinking"),
    "gpt-5-6-terra": ("gpt-5-6-instant", "gpt-5-6-thinking"),
    "gpt-5-6-luna": ("gpt-5-6-instant", "gpt-5-6-thinking"),
    "gpt-5-5": ("gpt-5-5-instant", "gpt-5-5-thinking"),
    "gpt-5-4": ("gpt-5-4-instant", "gpt-5-4-thinking"),
    "gpt-5": ("gpt-5-instant", "gpt-5-thinking"),
    "gpt-5-1": ("gpt-5-instant", "gpt-5-thinking"),
    "gpt-5-2": ("gpt-5-instant", "gpt-5-thinking"),
    "gpt-5-3": ("gpt-5-instant", "gpt-5-thinking"),
    "gpt-5-3-mini": ("gpt-5-instant", "gpt-5-thinking"),
    "gpt-5-mini": ("gpt-5-instant", "gpt-5-thinking"),
}

_DOTTED_VERSION = re.compile(r"^(gpt-[45])\.(\d+)(.*)$")


def normalize_model_id(model: str) -> str:
    """Map an API-style id (``gpt-5.6``) onto the web's hyphen slug.

    Only the GPT-4/5 dotted spellings are rewritten, matching what the web
    model list uses; any other slug is passed through as the operator wrote
    it (the slug copied from ``/backend-api/models`` is already right).
    """
    lower = model.strip().lower()
    match = _DOTTED_VERSION.match(lower)
    if match:
        return f"{match.group(1)}-{match.group(2)}{match.group(3)}"
    return lower


def split_mode(slug: str) -> tuple[str, str]:
    if slug.endswith("-thinking"):
        return slug[: -len("-thinking")], "thinking"
    if slug.endswith("-instant"):
        return slug[: -len("-instant")], "instant"
    return slug, ""


def normalize_effort(effort: str | None) -> str:
    """Map a Responses effort onto the web's ``instant``/``standard``/``extended``.

    An empty string means the request did not name an effort.  An unknown
    value is treated as unset (the model slug then decides), which is what
    the reference web clients do.
    """
    text = (effort or "").strip().lower()
    if not text:
        return ""
    if text in ("none", "minimal", "min", "off", "instant", "0", "false"):
        return "instant"
    if text in ("standard", "low", "medium", "default", "normal", "std"):
        return "standard"
    if text in ("extended", "high", "xhigh", "max", "deep", "ultra"):
        return "extended"
    return ""


def resolve_model_effort(model: str, effort: str | None = None) -> tuple[str, str]:
    """Return ``(web_slug, web_effort)`` for a requested model and effort.

    ``web_effort`` is ``""`` (Instant / no thinking budget), ``"standard"``
    or ``"extended"``.
    """
    slug = normalize_model_id(model)
    token = normalize_effort(effort)
    base, mode = split_mode(slug)
    instant, thinking = _FAMILIES.get(base, ("", ""))

    # An explicit mode slug wins over the client's reasoning effort: a
    # request routed to ``*-instant`` stays Instant even when the agent asks
    # for a thinking level, which is the point of choosing that model.
    if mode == "instant":
        return slug, ""
    if token == "instant":
        if instant:
            return instant, ""
        return slug, ""
    if token in ("standard", "extended"):
        if thinking:
            return thinking, token
        return slug, token
    if mode == "thinking":
        return slug, "standard"
    return slug, ""


# ---------------------------------------------------------------------------
# Request translation
# ---------------------------------------------------------------------------


def _content_text(content: Any) -> str:
    """Flatten an Open Responses content value to the text this lane carries."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        for key in ("content", "text"):
            if key in content:
                return _content_text(content[key])
        part_type = content.get("type")
        if part_type == "refusal" and isinstance(content.get("refusal"), str):
            return content["refusal"]
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                kind = part.get("type")
                if kind in ("input_text", "output_text", "text", None) and isinstance(
                    part.get("text"), str
                ):
                    parts.append(part["text"])
                elif kind == "refusal" and isinstance(part.get("refusal"), str):
                    parts.append(part["refusal"])
                elif kind in ("input_image", "image_url", "input_file", "file"):
                    parts.append(
                        "[attachment omitted: the ChatGPT web lane carries text only]"
                    )
        return "\n".join(p for p in parts if p)
    return ""


def _message(role: str, text: str) -> dict[str, Any] | None:
    if not text:
        return None
    if role in ("developer", "system"):
        role = "system"
    elif role not in ("user", "assistant", "system"):
        role = "user"
    return {
        "id": str(uuid.uuid4()),
        "author": {"role": role},
        "content": {"content_type": "text", "parts": [text]},
        "metadata": {},
    }


def _input_messages(instructions: Any, input_value: Any) -> list[dict[str, Any]]:
    """Build the web ``messages`` array from Responses ``instructions``/``input``."""
    messages: list[dict[str, Any]] = []

    def add(role: str, text: Any) -> None:
        item = _message(role, text if isinstance(text, str) else _content_text(text))
        if item is not None:
            messages.append(item)

    if isinstance(instructions, str) and instructions.strip():
        add("system", instructions)
    if isinstance(input_value, str):
        add("user", input_value)
    elif isinstance(input_value, list):
        for entry in input_value:
            if isinstance(entry, str):
                add("user", entry)
                continue
            if not isinstance(entry, dict):
                continue
            kind = entry.get("type")
            if kind == "function_call":
                add(
                    "assistant",
                    f"[tool call {entry.get('name', '')}]\n{entry.get('arguments', '')}",
                )
            elif kind == "function_call_output":
                output = entry.get("output", "")
                if not isinstance(output, str):
                    output = json.dumps(output, ensure_ascii=False)
                add("user", f"[tool output]\n{output}")
            elif kind == "custom_tool_call":
                add(
                    "assistant",
                    f"[tool call {entry.get('name', '')}]\n{entry.get('input', '')}",
                )
            elif kind == "custom_tool_call_output":
                output = entry.get("output", "")
                if not isinstance(output, str):
                    output = json.dumps(output, ensure_ascii=False)
                add("user", f"[tool output]\n{output}")
            elif kind == "reasoning":
                continue
            else:
                add(entry.get("role", "user"), entry.get("content", ""))
    return messages


def _has_tools(body: dict[str, Any]) -> bool:
    tools = body.get("tools")
    if isinstance(tools, list) and tools:
        return True
    choice = body.get("tool_choice")
    return choice not in (None, "none", "auto")


def _local_timezone() -> tuple[int, str]:
    """Return the JS-style ``(offset_minutes, zone_name)`` of this host."""
    offset_seconds = time.localtime().tm_gmtoff or 0
    offset_minutes = -int(offset_seconds // 60)
    zone = os.environ.get("TZ", "").lstrip(":")
    if not zone:
        zone = time.tzname[0] or "UTC"
    return offset_minutes, zone


def build_conversation_body(
    request_body: dict[str, Any],
    *,
    save_history: bool = False,
) -> tuple[dict[str, Any], str, str]:
    """Translate an Open Responses request body to a ChatGPT web conversation body.

    Returns:
        ``(body, web_slug, web_effort)``.

    Raises:
        RequestNotSupported: The request declares tools, names no model, or
            carries no text message.
    """
    if _has_tools(request_body):
        raise RequestNotSupported(
            "the ChatGPT web lane does not support tools; send the request "
            "without a tools array"
        )
    model = request_body.get("model")
    if not isinstance(model, str) or not model.strip():
        raise RequestNotSupported("the request names no model")

    reasoning = request_body.get("reasoning")
    effort = None
    if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str):
        effort = reasoning["effort"]
    elif isinstance(request_body.get("reasoning_effort"), str):
        effort = request_body["reasoning_effort"]

    messages = _input_messages(
        request_body.get("instructions"), request_body.get("input")
    )
    if not messages:
        raise RequestNotSupported("the request carries no text message")

    slug, web_effort = resolve_model_effort(model, effort)
    if web_effort:
        for message in reversed(messages):
            if message["author"]["role"] == "user":
                message["metadata"]["effort"] = web_effort
                break

    offset_minutes, zone = _local_timezone()
    body: dict[str, Any] = {
        "action": "next",
        "client_contextual_info": {
            "app_name": "chatgpt.com",
            "is_dark_mode": False,
            "time_since_loaded": 120,
            "page_height": 900,
            "page_width": 1200,
            "pixel_ratio": 1.5,
            "screen_height": 1080,
            "screen_width": 1920,
        },
        "conversation_origin": None,
        "enable_message_followups": True,
        "messages": messages,
        "model": slug,
        "parent_message_id": str(uuid.uuid4()),
        "history_and_training_disabled": not save_history,
        "conversation_mode": {"kind": "primary_assistant"},
        "force_paragen": False,
        "force_rate_limit": False,
        "force_use_sse": True,
        "paragen_cot_summary_display_override": "allow",
        "suggestions": [],
        "supported_encodings": ["v1"],
        "system_hints": [],
        "variant_purpose": "comparison_implicit",
        "timezone_offset_min": offset_minutes,
        "timezone": zone,
        "websocket_request_id": str(uuid.uuid4()),
    }
    if web_effort:
        body["effort"] = web_effort
    return body, slug, web_effort


# ---------------------------------------------------------------------------
# SSE reading
# ---------------------------------------------------------------------------


def parse_sse_payload(line: str) -> dict[str, Any] | None:
    """Return the JSON object on one ``data:`` line, or ``None``."""
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    payload = stripped[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        event = json.loads(payload)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def stream_message(raw: dict[str, Any]) -> dict[str, Any] | None:
    message = raw.get("message")
    if isinstance(message, dict):
        return message
    value = raw.get("v")
    if isinstance(value, dict):
        inner = value.get("message")
        if isinstance(inner, dict):
            return inner
    inner = raw.get("input_message")
    if isinstance(inner, dict):
        return inner
    return None


def _message_text(message: dict[str, Any] | None) -> str:
    if not message:
        return ""
    author = message.get("author")
    role = author.get("role") if isinstance(author, dict) else ""
    if role in ("user", "system"):
        return ""
    content = message.get("content")
    if not isinstance(content, dict):
        return ""
    content_type = str(content.get("content_type") or "").lower()
    if (
        content_type
        and ("thought" in content_type or "reasoning" in content_type)
        and "multimodal" not in content_type
    ):
        return ""
    if isinstance(content.get("text"), str) and content["text"]:
        return content["text"]
    parts = content.get("parts")
    if isinstance(parts, list):
        return "".join(part for part in parts if isinstance(part, str))
    return ""


def _patch_fragment(raw: dict[str, Any]) -> str:
    operation = str(raw.get("o") or "").strip()
    value = raw.get("v")
    if operation == "patch" and isinstance(value, list):
        pieces = []
        for item in value:
            if isinstance(item, dict):
                piece = _single_patch(item)
                if piece:
                    pieces.append(piece)
        return "".join(pieces)
    if operation == "append" and isinstance(value, str) and value:
        path = str(raw.get("p") or "")
        if path == "" or "content/parts" in path or "/parts/" in path:
            return value
    return ""


def _single_patch(patch: dict[str, Any]) -> str:
    if str(patch.get("o") or "") != "append":
        return ""
    value = patch.get("v")
    if not isinstance(value, str) or not value:
        return ""
    path = str(patch.get("p") or "")
    if path and "content/parts" not in path and "/parts/" not in path:
        return ""
    return value


def _bare_delta(raw: dict[str, Any]) -> str:
    if any(key in raw for key in ("type", "message", "input_message")):
        return ""
    value = raw.get("v")
    if not isinstance(value, str) or not value:
        return ""
    if value == "v1" and len(raw) == 1:
        return ""
    operation = str(raw.get("o") or "").strip()
    if operation not in ("", "append"):
        return ""
    path = str(raw.get("p") or "")
    if path and "content/parts" not in path and "/parts/" not in path:
        return ""
    return value


def delta_from_event(raw: dict[str, Any]) -> str:
    """Extract a text delta from one web SSE frame.

    Patch frames carry the delta directly; whole-message envelopes carry the
    text so far, which the caller turns into a suffix against what it already
    streamed.
    """
    patch = _patch_fragment(raw)
    if patch:
        return patch
    return _bare_delta(raw)


def stream_error(raw: dict[str, Any]) -> str | None:
    error = raw.get("error")
    if isinstance(error, str) and error:
        return error
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message:
            return message
        return json.dumps(error, ensure_ascii=False)
    return None


# ---------------------------------------------------------------------------
# ChatGPT web stream → Open Responses events
# ---------------------------------------------------------------------------


class WebResponsesTranslator:
    """Fold the ChatGPT web SSE stream into Open Responses events."""

    def __init__(
        self,
        model: str,
        *,
        response_id: str | None = None,
        item_id: str | None = None,
        created_at: int | None = None,
    ) -> None:
        self.model = model
        self.response_id = response_id or f"resp_{uuid.uuid4().hex}"
        self.item_id = item_id or f"msg_{uuid.uuid4().hex}"
        self.created_at = created_at if created_at is not None else int(time.time())
        self.text = ""
        self.started = False
        self.finished = False
        self.failed = False

    # -- items ----------------------------------------------------------
    def _assistant_item(self, status: str, text: str | None = None) -> dict[str, Any]:
        content = []
        if text is not None:
            content.append(
                {
                    "type": "output_text",
                    "text": text,
                    "annotations": [],
                    "logprobs": [],
                }
            )
        return {
            "id": self.item_id,
            "type": "message",
            "role": "assistant",
            "status": status,
            "content": content,
        }

    def _response(
        self, status: str, *, error: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        response: dict[str, Any] = {
            "id": self.response_id,
            "object": "response",
            "model": self.model,
            "status": status,
            "created_at": self.created_at,
            "output": [],
        }
        if status == "completed":
            response["output"] = [self._assistant_item("completed", self.text)]
        if error is not None:
            response["error"] = error
        return response

    # -- event builders -------------------------------------------------
    def start_events(self) -> list[dict[str, Any]]:
        if self.started:
            return []
        self.started = True
        return [
            {"type": "response.created", "response": self._response("in_progress")},
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": self._assistant_item("in_progress"),
            },
            {
                "type": "response.content_part.added",
                "item_id": self.item_id,
                "output_index": 0,
                "content_index": 0,
                "part": {
                    "type": "output_text",
                    "text": "",
                    "annotations": [],
                    "logprobs": [],
                },
            },
        ]

    def _delta_event(self, delta: str) -> list[dict[str, Any]]:
        if not delta:
            return []
        events = self.start_events()
        events.append(
            {
                "type": "response.output_text.delta",
                "item_id": self.item_id,
                "output_index": 0,
                "content_index": 0,
                "delta": delta,
            }
        )
        return events

    def feed(self, raw: dict[str, Any]) -> list[dict[str, Any]]:
        """Consume one web SSE frame and return any Responses events."""
        if self.finished or self.failed:
            return []
        error = stream_error(raw)
        if error is not None:
            return self.fail(error)
        delta = delta_from_event(raw)
        if delta:
            self.text += delta
            return self._delta_event(delta)
        snapshot = _message_text(stream_message(raw))
        if not snapshot:
            return []
        if snapshot.startswith(self.text):
            suffix = snapshot[len(self.text) :]
            self.text = snapshot
            return self._delta_event(suffix)
        if self.text.startswith(snapshot):
            return []
        # A snapshot that disagrees with what was streamed: start over from it.
        self.text = snapshot
        return self._delta_event(snapshot)

    def fail(self, message: str) -> list[dict[str, Any]]:
        if self.finished or self.failed:
            return []
        events = self.start_events()
        self.failed = True
        self.finished = True
        error = {"code": "server_error", "message": message}
        events.append(
            {
                "type": "error",
                "error": {"type": "server_error", "message": message},
            }
        )
        events.append(
            {
                "type": "response.failed",
                "response": self._response("failed", error=error),
            }
        )
        return events

    def finish(self) -> list[dict[str, Any]]:
        """Close the stream and return the closing Responses events."""
        if self.finished or self.failed:
            return []
        events = self.start_events()
        self.finished = True
        part = {
            "type": "output_text",
            "text": self.text,
            "annotations": [],
            "logprobs": [],
        }
        events.extend(
            [
                {
                    "type": "response.output_text.done",
                    "item_id": self.item_id,
                    "output_index": 0,
                    "content_index": 0,
                    "text": self.text,
                },
                {
                    "type": "response.content_part.done",
                    "item_id": self.item_id,
                    "output_index": 0,
                    "content_index": 0,
                    "part": part,
                },
                {
                    "type": "response.output_item.done",
                    "output_index": 0,
                    "item": self._assistant_item("completed", self.text),
                },
                {
                    "type": "response.completed",
                    "response": self._response("completed"),
                },
            ]
        )
        return events
