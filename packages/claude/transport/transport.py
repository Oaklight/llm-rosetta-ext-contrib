"""The ``claude_cli`` transport: the official Claude Code CLI as a model client.

The lane has no URL and no gateway credential.  It runs ``claude`` in its
non-interactive stream-json mode, hands it the conversation as NDJSON frames
on stdin, and reads the CLI's own events on stdout.  The CLI builds and signs
the upstream request itself, so the account stays in the CLI's login store.

Wire direction:

* **in** — a target-format ``messages`` body.  :func:`build_frames` turns its
  system prompt and message list into the frames the CLI accepts.
* **out** — ``messages`` SSE events.  With ``--include-partial-messages`` the
  CLI emits the raw Anthropic stream events, so ``stream_event.event`` is
  forwarded as it is; a CLI that emits only whole ``assistant`` messages is
  synthesised into the same event sequence.

The CLI's own tool set is disabled (``--tools ""``) and its session
persistence is off: the gateway owns the conversation, and a request must not
leave state behind.

Every turn's child points ``ANTHROPIC_BASE_URL`` at a per-turn loopback relay
(:mod:`~.claude_cli_relay`).  The relay forwards the CLI's single upstream
request with the CLI's own headers, refuses the CLI's recovery attempts, and
keeps the upstream status and rate-limit headers for the gateway.

The account's model list is read through the same door, without a model turn:
a catalogue-mode turn lets the CLI build and sign its request, the relay
answers it locally and borrows its headers for ``GET /v1/models``.  The
listing follows the endpoint's cursor, and the CLI is stopped as soon as the
read settles.

The host's ``max_tokens``, ``thinking``, ``output_config.effort`` and
``context_management`` are forwarded instead of being replaced by the CLI's
defaults: they travel in the CLI's ``CLAUDE_CODE_EXTRA_BODY``,
``CLAUDE_CODE_MAX_OUTPUT_TOKENS`` and ``--effort``, the same door Hermes'
DirectSDK lane uses.  A request that sets none keeps the CLI's own choices.

The CLI is kept a model client, not an agent: its tool set is off, its auto
memory, CLAUDE.md, file-mention, token-reminder and compaction context is
suppressed, and the per-turn annotation messages it appends are dropped at the
relay.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import tempfile
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from llm_rosetta.contracts.transport import (
    TransportProvider,
    UpstreamConnectionError,
    UpstreamResponse,
    UpstreamStream,
    UpstreamTimeoutError,
    UpstreamTransport,
)

from ._compat import LaneSaturatedError, current_lane_request_context
from .admission import TimingStats, _Admission, _Permit
from .resources import ResourceController, process_start_ticks
from .relay import Relay, RelayError


class CliProvider(TransportProvider, Protocol):
    """The provider fields a direct-CLI lane reads.

    The lane's own settings arrive in ``transport_options``; :func:`parse_options`
    validates them.
    """


class ClaudeOptionsError(ValueError):
    """A ``transport_options`` value the ``claude_cli`` lane cannot use."""


@dataclass(frozen=True)
class ClaudeOptions:
    """The validated ``transport_options`` of one ``claude_cli`` lane.

    Attributes:
        argv: The command to start, or ``None`` for :data:`DEFAULT_ARGV`.
        args: Extra arguments appended after the transport's own flags.
        env: Environment overrides layered over the gateway's own.
        env_unset: Names removed from the inherited environment first.
        upstream: Where the relay forwards, or ``None`` for Anthropic's API.
        elastic: Whether local CPU and memory signals set a shared process
            target.  ``False`` restores fixed-cap admission.
        processes: Optional hard process cap for this provider.  ``None``
            leaves only the shared target; a number always wins as a hard cap.
        max_pending: How many turns may wait for a process slot on this
            provider.  ``0`` refuses immediately when every slot is busy.
            The default is deliberately small: a long queue is the latency
            regression this bound exists to prevent.  A deployment with a
            measured need may raise it.
        global_max_pending: Hard ceiling on waiting turns across every
            provider this transport serves; ``0`` leaves only the
            per-provider bounds.  The default is a hard ceiling too, so a
            transport with several providers cannot multiply its queue.
        global_processes: Hard cap on CLI processes across every provider
            this transport serves.  The strictest positive value configured
            on any provider wins; ``0`` leaves only the per-provider cap.
        queue_timeout: Optional fixed seconds a turn may wait for a slot.
            ``None`` uses the host deadline, cancellation and disconnect instead.
        fallbacks: Model ids the API may answer from when the requested model
            refuses (Anthropic's server-side fallback).  Empty leaves the
            request as the CLI built it.
        system_prompt: Where the host's system prompt goes.  ``default_system``
            keeps the CLI's own prompt and appends the host's to it;
            ``system_reminder`` keeps the CLI's prompt and puts the host's text
            in the first user turn as a ``<system-reminder>`` block.  The CLI's
            stdin has no system role, so neither mode replays one.
    """

    argv: tuple[str, ...] | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    env_unset: tuple[str, ...] = ()
    upstream: str | None = None
    elastic: bool = True
    processes: int | None = None
    max_pending: int = 8
    global_max_pending: int = 64
    global_processes: int = 0
    queue_timeout: float | None = None
    fallbacks: tuple[str, ...] = ()
    system_prompt: str = "system_reminder"


#: Where a lane puts the host's system prompt.
_SYSTEM_PROMPT_MODES = frozenset({"default_system", "system_reminder"})


def parse_options(provider_info: TransportProvider) -> ClaudeOptions:
    """Validate a lane's ``transport_options`` and return them typed.

    Args:
        provider_info: The lane's resolved provider config.

    Returns:
        The validated options; defaults when the lane declares none.

    Raises:
        ClaudeOptionsError: The options are not an object, or a value has the
            wrong shape.
    """
    name = provider_info.config_name
    raw = provider_info.transport_options
    if not isinstance(raw, Mapping):
        raise ClaudeOptionsError(
            f"Provider '{name}': transport_options must be an object, got {raw!r}"
        )
    known = {
        "argv",
        "args",
        "env",
        "env_unset",
        "upstream",
        "elastic",
        "processes",
        "max_pending",
        "global_max_pending",
        "global_processes",
        "queue_timeout",
        "fallbacks",
        "system_prompt",
    }
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ClaudeOptionsError(
            f"Provider '{name}': unknown claude_cli transport option(s) "
            f"{', '.join(map(str, unknown))}; known: {', '.join(sorted(known))}"
        )

    argv = raw.get("argv")
    if argv is not None and (
        not isinstance(argv, (list, tuple))
        or not argv
        or not all(isinstance(part, str) and part for part in argv)
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': argv must be a non-empty list of non-empty "
            f"strings, got {argv!r}"
        )

    args = raw.get("args")
    if args is not None and (
        not isinstance(args, (list, tuple))
        or not all(isinstance(part, str) for part in args)
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': args must be a list of strings, got {args!r}"
        )

    env = raw.get("env")
    if env is not None:
        if not isinstance(env, Mapping):
            raise ClaudeOptionsError(
                f"Provider '{name}': env must be a mapping of environment "
                f"names to strings, got {env!r}"
            )
        for key, value in env.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ClaudeOptionsError(
                    f"Provider '{name}': env must map strings to strings; "
                    f"{key!r} has value {value!r}"
                )

    unset = raw.get("env_unset")
    if unset is not None and (
        not isinstance(unset, (list, tuple))
        or not all(isinstance(part, str) and part for part in unset)
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': env_unset must be a list of non-empty "
            f"strings, got {unset!r}"
        )

    upstream = raw.get("upstream")
    if upstream is not None and (not isinstance(upstream, str) or not upstream.strip()):
        raise ClaudeOptionsError(
            f"Provider '{name}': upstream must be a non-empty string, got {upstream!r}"
        )

    elastic = raw.get("elastic", True)
    if not isinstance(elastic, bool):
        raise ClaudeOptionsError(
            f"Provider '{name}': elastic must be a boolean, got {elastic!r}"
        )

    processes = raw.get("processes")
    if processes is not None and (
        not isinstance(processes, int) or isinstance(processes, bool) or processes < 1
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': processes must be an integer >= 1 or null, "
            f"got {processes!r}"
        )

    max_pending = raw.get("max_pending", 8)
    if (
        not isinstance(max_pending, int)
        or isinstance(max_pending, bool)
        or max_pending < 0
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': max_pending must be an integer >= 0, "
            f"got {max_pending!r}"
        )

    global_max_pending = raw.get("global_max_pending", 64)
    if (
        not isinstance(global_max_pending, int)
        or isinstance(global_max_pending, bool)
        or global_max_pending < 0
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': global_max_pending must be an integer >= 0, "
            f"got {global_max_pending!r}"
        )

    global_processes = raw.get("global_processes", 0)
    if (
        not isinstance(global_processes, int)
        or isinstance(global_processes, bool)
        or global_processes < 0
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': global_processes must be an integer >= 0, "
            f"got {global_processes!r}"
        )

    queue_timeout = raw.get("queue_timeout")
    if queue_timeout is not None and (
        not isinstance(queue_timeout, (int, float))
        or isinstance(queue_timeout, bool)
        or queue_timeout <= 0
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': queue_timeout must be a number > 0 or null, "
            f"got {queue_timeout!r}"
        )

    fallbacks = raw.get("fallbacks")
    if fallbacks is not None and (
        not isinstance(fallbacks, (list, tuple))
        or not all(isinstance(model, str) and model.strip() for model in fallbacks)
    ):
        raise ClaudeOptionsError(
            f"Provider '{name}': fallbacks must be a list of non-empty model "
            f"ids, got {fallbacks!r}"
        )

    system_prompt = raw.get("system_prompt", "system_reminder")
    if not isinstance(system_prompt, str) or system_prompt not in _SYSTEM_PROMPT_MODES:
        raise ClaudeOptionsError(
            f"Provider '{name}': system_prompt must be one of "
            f"{', '.join(sorted(_SYSTEM_PROMPT_MODES))}, got {system_prompt!r}"
        )

    return ClaudeOptions(
        argv=tuple(argv) if argv else None,
        args=tuple(args or ()),
        env=dict(env or {}),
        env_unset=tuple(unset or ()),
        upstream=upstream,
        elastic=elastic,
        processes=processes,
        max_pending=max_pending,
        global_max_pending=global_max_pending,
        global_processes=global_processes,
        queue_timeout=float(queue_timeout) if queue_timeout is not None else None,
        fallbacks=tuple(fallbacks or ()),
        system_prompt=system_prompt,
    )


def _env_int(name: str, default: int) -> int:
    """A non-negative integer from the environment, or *default*."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _env_float(name: str, default: float | None) -> float | None:
    """A positive number from the environment, or *default*."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


#: The command a shim that declares none gets.
DEFAULT_ARGV: tuple[str, ...] = ("claude",)

#: How long the CLI may stay silent before the turn is failed.  The gateway's
#: own read timeout wins when the factory passes one.
DEFAULT_TIMEOUT = 300.0

#: stdout line limit.  A single ``assistant`` event can carry a whole tool
#: input; the default 64 KiB stream limit is too small for a large schema.
_STREAM_LIMIT = 8 * 1024 * 1024

#: Seconds to let the CLI report a refusal in its own words before the turn is
#: ended.  The CLI retries a refused call on its own schedule, and this lane
#: admits one upstream request, so waiting for it to give up holds the process
#: slot for minutes and changes nothing.
_REFUSAL_GRACE = 2.0

#: Namespace for the stable per-conversation session id.  A fixed UUID keeps
#: the id reproducible across processes.
_SESSION_NAMESPACE = uuid.UUID("6f5e2b1c-2f38-4c1e-9f2a-7c6d1e9a4b30")

#: Events whose payload is the raw Anthropic stream event.
_STREAM_EVENT = "stream_event"

#: Stop reason when the CLI reports none.
_DEFAULT_STOP_REASON = "end_turn"

#: Environment the transport needs whatever the shim declares.  A shim's own
#: ``env`` value wins, because these are defaults.
_FIXED_ENV: dict[str, str] = {
    # Native's session-title request is its own upstream call, and it races
    # the turn for the relay's one admitted request.  The gateway names the
    # turn itself, so the title call is not wanted.
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
    # The gateway owns the conversation and the system prompt.  Native's
    # memory and CLAUDE.md files would otherwise be injected into the replayed
    # prefix, changing it between turns and reading host notes as user text.
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    # The gateway owns the context.  Native's @path expansion injects a file
    # as a synthetic tool result without a gateway tool call or approval, and
    # its token reminder and compaction rewrite the replayed prefix.
    "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
    "CLAUDE_CODE_TOTAL_TOKENS_REMINDER": "off",
    "DISABLE_AUTO_COMPACT": "1",
    "DISABLE_COMPACT": "1",
    # The relay admits one upstream request per turn.  A retry can never
    # succeed, and native's own backoff would hold the process slot.
    "CLAUDE_CODE_MAX_RETRIES": "0",
    # Native can switch models on its own when the API refuses a request
    # (a policy flag).  The lane answers one model: a silent switch would
    # return a different model's answer under the host's model id, and the
    # refusal's own stop details are what the client should see.  Native's
    # fallback map covers the cyber, bio and frontier_llm flags only;
    # reasoning_extraction is not in it, so this switch changes nothing
    # there (measured against 2.1.299's embedded source).  A shim that
    # wants the switch sets the option to "0".
    "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",
    # The lane carries no skills and disables slash commands.  Native's
    # bundled and policy skills would otherwise add instructions to the
    # replayed prefix.
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_DISABLE_POLICY_SKILLS": "1",
    # Tools reach the model through the relay rewrite, not native's tool
    # search, which would add its own inventory to the request.
    "ENABLE_TOOL_SEARCH": "false",
}

#: Optional traffic disabled for inference turns only.  Catalogue turns use
#: the same CLI and auth profile but must retain discovery/update behavior.
_INFERENCE_ENV: dict[str, str] = {
    "DISABLE_TELEMETRY": "1",
    "DISABLE_AUTOUPDATER": "1",
}

#: Names whose inherited value would override the request's own parameters.
#: They are removed before a shim's ``env`` is applied, so an explicit shim
#: value still wins, but a value inherited from the gateway process does not.
_SCRUBBED_ENV: tuple[str, ...] = (
    "CLAUDE_CODE_EXTRA_BODY",
    "CLAUDE_CODE_EFFORT_LEVEL",
)

#: The host body fields forwarded through the CLI's extra body.  ``tools`` and
#: ``system`` have their own doors (the relay rewrite and the prompt file).
_EXTRA_BODY_FIELDS: tuple[str, ...] = (
    "max_tokens",
    "thinking",
    "output_config",
    "context_management",
)


def _system_text(system: Any) -> str:
    """Flatten a Messages ``system`` value to the text the CLI takes.

    Args:
        system: A string, a list of content blocks, or ``None``.

    Returns:
        The joined text of every ``text`` block, or an empty string.

    Raises:
        UpstreamConnectionError: The value is neither a string nor a list.
    """
    if system is None:
        return ""
    if isinstance(system, str):
        return system
    if not isinstance(system, list):
        raise UpstreamConnectionError(
            "claude_cli: system must be a string or a list of content blocks"
        )
    parts = [
        str(block.get("text") or "")
        for block in system
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n\n".join(part for part in parts if part)


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    """Normalise one message's content to a list of blocks.

    Args:
        content: A string, a list of blocks, or ``None``.

    Returns:
        The message's blocks.

    Raises:
        UpstreamConnectionError: The value is neither a string nor a list.
    """
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        raise UpstreamConnectionError(
            "claude_cli: message content must be a string or a list of blocks"
        )
    return [dict(block) for block in content if isinstance(block, dict)]


#: The envelope the IR hoist transform wraps a mid-conversation system
#: message's text in.  Kept identical so one message reads the same whether a
#: gateway converter or this lane moved it into a user turn.
_SYSTEM_OPEN = "<system>"
_SYSTEM_CLOSE = "</system>"


def _system_envelope(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wrap a mid-conversation system message's text in ``<system>`` tags.

    The CLI's stream-json input has no system role, while the Messages API
    keeps one inline on current models, and a same-format request reaches this
    lane verbatim.  The turn is therefore replayed as a user message carrying
    the same envelope the IR hoist transform writes, so its position and text
    survive and the model sees the marker it would see on a direct call.

    Args:
        blocks: The message's content blocks (copies; mutated freely).

    Returns:
        The blocks with the envelope on the first and last text block, or
        sentinel text blocks around content that has none.
    """
    text_indices = [
        index
        for index, block in enumerate(blocks)
        if isinstance(block.get("text"), str)
    ]
    if not text_indices:
        return [
            {"type": "text", "text": _SYSTEM_OPEN},
            *blocks,
            {"type": "text", "text": _SYSTEM_CLOSE},
        ]
    first, last = text_indices[0], text_indices[-1]
    blocks[first]["text"] = f"{_SYSTEM_OPEN}\n{blocks[first]['text']}"
    blocks[last]["text"] = f"{blocks[last]['text']}\n{_SYSTEM_CLOSE}"
    return blocks


class InvalidRequestError(UpstreamConnectionError):
    """The host's request cannot be replayed through the CLI.

    The fault is the request's, not the upstream's: the lane answers it as
    ``400 invalid_request_error``, the status the Messages API gives a
    malformed body, instead of a ``502`` that looks like an outage.
    """


def _invalid_request_payload(message: str) -> dict[str, Any]:
    """The Messages error envelope for a request the lane refuses."""
    return {
        "type": "error",
        "error": {"type": "invalid_request_error", "message": message},
    }


def build_frames(body: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Turn a Messages body into the CLI's system prompt and stdin frames.

    The CLI replays the conversation itself: every frame but the last is sent
    with ``shouldQuery: false`` so the CLI ingests it without answering, and
    the last user frame is the turn.  Preserving the original roles and
    ``tool_use`` / ``tool_result`` ids is what lets the CLI keep its history
    consistent across turns.

    Consecutive user turns are merged into one frame here.  The CLI merges
    them itself, but only after it has appended its per-turn annotation, so
    the second turn's cache marker and the relay's history check would see a
    shape the host never sent.  Merging before the CLI keeps one annotation
    per turn and lets the relay move the breakpoint onto the last block.

    A mid-conversation system message is replayed as a user turn carrying the
    IR hoist transform's ``<system>`` envelope: the CLI's stdin input cannot
    replay a system role, but the message must keep its place in the
    conversation.

    Args:
        body: The target-format request body.

    Returns:
        The system prompt text (``""`` when the request carries none) and the
        frames to write, oldest first.

    Raises:
        InvalidRequestError: A role the CLI cannot replay, or a
            conversation that does not end with a non-empty user message
            (assistant prefill is not supported by the CLI).
    """
    system = _system_text(body.get("system"))
    frames: list[dict[str, Any]] = []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "system":
            blocks = _content_blocks(message.get("content"))
            if not blocks:
                continue
            blocks = _system_envelope(blocks)
            role = "user"
        elif role in ("user", "assistant"):
            blocks = _content_blocks(message.get("content"))
        else:
            raise InvalidRequestError(
                f"claude_cli: unsupported message role {role!r}; only user, "
                "assistant and system can be replayed"
            )
        if not blocks:
            continue
        if role == "user" and frames and frames[-1]["type"] == "user":
            frames[-1]["message"]["content"].extend(blocks)
            continue
        frames.append({"type": role, "message": {"role": role, "content": blocks}})
    if not frames or frames[-1]["type"] != "user":
        raise InvalidRequestError(
            "claude_cli: the conversation must end with a non-empty user "
            "message; assistant prefill is unsupported"
        )
    for frame in frames[:-1]:
        frame["shouldQuery"] = False
    return system, frames


def conversation_session_id(system: str, frames: list[dict[str, Any]]) -> str:
    """The CLI session id for this conversation.

    The CLI names a per-session scratch directory in the request it builds,
    so a fresh id per request would move the prompt-cache prefix every turn.
    The id is derived from what the conversation starts with, which is stable
    for the life of a conversation.

    Args:
        system: The system prompt text.
        frames: The frames the turn sends.

    Returns:
        A UUID-shaped session id.
    """
    seed = json.dumps(
        {"system": system, "first": frames[0] if frames else None},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return str(uuid.uuid5(_SESSION_NAMESPACE, seed))


#: The cache marker the Messages API accepts on a content block.
_BREAKPOINT: dict[str, str] = {"type": "ephemeral"}

#: Block kinds a cache breakpoint may sit on.
_BREAKPOINT_KINDS = frozenset({"text", "tool_use", "tool_result", "image"})

#: The API's limit on cache breakpoints in one request.
_MAX_BREAKPOINTS = 4


def _content_blocks_of(value: Any) -> list[dict[str, Any]]:
    """The block list of a message value, or an empty list."""
    content = value.get("content") if isinstance(value, dict) else None
    return content if isinstance(content, list) else []


def _plain_block(block: Any) -> Any:
    """A block without its cache marker, for a shape comparison."""
    if not isinstance(block, dict):
        return block
    return {key: value for key, value in block.items() if key != "cache_control"}


def _breakpoint_blocks(body: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every block of *body* that carries a cache breakpoint, in request order.

    Args:
        body: A Messages request body.

    Returns:
        ``(where, block)`` pairs, ``where`` being ``"system"`` or ``"messages"``.
    """
    found: list[tuple[str, dict[str, Any]]] = []
    for block in body.get("system") or []:
        if isinstance(block, dict) and block.get("cache_control"):
            found.append(("system", block))
    for message in body.get("messages") or []:
        for block in _content_blocks_of(message):
            if isinstance(block, dict) and block.get("cache_control"):
                found.append(("messages", block))
    return found


def _trim_breakpoints(body: dict[str, Any], keep: dict[str, Any] | None = None) -> None:
    """Drop the oldest markers until *keep* plus the rest fit the API's limit.

    Args:
        body: The request body whose markers are counted.
        keep: A block whose marker must survive, or ``None`` when room is
            being made for a marker not yet added.
    """
    markers = [
        (where, block) for where, block in _breakpoint_blocks(body) if block is not keep
    ]
    excess = len(markers) + 1 - _MAX_BREAKPOINTS
    if excess <= 0:
        return
    # Message-level markers go first, then the CLI's own system markers,
    # oldest first.
    ordered = [block for where, block in markers if where == "messages"]
    ordered += [block for where, block in markers if where != "messages"]
    for block in ordered[:excess]:
        block.pop("cache_control", None)


def _relocate_breakpoint(body: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """Move the newest cache breakpoint onto the turn's last block.

    The CLI puts its own breakpoint on the annotation message it appends, and
    that message is dropped.  Without a breakpoint at the end of the
    conversation the newest turn is never written to the cache, so every later
    turn re-reads the growing tail at full price.

    A marker already on the last block is kept.  Either way the request must
    not leave with more than the API's limit: the CLI spends a marker on the
    annotation message, and a longer conversation can already carry several.

    Args:
        body: The request body being built.
        messages: The conversation that will be sent.
    """
    content = _content_blocks_of(messages[-1]) if messages else []
    if not content:
        return
    block = content[-1]
    if not isinstance(block, dict):
        return
    if block.get("cache_control"):
        _trim_breakpoints(body, keep=block)
        return
    if block.get("type") not in _BREAKPOINT_KINDS:
        return
    _trim_breakpoints(body)
    block["cache_control"] = dict(_BREAKPOINT)


def _drop_plain_prefix(message: dict[str, Any], queried: list[Any] | None) -> None:
    """Drop a plain-text prefix before *queried* in one user message.

    The prefix must be made only of text blocks, and the host's frame must be
    found exactly once at the tail.  An ordinary user message that happens to
    contain reminder text therefore keeps it.

    Args:
        message: One user message of the CLI's body.
        queried: The host's blocks for that message, or ``None``.
    """
    if not queried or not any(
        isinstance(block, dict) and block.get("type") != "tool_result"
        for block in queried
    ):
        return
    blocks = message.get("content")
    if not isinstance(blocks, list) or len(blocks) <= len(queried):
        return
    frame = [_plain_block(block) for block in queried]
    hits = [
        index
        for index in range(len(blocks) - len(frame) + 1)
        if [_plain_block(block) for block in blocks[index : index + len(frame)]]
        == frame
    ]
    if len(hits) != 1 or hits[0] == 0:
        return
    start = hits[0]
    prefix = blocks[:start]
    if not all(
        isinstance(block, dict)
        and block.get("type") == "text"
        and set(block) <= {"type", "text", "cache_control"}
        for block in prefix
    ):
        return
    mark = next(
        (block["cache_control"] for block in prefix if "cache_control" in block),
        None,
    )
    del blocks[:start]
    if mark is not None and blocks:
        blocks[0].setdefault("cache_control", mark)


def _drop_prepended_context(
    messages: list[dict[str, Any]],
    first: list[Any] | None,
    queried: list[Any] | None,
) -> None:
    """Drop native's reminders before the first and newest user frames.

    A fresh CLI process ingests the whole replayed history for every request,
    so native puts its per-request context (working directory, model name and
    knowledge cutoff, today's date) at the start of the **first** user frame
    each time; it can also prepend reminders to the newest frame.  Both
    prefixes are dropped when the host's corresponding frame can be located
    exactly once.  The text changes between turns and describes a directory
    the client never named, so it is not part of the conversation.

    Tool-result-only steps are not touched: native omits its reminders there,
    so any prefix is host content.

    Args:
        messages: The CLI's messages, with its ``role: "system"`` annotations
            already removed.
        first: The blocks of the first user frame, or ``None``.
        queried: The blocks of the frame this turn asked, or ``None``.
    """
    user_messages = [message for message in messages if message.get("role") == "user"]
    if not user_messages:
        return
    if user_messages[-1] is user_messages[0]:
        _drop_plain_prefix(user_messages[0], queried or first)
        return
    _drop_plain_prefix(user_messages[0], first)
    _drop_plain_prefix(user_messages[-1], queried)


def make_restorer(
    host_body: dict[str, Any],
    *,
    expected: int | None = None,
    first: list[Any] | None = None,
    queried: list[Any] | None = None,
    system_reminder: str = "",
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build the rewrite that puts the host's conversation and tools back.

    The CLI appends a ``role: "system"`` annotation message after every user
    message it replays: an environment reminder that names its own working
    directory, a date line, context reminders.  Those blocks sit inside the
    conversation prefix and differ between turns, so the upstream can never
    reuse the cached prefix, and they describe a directory the client never
    asked about.  They are the CLI's bookkeeping, not part of the conversation,
    so they are dropped before the request leaves the relay, and the cache
    breakpoint the CLI put on them is moved to the end of the turn.

    The CLI runs with its own tool set off, so it sends no ``tools`` array and
    the model cannot call a client tool — a request that supplies one degrades
    to prose.  The client's definitions are therefore copied onto the CLI's
    body here; the CLI then reports the model's ``tool_use`` block unchanged,
    and the next request's history carries the result back.  Measured on CLI
    2.1.299: the injected definition produced a ``tool_use`` with the model's
    input, while the same request without it produced text.

    Native also prepends its own per-request context (the working directory,
    model and date reminders) to the first user frame of every fresh replay,
    and can prepend reminders to the newest frame.  Either prefix is dropped
    when the host's corresponding frame can be located exactly once at the
    tail and everything before it is plain text.

    The count it compares is the number of frames this lane sent, not the
    host's message count: :func:`build_frames` merges consecutive user turns,
    and that merged conversation is the shape the host asked for, not a
    reshape.  The rewrite fails open on a reshaped history: a conversation
    whose message count does not come back as it was sent keeps the messages
    the CLI produced, which costs the cached prefix but never the answer.
    Two parts are not optional even then: the CLI's ``role: "system"``
    annotations are always dropped (its stdin replay cannot carry a system
    role either, so every one in its body is its own bookkeeping, and their
    one-hour breakpoint may not follow the host's five-minute one), and the
    breakpoint budget is always enforced.  Tool
    injection is independent of that check — a reshaped history is still a
    turn whose tools must reach the model.

    Native also drops an assistant turn's ``thinking`` blocks from the
    replayed history (measured on 2.1.299: the stdin frame keeps the text and
    ``tool_use`` blocks, the ``thinking`` block is gone).  The host's blocks
    carry the signature the API issued, so they are put back in front of the
    assistant content they belong to — a signature-less block would be
    refused with ``400 thinking.signature`` and stays in metadata.

    Args:
        host_body: The target-format body the gateway received.
        expected: The number of messages this lane sent to the CLI, after
            :func:`build_frames` merged consecutive user turns.  Defaults to
            the host's own message count.
        first: The blocks of the first user frame, used to find and drop the
            context native puts at the start of a fresh replay.
        queried: The blocks of the turn's frame, used to find and drop the
            CLI's prepended context.  ``None`` leaves the prefix alone.
        system_reminder: The host's system text to prepend to the first user
            turn as a ``<system-reminder>`` block, or ``""`` to leave the
            turn alone.  This is the lane's system door: the CLI's stdin has
            no system role, and a mid-conversation one is not replayed.

    Returns:
        A function from the CLI's parsed request body to the body to forward.
    """
    if expected is None:
        expected = sum(
            1
            for message in host_body.get("messages") or []
            if isinstance(message, dict)
        )
    host_tools = host_body.get("tools")
    host_choice = host_body.get("tool_choice")

    def restore(cli_body: dict[str, Any]) -> dict[str, Any]:
        messages = [
            message
            for message in cli_body.get("messages") or []
            if isinstance(message, dict)
        ]
        kept = [message for message in messages if message.get("role") != "system"]
        body = {**cli_body, "messages": kept} if kept else cli_body
        _drop_prepended_context(kept, first, queried)
        if len(kept) == expected:
            _relocate_breakpoint(body, kept)
        else:
            # The CLI merged replayed turns (two consecutive user messages),
            # so the history is not the one the host sent and the marker
            # cannot be relocated.  The CLI's own role=system annotation must
            # still not reach the API — it carries a one-hour breakpoint after
            # the host's five-minute one, which the API refuses — and the body
            # must stay within the four-breakpoint limit.
            _trim_breakpoints(body)
        body = _restore_thinking(body, host_body)
        if isinstance(host_tools, list) and host_tools:
            body = {**body, "tools": _without_cache_control(host_tools)}
            if host_choice is not None:
                body["tool_choice"] = host_choice
        if system_reminder:
            body = _with_system_reminder(body, system_reminder)
        return body

    return restore


def _signed_thinking(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The assistant turn's thinking blocks the API will accept on replay.

    A ``thinking`` block needs the signature the API issued; a
    ``redacted_thinking`` block carries opaque ``data`` instead.  A block
    from a signature-less source has neither and is left out.

    Args:
        message: One assistant message from the host body.

    Returns:
        The blocks to put back, in their original order.
    """
    content = message.get("content")
    if not isinstance(content, list):
        return []
    kept: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if (
            block.get("type") == "thinking"
            and block.get("signature")
            or block.get("type") == "redacted_thinking"
            and block.get("data")
        ):
            kept.append(block)
    return kept


def _restore_thinking(
    body: dict[str, Any], host_body: dict[str, Any]
) -> dict[str, Any]:
    """Put the host's signed thinking blocks back on the assistant turns.

    The CLI replays an assistant turn's text and ``tool_use`` blocks but not
    its ``thinking`` block.  The host's history still has it, with the
    signature the API issued, so the message the model sees keeps the
    reasoning the conversation was built on.  Assistants are paired in
    order, which is how the replay preserves them; a turn that already
    carries thinking is left alone.

    Args:
        body: The forwarded body, after the conversation was restored.
        host_body: The target-format body the gateway received.

    Returns:
        The body with the host's thinking blocks, or *body* unchanged.
    """
    host_assistants = [
        message
        for message in host_body.get("messages") or []
        if isinstance(message, dict) and message.get("role") == "assistant"
    ]
    messages = body.get("messages")
    if not host_assistants or not isinstance(messages, list):
        return body
    position = 0
    updated: list[Any] = []
    changed = False
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            updated.append(message)
            continue
        if position >= len(host_assistants):
            updated.append(message)
            continue
        blocks = _signed_thinking(host_assistants[position])
        position += 1
        content = message.get("content")
        if not blocks or not isinstance(content, list):
            updated.append(message)
            continue
        kinds = {block.get("type") for block in content if isinstance(block, dict)}
        if "thinking" in kinds or "redacted_thinking" in kinds:
            updated.append(message)
            continue
        updated.append({**message, "content": [*blocks, *content]})
        changed = True
    if not changed:
        return body
    return {**body, "messages": updated}


def _with_system_reminder(body: dict[str, Any], reminder: str) -> dict[str, Any]:
    """Prepend the host's system text to the first user turn as a reminder.

    The CLI's stdin has no system role, and this lane's history cannot replay
    a mid-conversation one.  A ``<system-reminder>`` text block is the shape
    the CLI itself uses for its context, and the API accepts it as user
    content; it goes before the user's own text so the instruction precedes
    the turn it applies to.

    Args:
        body: The forwarded body, after the conversation was restored.
        reminder: The host's system text.

    Returns:
        The body with the reminder block, or *body* unchanged when it has no
        user turn.
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        elif isinstance(content, list):
            content = list(content)
        else:
            content = []
        content.insert(
            0,
            {
                "type": "text",
                "text": f"<system-reminder>\n{reminder}\n</system-reminder>",
            },
        )
        updated = dict(message)
        updated["content"] = content
        return {
            **body,
            "messages": [
                *messages[:index],
                updated,
                *messages[index + 1 :],
            ],
        }
    return body


def _without_cache_control(tools: list[Any]) -> list[Any]:
    """The client's tool definitions with their cache breakpoints removed.

    A tool-level ``cache_control`` is a breakpoint in the *host's* body.  The
    CLI puts its own breakpoint on ``system`` with a one-hour TTL, and the API
    refuses a one-hour block that comes after a five-minute one, in the order
    tools, system, messages.  Measured on 2.1.299: forwarding an ephemeral
    tool marker made every tool request fail with
    ``system.1.cache_control.ttl`` and HTTP 400.  The restorer already places
    the lane's breakpoint on the turn's last block, so the host's marker on a
    definition adds nothing here.
    """
    cleaned: list[Any] = []
    for tool in tools:
        if isinstance(tool, dict) and "cache_control" in tool:
            tool = {key: value for key, value in tool.items() if key != "cache_control"}
        cleaned.append(tool)
    return cleaned


def _native_body_extras(body: dict[str, Any]) -> dict[str, Any]:
    """The host request fields the CLI accepts through its extra body.

    The host's own ``messages`` and ``system`` have separate doors: the replay
    frames, and — for the system text — the lane's ``system_prompt`` mode,
    which either appends it after the CLI's prompt or rides the first user
    turn as a ``<system-reminder>``.  Tools travel on the relay rewrite.
    What remains is the generation contract — the output budget, the thinking
    block shape, the effort level and the context-management edits — which the
    CLI would otherwise replace with its own defaults.

    Args:
        body: The target-format request body.

    Returns:
        A JSON-serialisable mapping for ``CLAUDE_CODE_EXTRA_BODY``; empty when
        the host set none of the fields.
    """
    return {key: body[key] for key in _EXTRA_BODY_FIELDS if key in body}


def _request_effort(extras: dict[str, Any]) -> str | None:
    """The host's ``output_config.effort``, when it names one."""
    output_config = extras.get("output_config")
    if not isinstance(output_config, dict):
        return None
    effort = output_config.get("effort")
    return effort if isinstance(effort, str) and effort else None


def _max_output_tokens(extras: dict[str, Any]) -> int | None:
    """The host's positive ``max_tokens``, or ``None`` for the CLI's default."""
    value = extras.get("max_tokens")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _spawn_argv(
    options: ClaudeOptions,
    session_id: str,
    system_path: str | None,
    model: str,
    settings_path: str,
    effort: str | None = None,
) -> list[str]:
    """The CLI argv for one turn.

    Args:
        options: The lane's validated options.
        session_id: The conversation's CLI session id.
        system_path: File to append to the CLI's own system prompt with
            ``--append-system-prompt-file``, or ``None`` to leave the CLI's
            prompt alone.  Only ``default_system`` passes a path; no mode
            replaces the CLI's prompt, and the CLI's stdin has no system role.
        model: The model the client named, when it named one.
        settings_path: The private settings file that pins the relay URL.
        effort: The host's effort level, when it named one.  It is placed
            before ``options.args`` so an operator override still wins.

    Returns:
        The full argv.
    """
    argv = list(options.argv or DEFAULT_ARGV)
    argv += [
        "-p",
        "--verbose",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        # No MCP server is wanted: the request's tools travel on the relay
        # rewrite.  An empty config also keeps a user profile's own servers
        # out of the process.
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--max-turns",
        "1",
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
    ]
    if system_path is not None:
        argv += ["--append-system-prompt-file", system_path]
    if model:
        argv += ["--model", model]
    argv += ["--settings", settings_path]
    argv += ["--session-id", session_id]
    if effort:
        argv += ["--effort", effort]
    argv += list(options.args)
    return argv


def _spawn_env(options: ClaudeOptions, *, inference: bool = True) -> dict[str, str]:
    """The CLI environment: the gateway's, minus the unset names, plus overrides.

    Args:
        options: The lane's validated options.
        inference: Whether this is a model turn rather than a catalogue read.

    Returns:
        The environment mapping for the child.
    """
    env = dict(os.environ)
    for name in options.env_unset:
        env.pop(name, None)
    # An inherited extra body or effort level would override the request's
    # own values.  A shim's explicit ``env`` value is applied next and wins.
    for name in _SCRUBBED_ENV:
        env.pop(name, None)
    env.update({str(key): str(value) for key, value in options.env.items()})
    for key, value in _FIXED_ENV.items():
        env.setdefault(key, value)
    if inference:
        # Optional telemetry and self-update only.  Authentication, quota,
        # and model discovery keep their existing behavior; provider env wins.
        for key, value in _INFERENCE_ENV.items():
            env.setdefault(key, value)
    return env


async def _signal_tree(process: asyncio.subprocess.Process, *, force: bool) -> None:
    """Signal a CLI process together with every child it started.

    POSIX gets the process group: the child is spawned in its own session, so
    the group holds the node wrapper and anything it spawned.  Windows has no
    group signal, and ``terminate()`` reaches only the wrapper; ``taskkill
    /T`` is what walks the tree.  A missing ``taskkill`` falls back to the
    single-process call.

    Args:
        process: The child to signal.
        force: ``True`` for an unconditional kill, ``False`` for a polite
            termination.
    """
    if os.name == "posix":
        sig = signal.SIGKILL if force else signal.SIGTERM
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(process.pid), sig)
        return
    if os.name == "nt":
        args = ["taskkill", "/PID", str(process.pid), "/T"]
        if force:
            args.append("/F")
        try:
            killer = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
            return
        except (OSError, asyncio.SubprocessError):
            pass
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if force:
            process.kill()
        else:
            process.terminate()


class _CliProcess:
    """One CLI child, its private working directory, and its stderr drain."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        workdir: str,
        relay: Relay | None = None,
        permit: _Permit | None = None,
        resources: ResourceController | None = None,
    ) -> None:
        self.process = process
        self.workdir = workdir
        self.relay = relay
        self._resources = resources
        self._started_ticks = process_start_ticks(process.pid)
        if resources is not None:
            resources.register(process.pid, self._started_ticks)
        # The provider's process slot; released exactly once, when the turn
        # has fully stopped.  A caller that abandons the stream without
        # closing it keeps the slot, which is the same contract the HTTP
        # transports have for a response body.
        self._permit = permit
        self._released = False
        self._stop_task: Any = None
        self.stderr: deque[str] = deque(maxlen=40)
        self._stderr_task = asyncio.ensure_future(self._drain_stderr())

    def _release(self) -> None:
        """Return this turn's process slot, once."""
        if self._permit is not None and not self._released:
            self._released = True
            self._permit.release()

    async def _drain_stderr(self) -> None:
        """Keep stderr flowing so a full pipe cannot stall the child."""
        stream = self.process.stderr
        if stream is None:
            return
        with contextlib.suppress(Exception):
            while True:
                line = await stream.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self.stderr.append(text)

    @property
    def returncode(self) -> int | None:
        """The child's exit status, or ``None`` while it runs."""
        return self.process.returncode

    def stderr_tail(self) -> str:
        """The last stderr lines, for an error message."""
        return "\n".join(self.stderr)

    async def stop(self) -> None:
        """Terminate the whole process tree and remove the working directory.

        The process slot is returned only after the child has stopped.  A
        caller cancelled during cleanup waits for the cleanup to finish before
        its cancellation propagates, so a live child never holds a permit the
        next turn has already been granted.
        """
        task = self._stop_task
        if task is None:
            task = asyncio.ensure_future(self._stop_impl())
            self._stop_task = task
        cancelled = False
        cleanup_error: BaseException | None = None
        try:
            while True:
                try:
                    await asyncio.shield(task)
                    break
                except asyncio.CancelledError:
                    cancelled = True
                    if task.done():
                        break
                except BaseException as exc:
                    # Preserve a cleanup failure unless the caller was already
                    # cancelled; cancellation retains its gateway semantics.
                    cleanup_error = exc
                    break
        finally:
            # Cleanup failure must not strand the process slot.  The stop task
            # remains cached for inspection/retry, but ownership is returned
            # exactly once even when relay/workdir cleanup raises.
            if self._resources is not None:
                self._resources.unregister(self.process.pid, self._started_ticks)
            self._release()
        if cancelled:
            raise asyncio.CancelledError
        if cleanup_error is not None:
            raise cleanup_error

    async def _stop_impl(self) -> None:
        """Stop the child, its stderr drain, the relay and the workdir."""
        process = self.process
        if process.returncode is None:
            await _signal_tree(process, force=False)
            try:
                await asyncio.wait_for(process.wait(), 5)
            except (TimeoutError, asyncio.TimeoutError):
                await _signal_tree(process, force=True)
                with contextlib.suppress(Exception):
                    await process.wait()
        self._stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._stderr_task
        if self.relay is not None:
            await self.relay.close()
        shutil.rmtree(self.workdir, ignore_errors=True)


class _RejectedStream(UpstreamStream):
    """A stream that never started: the request was refused with a 400."""

    def __init__(self, message: str) -> None:
        self.status_code = 400
        self._text = json.dumps(_invalid_request_payload(message), ensure_ascii=False)

    async def read_error(self) -> str:
        """The Messages error envelope, as text."""
        return self._text

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._empty()

    @staticmethod
    async def _empty() -> AsyncIterator[dict[str, Any]]:
        return
        yield  # pragma: no cover - makes this an async generator

    async def close(self) -> None:
        """Nothing to release."""


class _TurnRefused(UpstreamConnectionError):
    """A turn the upstream refused, carrying the status the relay saw."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


#: The Anthropic error type each upstream refusal status maps to.  The CLI
#: turns a refused answer into prose; the relay is the only place the gateway
#: sees the status, so the envelope is rebuilt here.
_ERROR_TYPES: dict[int, str] = {
    400: "invalid_request_error",
    401: "authentication_error",
    402: "billing_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    503: "overloaded_error",
    529: "overloaded_error",
}


def _refusal_status(readings: list[Any]) -> int:
    """The upstream status of a turn that ended in a refusal, else ``0``.

    Only the last call decides the turn: the CLI retries a 401 once, and a
    retry that succeeds is a turn that succeeded.
    """
    last = readings[-1] if readings else None
    status = int(getattr(last, "status", 0) or 0)
    return status if status >= 400 else 0


class _CliStream(UpstreamStream):
    """A turn's ``messages`` events, produced from one CLI process."""

    def __init__(
        self,
        cli: _CliProcess,
        model: str,
        timeout: float,
        frames: list[dict[str, Any]],
        provider_info: CliProvider | None = None,
        *,
        queue_ms: float = 0.0,
        spawn_ms: float = 0.0,
        turn_started: float | None = None,
    ) -> None:
        self._cli = cli
        self._model = model
        self._timeout = timeout
        self._frames = list(frames)
        self._provider_info = provider_info
        self._stage_stats = None
        #: Stage timings: admission wait, process start, replay, first
        #: upstream event, and the whole turn.  Read by ``lane_profile``.
        self._timings: dict[str, float] = {
            "queue_ms": round(queue_ms, 2),
            "spawn_ms": round(spawn_ms, 2),
        }
        self._turn_started = (
            turn_started if turn_started is not None else time.monotonic()
        )
        self._replay_started = time.monotonic()
        self._first_event_at: float | None = None
        self._next_frame = 0
        self._turn_sent = False
        self._queue: deque[dict[str, Any]] = deque()
        self._finished = False
        self._error: str | None = None
        self.status_code = 200
        self._saw_stream_event = False
        self._last_kind: str | None = None
        self._assistant: dict[str, Any] | None = None
        self._result: dict[str, Any] | None = None
        #: Blocks assembled from the CLI's stream events, by index.  The
        #: whole ``assistant`` event omits thinking blocks, so a non-streaming
        #: answer takes its content from here when the two disagree.
        self._streamed: dict[int, dict[str, Any]] = {}
        self._streamed_json: dict[int, str] = {}
        #: The upstream turn's own header and closing delta, kept so a
        #: CLI-generated synthetic stub never replaces a real response.
        self._stream_message: dict[str, Any] | None = None
        self._stream_delta: dict[str, Any] | None = None
        self._stream_usage: dict[str, Any] = {}

    # -- UpstreamStream -----------------------------------------------------

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self

    async def __anext__(self) -> dict[str, Any]:
        while not self._queue:
            if self._error is not None:
                if self.status_code >= 400:
                    raise _TurnRefused(self._error, self.status_code)
                raise UpstreamConnectionError(self._error)
            if self._finished:
                raise StopAsyncIteration
            if self._turn_sent:
                await self._pump()
            else:
                await self._send_frame()
        return self._queue.popleft()

    async def read_error(self) -> str:
        """The failure text, for a caller that asked instead of iterating."""
        return self._error or self._cli.stderr_tail()

    async def close(self) -> None:
        """Stop the turn's process and record the turn's stage timings."""
        if self._stage_stats is not None:
            self._stage_stats.record(
                {
                    "queue_ms": self._timings.get("queue_ms"),
                    "spawn_ms": self._timings.get("spawn_ms"),
                    "replay_ms": self._timings.get("replay_ms"),
                    "first_event_ms": self._timings.get("first_event_ms"),
                    "total_ms": (
                        round((time.monotonic() - self._turn_started) * 1000, 2)
                    ),
                }
            )
        await self._cli.stop()

    async def aclose(self) -> None:
        """Alias for :meth:`close`, for an explicit async close."""
        await self.close()

    @property
    def assistant(self) -> dict[str, Any] | None:
        """The last whole ``assistant`` message the CLI emitted, if any."""
        return self._assistant

    @property
    def result(self) -> dict[str, Any] | None:
        """The ``result`` event that settled the turn, if any."""
        return self._result

    @property
    def streamed_content(self) -> list[dict[str, Any]]:
        """The content blocks assembled from the turn's stream events."""
        return [self._streamed[index] for index in sorted(self._streamed)]

    def folded_turn(
        self,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The assistant message and result to fold into a non-streaming reply.

        The CLI replaces a turn whose model answer is only a thinking block
        (no text or tool call, e.g. a thinking budget that hit ``max_tokens``)
        with a synthetic ``<synthetic>`` assistant message carrying a random
        UUID.  The raw stream events still hold the real message id, model,
        content and stop reason, so the fold uses those instead of the stub.
        A turn with no streamed content keeps the CLI's own message.

        Returns:
            The assistant message and result to build the response from.
        """
        assistant = self._assistant
        result = self._result
        if not _is_synthetic_assistant(assistant) or self._stream_message is None:
            return assistant, result
        streamed = self.streamed_content
        if not streamed:
            return assistant, result
        message = {
            key: value
            for key, value in self._stream_message.items()
            if key not in ("content", "stop_reason")
        }
        message["role"] = "assistant"
        message["content"] = streamed
        stop_reason = None
        stop_sequence = None
        stop_details: dict[str, Any] | None = None
        if isinstance(self._stream_delta, dict):
            stop_reason = self._stream_delta.get("stop_reason")
            stop_sequence = self._stream_delta.get("stop_sequence")
            if isinstance(self._stream_delta.get("stop_details"), dict):
                stop_details = self._stream_delta["stop_details"]
        message["stop_reason"] = stop_reason or self._stream_message.get("stop_reason")
        if stop_sequence is not None:
            message["stop_sequence"] = stop_sequence
        message["usage"] = dict(self._stream_usage or message.get("usage") or {})
        if stop_details is not None:
            message["stop_details"] = stop_details
        if result is not None:
            result = dict(result)
            if message.get("stop_reason"):
                result["stop_reason"] = message["stop_reason"]
            if stop_details is not None:
                result["stop_details"] = stop_details
            else:
                # A synthetic result describes the stub, not the model turn.
                result.pop("stop_details", None)
        return message, result

    @property
    def relay(self) -> Relay | None:
        """The turn's loopback relay, whose headers a catalogue read borrows."""
        return self._cli.relay

    @property
    def readings(self) -> list[Any]:
        """The upstream calls the relay saw during this turn."""
        relay = self._cli.relay
        return list(relay.readings) if relay is not None else []

    def lane_profile(self) -> dict[str, Any]:
        """What this lane alone knows, for the request log's profile.

        The proxy writes the returned mapping into the row's ``profile`` JSON
        beside the stream metrics.  It is best-effort: a turn that produced no
        result event still reports the relay's readings.  The stage timings
        are bounded in-memory samples, not a per-event write.
        """
        if self._first_event_at is None:
            self._timings["replay_ms"] = round(
                (time.monotonic() - self._replay_started) * 1000, 2
            )
        self._timings["total_ms"] = round(
            (time.monotonic() - self._turn_started) * 1000, 2
        )
        return {
            **_lane_facts(self._result, self.readings),
            "claude_cli_timing": dict(self._timings),
        }

    def refusal(self) -> UpstreamResponse | None:
        """The turn as an error response, when the upstream refused it.

        A non-streaming caller needs the status the client's SDK understands;
        the CLI only reported the refusal as prose.  ``None`` means the turn
        did not end on an upstream error status, so the caller should keep the
        original exception.
        """
        if self.status_code < 400:
            return None
        message = self._error or f"the upstream answered {self.status_code}"
        payload: dict[str, Any] = {
            "type": "error",
            "error": {
                "type": _ERROR_TYPES.get(self.status_code, "api_error"),
                "message": message,
            },
        }
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return UpstreamResponse(
            status_code=self.status_code,
            body=payload,
            raw_content=raw,
            meta=_lane_facts(self._result, self.readings),
        )

    def _fail(self, message: str) -> None:
        """Close an empty turn as a failure, keeping the upstream's status."""
        status = _refusal_status(self.readings)
        if status:
            self.status_code = status
        self._error = message
        self._queue.clear()

    # -- replay, one frame at a time ---------------------------------------

    async def _send_frame(self) -> None:
        """Write the next frame; wait for its acknowledgment when it has one.

        The CLI acknowledges a replayed *user* frame with a zero-turn
        ``result`` only after it has ingested it; a replayed assistant frame is
        appended to the history and answers nothing.  Sending the whole history
        at once makes the CLI fold the later user frames into the turn's own
        user message — the model then answers the first question in that merged
        block.  Waiting on the user frames is what keeps the history in order.
        """
        frame = self._frames[self._next_frame]
        self._next_frame += 1
        await self._write(frame)
        if frame.get("shouldQuery") is False and frame.get("type") == "user":
            await self._await_ack()
        elif frame.get("shouldQuery") is not False:
            self._turn_sent = True

    async def _write(self, frame: dict[str, Any]) -> None:
        """Write one NDJSON frame to the CLI's stdin."""
        stream = self._cli.process.stdin
        if stream is None:
            raise UpstreamConnectionError("claude_cli: the CLI has no stdin")
        payload = (json.dumps(frame, ensure_ascii=False, default=str) + "\n").encode(
            "utf-8"
        )
        try:
            stream.write(payload)
            await stream.drain()
        except (BrokenPipeError, ConnectionResetError):
            await self._cli.stop()
            raise UpstreamConnectionError(
                "claude_cli: the CLI closed its input before the turn started"
                + _stderr_suffix(self._cli)
            ) from None

    async def _await_ack(self) -> None:
        """Wait for the zero-turn ``result`` that ends a replayed frame."""
        while True:
            event = await self._next_event()
            if event is None:
                self._finish()
                return
            if event.get("type") != "result":
                # Setup notices during ingestion carry nothing this turn uses.
                continue
            if int(event.get("num_turns") or 0) == 0:
                return
            self._result = event
            self._finish()
            return

    # -- event pump ---------------------------------------------------------

    async def _next_event(self) -> dict[str, Any] | None:
        """Read one CLI event, or ``None`` at end of stream."""
        line = await self._readline_or_refusal()
        if not line:
            return None
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            text = line.decode("utf-8", errors="replace")[:300]
            raise UpstreamConnectionError(
                f"claude_cli: the CLI wrote a non-JSON line: {text!r}"
            ) from exc
        return event if isinstance(event, dict) else None

    async def _readline_or_refusal(self) -> bytes:
        """One stdout line, or empty bytes when the turn is over.

        The CLI retries a refused call on its own schedule; this turn admits
        one upstream request, so that retry cannot succeed.  A refusal gets
        :data:`_REFUSAL_GRACE` for the CLI to report it in its own words, then
        the turn is ended here rather than holding the process slot.

        Raises:
            UpstreamTimeoutError: The CLI stayed silent past the timeout.
        """
        stream = self._cli.process.stdout
        if stream is None:
            return b""
        deadline = time.monotonic() + self._timeout
        grace_end: float | None = None
        while True:
            now = time.monotonic()
            refusal = self._relay_refusal()
            if refusal and grace_end is None:
                grace_end = now + _REFUSAL_GRACE
            limit = min(deadline, grace_end) if grace_end is not None else deadline
            remaining = limit - now
            if remaining <= 0:
                if refusal:
                    await self._cli.stop()
                    self._fail(f"the upstream answered {refusal}")
                    return b""
                self._error = (
                    f"claude_cli: the CLI stayed silent for {self._timeout:.0f}s"
                )
                await self._cli.stop()
                raise UpstreamTimeoutError(self._error)
            try:
                # Poll rather than wait for the whole limit: a refusal can
                # arrive while the CLI sits in its own backoff, and no stdout
                # line will announce it.
                return await asyncio.wait_for(stream.readline(), min(remaining, 1.0))
            except (TimeoutError, asyncio.TimeoutError):
                continue

    def _relay_refusal(self) -> int:
        """The status of a refusal no retry can change, or ``0``."""
        relay = self._cli.relay
        return relay.refusal_status if relay is not None else 0

    async def _pump(self) -> None:
        """Read one stdout line and, on end of stream, settle the turn."""
        event = await self._next_event()
        if event is None:
            self._finish()
        else:
            self._handle(event)

    def _handle(self, event: dict[str, Any]) -> None:
        """Dispatch one CLI event into the outgoing queue."""
        kind = event.get("type")
        if self._first_event_at is None and kind in (
            _STREAM_EVENT,
            "assistant",
            "result",
        ):
            self._first_event_at = time.monotonic()
            self._timings["first_event_ms"] = round(
                (self._first_event_at - self._turn_started) * 1000, 2
            )
            self._timings["replay_ms"] = round(
                (self._first_event_at - self._replay_started) * 1000, 2
            )
        if kind == _STREAM_EVENT:
            payload = event.get("event")
            if isinstance(payload, dict):
                self._saw_stream_event = True
                self._track(payload)
                self._emit(payload)
            return
        if kind == "assistant":
            message = event.get("message")
            if isinstance(message, dict):
                self._assistant = message
            return
        if kind == "result":
            if int(event.get("num_turns") or 0) == 0:
                # The acknowledgment of a replayed history frame.
                return
            self._result = event
            self._finish()
            return
        # ``system``, ``user`` and vendor-specific events carry no content
        # this lane uses.

    def _track(self, payload: dict[str, Any]) -> None:
        """Assemble the turn's content blocks from its stream events.

        The CLI streams thinking deltas and signature deltas but omits the
        thinking block from the whole ``assistant`` event it emits at the
        end (measured on 2.1.299).  Keeping the streamed blocks lets a
        non-streaming answer carry the reasoning the streaming client saw.
        """
        kind = payload.get("type")
        if kind == "message_start":
            message = payload.get("message")
            if isinstance(message, dict):
                self._stream_message = dict(message)
                usage = message.get("usage")
                if isinstance(usage, dict):
                    self._stream_usage.update(
                        {
                            key: value
                            for key, value in usage.items()
                            if value is not None
                        }
                    )
            return
        if kind == "message_delta":
            delta = payload.get("delta")
            if isinstance(delta, dict):
                self._stream_delta = dict(delta)
            usage = payload.get("usage")
            if isinstance(usage, dict):
                self._stream_usage.update(
                    {key: value for key, value in usage.items() if value is not None}
                )
            return
        index = payload.get("index")
        if kind == "content_block_start" and isinstance(index, int):
            block = payload.get("content_block")
            if isinstance(block, dict):
                self._streamed[index] = dict(block)
            return
        if kind == "content_block_delta" and isinstance(index, int):
            block = self._streamed.get(index)
            delta = payload.get("delta")
            if not isinstance(block, dict) or not isinstance(delta, dict):
                return
            delta_kind = delta.get("type")
            if delta_kind == "text_delta" and isinstance(delta.get("text"), str):
                block["text"] = str(block.get("text") or "") + delta["text"]
            elif delta_kind == "thinking_delta" and isinstance(
                delta.get("thinking"), str
            ):
                block["thinking"] = str(block.get("thinking") or "") + delta["thinking"]
            elif delta_kind == "signature_delta" and isinstance(
                delta.get("signature"), str
            ):
                block["signature"] = delta["signature"]
            elif delta_kind == "input_json_delta" and isinstance(
                delta.get("partial_json"), str
            ):
                self._streamed_json[index] = (
                    self._streamed_json.get(index, "") + delta["partial_json"]
                )
            return
        if kind == "content_block_stop" and isinstance(index, int):
            raw = self._streamed_json.pop(index, None)
            block = self._streamed.get(index)
            if raw is not None and isinstance(block, dict):
                try:
                    block["input"] = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    pass

    def _emit(self, payload: dict[str, Any]) -> None:
        """Queue one outgoing event, remembering its kind."""
        self._last_kind = str(payload.get("type") or "")
        self._queue.append(payload)

    def _finish(self) -> None:
        """Settle the turn: synthesise events, or close an already-streamed one."""
        if self._finished:
            return
        self._finished = True
        result = self._result
        if self._provider_info is not None:
            _record_lane_quota(self._provider_info, self.readings)
        if self._error is not None:
            # A reader (``_readline_or_refusal``) already settled the turn.
            return
        # A refused upstream call outranks whatever the CLI printed: the CLI
        # turns the refusal into a synthetic assistant message ("API Error: 402
        # ..."), and treating that as an answer would hide the status from the
        # client.  A 200 reading is a real turn, where content outranks the
        # CLI's ``is_error`` for a tool call.
        refused = _refusal_status(self.readings)
        if refused:
            message = (_result_error(result) if result else "") or (
                self._cli.stderr_tail() or f"the upstream answered {refused}"
            )
            self._fail(message)
            return
        if result is None and self._assistant is None and not self._saw_stream_event:
            self._fail(
                self._cli.stderr_tail()
                or "claude_cli: the CLI ended without a response"
            )
            return
        if result is not None and result.get("is_error"):
            # A tool call ends the CLI with ``error_max_turns`` and no text.
            # The message it emitted is the answer, so content — text or a
            # ``tool_use`` block — outranks the exit status.
            texts = _result_texts(self._assistant)
            blocks = (self._assistant or {}).get("content")
            if not texts and not self._saw_stream_event and not blocks:
                self._fail(_result_error(result) or "claude_cli: the turn failed")
                return
        if not self._saw_stream_event:
            self._synthesise()
        elif self._last_kind != "message_stop":
            self._emit({"type": "message_stop"})

    # -- synthesis ----------------------------------------------------------

    def _synthesise(self) -> None:
        """Build a full event sequence from one whole assistant message."""
        message = self._assistant or {}
        result = self._result or {}
        blocks = message.get("content")
        if not isinstance(blocks, list) or not blocks:
            text = str(result.get("result") or "")
            blocks = [{"type": "text", "text": text}] if text else []
        usage = _mapping(message.get("usage"))
        result_usage = _mapping(result.get("usage"))
        self._emit(
            {
                "type": "message_start",
                "message": {
                    "id": message.get("id") or f"msg_{uuid.uuid4().hex}",
                    "type": "message",
                    "role": "assistant",
                    "model": message.get("model") or self._model,
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {
                        "input_tokens": int(usage.get("input_tokens") or 0),
                        "output_tokens": 0,
                    },
                },
            }
        )
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                self._emit(
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "text", "text": ""},
                    }
                )
                text = str(block.get("text") or "")
                if text:
                    self._emit(
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "text_delta", "text": text},
                        }
                    )
            elif kind == "thinking":
                self._emit(
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {"type": "thinking", "thinking": ""},
                    }
                )
                thinking = str(block.get("thinking") or "")
                if thinking:
                    self._emit(
                        {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {
                                "type": "thinking_delta",
                                "thinking": thinking,
                            },
                        }
                    )
            elif kind == "tool_use":
                self._emit(
                    {
                        "type": "content_block_start",
                        "index": index,
                        "content_block": {
                            "type": "tool_use",
                            "id": block.get("id"),
                            "name": block.get("name"),
                            "input": {},
                        },
                    }
                )
                self._emit(
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": json.dumps(
                                block.get("input") or {}, ensure_ascii=False
                            ),
                        },
                    }
                )
            else:
                continue
            self._emit({"type": "content_block_stop", "index": index})
        delta: dict[str, Any] = {
            "stop_reason": result.get("stop_reason")
            or message.get("stop_reason")
            or _DEFAULT_STOP_REASON,
            "stop_sequence": None,
        }
        details = _stop_details(result, message)
        if details is not None:
            delta["stop_details"] = details
        self._emit(
            {
                "type": "message_delta",
                "delta": delta,
                "usage": {
                    key: value
                    for key, value in result_usage.items()
                    if key
                    in (
                        "input_tokens",
                        "output_tokens",
                        "cache_creation_input_tokens",
                        "cache_read_input_tokens",
                    )
                },
            }
        )
        self._emit({"type": "message_stop"})


def _mapping(value: Any) -> dict[str, Any]:
    """A defensive copy of *value* when it is a mapping, else an empty one."""
    return dict(value) if isinstance(value, dict) else {}


def _lane_facts(result: dict[str, Any] | None, readings: list[Any]) -> dict[str, Any]:
    """The lane's own accounting, shaped for the request-log profile.

    The CLI's ``result`` event carries what the Messages body cannot: the
    native usage it billed, the model's context window (``modelUsage``) and
    the list-price cost.  ``restored`` and the upstream status come from the
    relay's per-call readings, so a log row says whether the prefix restore
    applied and what the upstream answered.

    Args:
        result: The turn's ``result`` event, when it produced one.
        readings: The relay's :class:`RelayReading` objects for this turn.

    Returns:
        ``{"claude_cli": {...}}``, or an empty mapping when nothing is known.
    """
    facts: dict[str, Any] = {}
    if readings:
        facts["restored"] = [reading.restored for reading in readings]
        facts["upstream_status"] = [reading.status for reading in readings]
        rate_limit = readings[-1].rate_limit()
        if rate_limit:
            facts["rate_limit"] = rate_limit
    payload = result or {}
    usage = _mapping(payload.get("usage"))
    if usage:
        facts["usage"] = usage
    cost = payload.get("total_cost_usd")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        facts["total_cost_usd"] = cost
    model_usage = _mapping(payload.get("modelUsage"))
    if model_usage:
        facts["model_usage"] = model_usage
    return {"claude_cli": facts} if facts else {}


_UNIFIED_PREFIX = "anthropic-ratelimit-unified-"


def _number_or_text(value: str) -> Any:
    """An integer when the header is a digit string, else the text as given."""
    text = value.strip()
    return int(text) if text.isdigit() else text


def _quota_update(headers: dict[str, str]) -> dict[str, Any] | None:
    """Turn one upstream call's rate-limit headers into an ACP-shaped update.

    The ACP lane learns the account's allowance from the adapter's
    ``usage_update`` message.  A direct CLI lane has no such channel: the
    allowance reaches it as ``anthropic-ratelimit-unified-*`` response
    headers.  This maps them onto the shape :mod:`acp_quota` already reads, so
    both Claude lanes store and render one kind of reading.

    Args:
        headers: The upstream response headers of the turn's last call.

    Returns:
        A ``usage_update`` mapping for :func:`acp_quota.record_reading`, or
        ``None`` when the response carried no window utilisation.
    """
    windows: dict[str, dict[str, Any]] = {}
    limit: dict[str, Any] = {}
    for key, value in headers.items():
        if not key.startswith(_UNIFIED_PREFIX):
            continue
        field = key[len(_UNIFIED_PREFIX) :]
        if field.endswith("-utilization"):
            try:
                used = float(value)
            except (TypeError, ValueError):
                continue
            windows.setdefault(field[: -len("-utilization")], {})["utilization"] = used
        elif field.endswith("-reset"):
            windows.setdefault(field[: -len("-reset")], {})["resetsAt"] = (
                _number_or_text(value)
            )
        elif field == "status":
            limit["status"] = value
        elif field == "representative-claim":
            limit["rateLimitType"] = value
        elif field == "reset":
            limit["resetsAt"] = _number_or_text(value)
    if not windows:
        return None
    limit["unifiedWindows"] = windows
    limit.setdefault("rateLimitType", next(iter(windows)))
    return {"sessionUpdate": "usage_update", "_meta": {"_claude/rateLimit": limit}}


def _record_lane_quota(provider_info: CliProvider, readings: list[Any]) -> bool:
    """Store the allowance the turn's upstream call reported, if it did.

    Best-effort: a lane whose upstream sent no rate-limit headers simply leaves
    the last reading alone, exactly as an ACP turn without a ``usage_update``
    does.  The host owns the reading; a provider object without the sink (a
    test double) drops it.
    """
    if not readings:
        return False
    reading = readings[-1]
    update = _quota_update(reading.rate_limit())
    if update is None:
        return False
    sink = getattr(provider_info, "record_lane_reading", None)
    if sink is None:
        return False
    return bool(sink(update))


def _lane_reading(provider_info: CliProvider) -> Any | None:
    """The host's last stored allowance reading, when it keeps one."""
    reader = getattr(provider_info, "lane_reading", None)
    return reader() if callable(reader) else None


def _result_texts(assistant: dict[str, Any] | None) -> list[str]:
    """The assistant message's text blocks, if any."""
    if not assistant:
        return []
    return [
        str(block.get("text") or "")
        for block in assistant.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    ]


def _result_error(result: dict[str, Any]) -> str:
    """A failure text from a ``result`` event."""
    errors = result.get("errors")
    if isinstance(errors, list) and errors:
        return "claude_cli: " + "; ".join(str(item) for item in errors)
    text = result.get("result")
    if isinstance(text, str) and text:
        return f"claude_cli: {text}"
    subtype = result.get("subtype")
    return f"claude_cli: the turn failed ({subtype})" if subtype else ""


class ClaudeCliTransport(UpstreamTransport):
    """Drive the official Claude Code CLI as a model client.

    One process per request: the CLI has no long-lived session in this mode
    (``--no-session-persistence``), and a request must not be able to leave
    state behind for the next one.
    """

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        global_processes: int = 0,
        global_max_pending: int = 0,
        queue_timeout: float | None = None,
    ) -> None:
        self._timeout = float(timeout)
        # One admission controller and resource budget for every provider this
        # transport instance serves.  Separate gateway processes do not share it.
        self._resources = ResourceController()
        self._admission = _Admission(self._resources)
        self._resource_task: asyncio.Task[None] | None = None
        self._resource_errors = 0
        self._timings = TimingStats()
        # A transport-level hard ceiling, for a deployment that must not let
        # a provider entry's reload remove it.  A provider's own
        # ``global_processes`` / ``global_max_pending`` may lower this, never
        # raise it.  Environment variables make it configurable without a
        # provider edit; the constructor wins for an embedder or test.
        self._hard_global_processes = max(
            0, int(global_processes or _env_int("CLAUDE_CLI_GLOBAL_PROCESSES", 0))
        )
        self._resources.configure(hard_cap=self._hard_global_processes)
        self._hard_global_pending = max(
            0,
            int(global_max_pending or _env_int("CLAUDE_CLI_GLOBAL_MAX_PENDING", 0)),
        )
        self._default_queue_timeout = (
            float(queue_timeout)
            if queue_timeout is not None
            else _env_float("CLAUDE_CLI_QUEUE_TIMEOUT", None)
        )

    def _ensure_resource_monitor(self) -> None:
        """Start the one sampler that can wake waiters without new arrivals."""
        if self._resource_task is None:
            self._resource_task = asyncio.create_task(self._monitor_resources())

    async def _monitor_resources(self) -> None:
        while True:
            await asyncio.sleep(self._resources.sample_seconds)
            try:
                limit = await asyncio.to_thread(self._admission.sample_resources)
                self._admission.apply_resource_limit(limit)
                self._resource_errors = 0
            except (OSError, ValueError):
                # Keep the last target and try again.  Cancellation and queue
                # bugs are not hidden by this narrow transient-I/O handler.
                self._resource_errors += 1

    def capacity_snapshot(self) -> dict[str, Any]:
        """In-memory capacity for the host's metrics (LaneCapacityReporter).

        Counters, limits, active/pending counts, oldest pending age and the
        stage latency distributions.  No request body or credential is read.
        """
        snapshot = self._admission.snapshot()
        snapshot["resource_errors"] = self._resource_errors
        snapshot["stages"] = self._timings.snapshot()
        return snapshot

    def _request_context(self) -> tuple[float | None, Any, Any]:
        """The host's deadline and disconnect predicate, when it bound one.

        The proxy awaits ``send_streaming`` in a child task, and a context
        variable set in the parent is visible there only if it was bound
        before the task was created.  The proxy binds it per request; a host
        that cannot (or a transport used directly) leaves it ``None``.
        """
        context = (
            current_lane_request_context()
            if current_lane_request_context is not None
            else None
        )
        if context is None:
            return None, None, None
        return context.deadline, context.is_disconnected, context

    # -- UpstreamTransport --------------------------------------------------

    async def send(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamResponse:
        """Run one turn and return the whole Messages response body.

        Args:
            provider_info: The lane's resolved provider config.
            url: Unused; the lane dials nothing.
            body: The target-format request body.
            extra_headers: Unused; headers belong to the CLI.

        Returns:
            The turn's response.

        Raises:
            UpstreamConnectionError: The CLI failed the turn.
            UpstreamTimeoutError: The CLI stayed silent past the timeout.
        """
        provider_info = cast(CliProvider, provider_info)
        try:
            stream = await self._turn(provider_info, body)
        except InvalidRequestError as exc:
            payload = _invalid_request_payload(str(exc))
            return UpstreamResponse(
                status_code=400,
                body=payload,
                raw_content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
        try:
            assistant, result = await self._collect(stream)
        except UpstreamConnectionError:
            refusal = stream.refusal()
            if refusal is None:
                raise
            refusal.meta = {**(refusal.meta or {}), **stream.lane_profile()}
            return refusal
        model = str(body.get("model") or "")
        assistant = _with_streamed_thinking(assistant, stream.streamed_content)
        response = _response_body(assistant, result, model, stream.readings)
        # Non-streaming callers read meta too: the same stage timings the
        # streaming path puts in lane_profile, for the request-log profile.
        response.meta = {**(response.meta or {}), **stream.lane_profile()}
        return response

    async def send_streaming(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> _CliStream:
        """Run one turn and return its ``messages`` event stream.

        Args:
            provider_info: The lane's resolved provider config.
            url: Unused; the lane dials nothing.
            body: The target-format request body.
            extra_headers: Unused; headers belong to the CLI.

        Returns:
            The turn's event stream.

        Raises:
            UpstreamConnectionError: The CLI could not be started.  A request
                the CLI cannot replay is a 400 stream instead.
        """
        try:
            return await self._turn(cast(CliProvider, provider_info), body)
        except InvalidRequestError as exc:
            return cast(_CliStream, _RejectedStream(str(exc)))

    async def close(self) -> None:
        """Stop the resource sampler.  Each turn still owns its own process."""
        task, self._resource_task = self._resource_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _awaiting_sign_in(self, provider_info: CliProvider) -> str | None:
        """A sentence saying why the lane needs a human, or ``None``.

        The exchange answers from the CLI's own store.  An unreadable status
        is not a verdict, and a second, authoritative answer may overturn a
        first one; both are treated as doubt rather than as a refusal.
        """
        exchange = getattr(provider_info, "auth_exchange", None)
        context = getattr(provider_info, "auth_context", None)
        check = getattr(exchange, "needs_interactive_setup", None)
        if not callable(check) or context is None:
            return None
        try:
            waiting = bool(await asyncio.to_thread(check, context))
        except Exception:  # noqa: BLE001 - an unreadable status is not a verdict
            waiting = False
        if waiting:
            authoritative = getattr(exchange, "setup_state_is_authoritative", None)
            if callable(authoritative):
                try:
                    waiting = bool(await asyncio.to_thread(authoritative, context))
                except Exception:  # noqa: BLE001 - doubt is not a verdict
                    waiting = False
        if not waiting:
            return None
        return (
            f"provider {provider_info.config_name!r} is not signed in; "
            "use the credential panel's Sign in button"
        )

    async def probe_provider(self, provider_info: CliProvider) -> dict[str, Any]:
        """Run one short turn through the lane and report what answered.

        The counterpart of the ACP lane's probe and, above it, of the HTTP
        connectivity test: the lane has no host to dial, so the only honest
        question is whether the CLI starts, signs in from its own store and
        completes a prompt.  The turn carries no tools and one short sentence;
        its upstream call also updates the lane's quota reading.

        The call never raises for a lane failure: an unreachable lane is a
        result the admin route renders, not an exception.
        """
        started = time.monotonic()
        limit = min(self._timeout, 90.0)
        result: dict[str, Any] = {
            "transport": "claude_cli",
            "reachable": False,
            "ok": False,
        }
        waiting = await self._awaiting_sign_in(provider_info)
        if waiting is not None:
            result["needs_sign_in"] = True
            result["error"] = waiting
            result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            return result
        before = _lane_reading(provider_info)
        body = {
            "max_tokens": 32,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Reply with the single word: OK"}
                    ],
                }
            ],
        }
        try:
            response = await asyncio.wait_for(self.send(provider_info, "", body), limit)
        except (TimeoutError, asyncio.TimeoutError):
            result["error"] = f"the Claude CLI did not answer within {int(limit)}s"
        except Exception as exc:  # noqa: BLE001 - an unreachable lane is a result
            result["error"] = str(exc)
        else:
            answered = response.body or {}
            blocks = answered.get("content") or []
            text = "".join(
                str(block.get("text") or "")
                for block in blocks
                if isinstance(block, dict) and block.get("type") == "text"
            ).strip()
            result["reachable"] = True
            result["text"] = text[:500]
            if response.is_error:
                error = answered.get("error")
                result["error"] = (
                    str(error.get("message"))
                    if isinstance(error, dict) and error.get("message")
                    else response.error_text[:500]
                )
            else:
                result["ok"] = True
            usage = answered.get("usage")
            if isinstance(usage, dict):
                result["usage"] = usage
            after = _lane_reading(provider_info)
            result["quota_observed"] = bool(after is not None and after is not before)
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return result

    # -- LaneModelCatalogue -------------------------------------------------

    async def list_models(
        self,
        provider_info: TransportProvider,
        path: str,
        *,
        timeout: float = 10.0,
    ) -> UpstreamResponse:
        """Read the account's model catalogue through one borrowed turn.

        The CLI has no listing command and the gateway never holds its token.
        One short turn is started with the relay in catalogue mode: the CLI
        signs its request as usual, the relay answers it locally and borrows
        its headers for ``GET /v1/models`` against the same upstream.  No
        model tokens are spent, and the process stops as soon as the read
        settles.

        Args:
            provider_info: The lane's resolved provider config.
            path: Unused.  The lane reads its upstream's own catalogue, and
                the path a config declares describes an HTTP host it never
                dials.
            timeout: A floor in seconds for the whole start-read-stop cycle.

        Returns:
            A 200 answer whose ``body`` holds the merged listing under
            ``data``, in the server's order.

        Raises:
            UpstreamConnectionError: The lane is signed out, the CLI failed to
                start, or the catalogue read failed.
        """
        provider_info = cast(CliProvider, provider_info)
        waiting = await self._awaiting_sign_in(provider_info)
        if waiting is not None:
            raise UpstreamConnectionError(waiting)
        limit = max(float(timeout), min(self._timeout, 90.0))
        body = {
            "max_tokens": 16,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "list the model catalogue"}],
                }
            ],
        }
        stream = await self._turn(provider_info, body, models=True)
        relay = stream.relay
        if relay is None:
            await stream.close()
            raise UpstreamConnectionError(
                "claude_cli: the turn started without a relay"
            )
        # The frames are written lazily, so the turn must be driven for the
        # CLI to send the request whose headers the relay borrows.  The drain
        # does not close the stream: closing it closes the relay, which would
        # cancel the catalogue read.  ``close()`` runs below, after the read.
        drain = asyncio.create_task(self._drain_turn(stream))
        try:
            try:
                entries = await asyncio.wait_for(relay.model_entries(), limit)
            except (TimeoutError, asyncio.TimeoutError) as exc:
                raise UpstreamConnectionError(
                    f"claude_cli: the model list did not answer within {int(limit)}s"
                ) from exc
            except RelayError as exc:
                raise UpstreamConnectionError(str(exc)) from exc
        finally:
            drain.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await drain
            await stream.close()
        return UpstreamResponse(
            status_code=200, body={"data": entries}, raw_content=b""
        )

    # -- turn ---------------------------------------------------------------

    async def _turn(
        self,
        provider_info: CliProvider,
        body: dict[str, Any],
        *,
        models: bool = False,
    ) -> _CliStream:
        """Wait for a process slot, then start one CLI process.

        A turn beyond the provider's ``processes`` option waits here; it does not
        fail.  The slot passes to the process and is released when the turn's
        stream closes.

        Args:
            provider_info: The lane's resolved provider config.
            body: The target-format request body.
            models: Build the relay to read a catalogue instead of forwarding
                the turn.  The CLI still sends its one request, because its
                headers are the credential the catalogue read borrows.
        """
        try:
            options = parse_options(provider_info)
        except ClaudeOptionsError as exc:
            raise UpstreamConnectionError(str(exc)) from exc
        deadline, is_disconnected, _context = self._request_context()
        system, frames = build_frames(body)
        session_id = conversation_session_id(system, frames)
        if options.elastic:
            self._ensure_resource_monitor()
        global_limit = options.global_processes
        if self._hard_global_processes > 0:
            global_limit = (
                self._hard_global_processes
                if global_limit <= 0
                else min(global_limit, self._hard_global_processes)
            )
        global_pending = options.global_max_pending
        if self._hard_global_pending > 0:
            global_pending = (
                self._hard_global_pending
                if global_pending <= 0
                else min(global_pending, self._hard_global_pending)
            )
        queue_timeout = (
            self._default_queue_timeout
            if self._default_queue_timeout is not None
            else options.queue_timeout
        )
        permit = await self._admission.acquire(
            provider_info.config_name,
            limit=options.processes,
            global_limit=global_limit,
            max_pending=options.max_pending,
            global_max_pending=global_pending,
            timeout=queue_timeout,
            deadline=deadline,
            is_disconnected=is_disconnected,
            session=session_id,
            elastic=options.elastic,
        )
        try:
            return await self._start_turn(
                provider_info,
                options,
                body,
                permit,
                models=models,
                deadline=deadline,
                system=system,
                frames=frames,
                session_id=session_id,
            )
        except BaseException:
            permit.release()
            raise

    @staticmethod
    async def _reap_spawn(spawn_task: asyncio.Future[Any]) -> None:
        """Kill a child whose spawn raced a timeout or cancellation.

        The task is cancelled first; if it already produced a process, that
        process is signalled so no child outlives the turn that owned it.
        """
        if not spawn_task.done():
            spawn_task.cancel()
        process = None
        with contextlib.suppress(BaseException):
            process = await spawn_task
        if process is None:
            return
        with contextlib.suppress(Exception):
            await _signal_tree(process, force=True)
            await process.wait()

    async def _start_turn(
        self,
        provider_info: CliProvider,
        options: ClaudeOptions,
        body: dict[str, Any],
        permit: _Permit,
        *,
        models: bool = False,
        deadline: float | None = None,
        system: str = "",
        frames: list[dict[str, Any]] | None = None,
        session_id: str = "",
    ) -> _CliStream:
        """Start one CLI process and write the conversation to it."""
        started = time.monotonic()
        if deadline is not None and deadline <= started:
            # The wait consumed the request's whole budget.  Nothing has been
            # started, so this is a local queue timeout, not a 500.
            raise LaneSaturatedError(
                "claude_cli: the queue deadline expired before the turn started",
                provider=provider_info.config_name,
                scope="provider",
                timed_out=True,
            )
        spawn_started = time.monotonic()
        if frames is None:
            system, frames = build_frames(body)
            session_id = conversation_session_id(system, frames)
        workdir = tempfile.mkdtemp(prefix="llm-rosetta-claude-cli-")
        # The host prompt has two doors, and neither is the CLI's stdin system
        # role.  ``default_system`` appends it after the CLI's own prompt (the
        # file the CLI reads); ``system_reminder`` leaves the CLI prompt alone
        # and the relay prepends the text to the first user turn as a
        # ``<system-reminder>`` block.
        append_system = options.system_prompt == "default_system" and bool(
            system.strip()
        )
        reminder = system.strip() if options.system_prompt == "system_reminder" else ""
        system_path = os.path.join(workdir, "system.md") if append_system else None
        if system_path is not None:
            with open(system_path, "w", encoding="utf-8") as handle:
                handle.write(system)
        first_user = next(
            (
                frame["message"]["content"]
                for frame in frames
                if frame["type"] == "user"
            ),
            None,
        )
        extras = _native_body_extras(body)
        effort = _request_effort(extras)
        argv = _spawn_argv(
            options,
            session_id,
            system_path,
            str(body.get("model") or ""),
            os.path.join(workdir, "settings.json"),
            effort,
        )
        env = _spawn_env(options, inference=not models)
        max_tokens = _max_output_tokens(extras)
        if max_tokens is not None:
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_tokens)
        try:
            relay = Relay(
                options.upstream,
                timeout=self._timeout,
                rewrite=make_restorer(
                    body,
                    expected=len(frames),
                    first=first_user,
                    queried=frames[-1]["message"]["content"],
                    system_reminder=reminder,
                ),
                fallbacks=options.fallbacks,
                models=models,
            )
            relay_url = await relay.start()
        except RelayError as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            raise UpstreamConnectionError(str(exc)) from exc
        env["ANTHROPIC_BASE_URL"] = relay_url
        # A user settings file may set ``env.ANTHROPIC_BASE_URL`` itself, and
        # settings win over the process environment: the CLI would then call
        # its own host directly and the relay would see nothing.  ``--settings``
        # is the highest user-controlled layer, so the private file pins the
        # relay URL whatever the profile says.  The same layer carries the
        # request's generation contract: an empty extra body also clears any
        # value the user profile would otherwise inject.
        settings_env: dict[str, str] = {
            "ANTHROPIC_BASE_URL": relay_url,
            "CLAUDE_CODE_EXTRA_BODY": json.dumps(extras, ensure_ascii=False),
        }
        if max_tokens is not None:
            settings_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_tokens)
        with open(
            os.path.join(workdir, "settings.json"), "w", encoding="utf-8"
        ) as handle:
            json.dump({"env": settings_env}, handle)
        spawn_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            spawn_kwargs["start_new_session"] = True
            spawn_kwargs["limit"] = _STREAM_LIMIT
        # Spawn is part of admission: a process that cannot be exec'd within
        # the queue deadline must not consume a slot indefinitely.
        spawn = asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workdir,
            env=env,
            **spawn_kwargs,
        )
        remaining = None if deadline is None else deadline - time.monotonic()
        spawn_task = asyncio.ensure_future(spawn)
        try:
            if remaining is None:
                process = await spawn_task
            else:
                # wait_for returns a result when a cancelled spawn suppresses
                # cancellation and finishes late.  The request deadline still
                # wins: reap that child instead of starting an expired turn.
                done, _pending = await asyncio.wait(
                    {spawn_task}, timeout=max(0.0, remaining)
                )
                if spawn_task not in done:
                    raise asyncio.TimeoutError
                process = spawn_task.result()
                if deadline is not None and time.monotonic() >= deadline:
                    raise asyncio.TimeoutError
        except (TimeoutError, asyncio.TimeoutError) as exc:
            # The child may still have been created after the wait expired.
            # Do not leave it running without a permit owner.
            await self._reap_spawn(spawn_task)
            await relay.close()
            shutil.rmtree(workdir, ignore_errors=True)
            raise LaneSaturatedError(
                "claude_cli: the queue deadline expired while starting the CLI",
                provider=provider_info.config_name,
                scope="provider",
                timed_out=True,
            ) from exc
        except OSError as exc:
            await self._reap_spawn(spawn_task)
            await relay.close()
            shutil.rmtree(workdir, ignore_errors=True)
            raise UpstreamConnectionError(
                f"claude_cli: cannot start {argv[0]!r}: {exc}"
            ) from exc
        except BaseException:
            await self._reap_spawn(spawn_task)
            await relay.close()
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        spawn_ms = (time.monotonic() - spawn_started) * 1000
        cli = _CliProcess(process, workdir, relay, permit, self._resources)
        stream = _CliStream(
            cli,
            str(body.get("model") or ""),
            self._timeout,
            frames,
            provider_info,
            queue_ms=permit.queue_wait_ms,
            spawn_ms=spawn_ms,
            turn_started=started,
        )
        stream._stage_stats = self._timings
        return stream

    async def _drain_turn(self, stream: _CliStream) -> None:
        """Consume a turn's events without closing it.

        A catalogue read finishes the CLI's turn as soon as the relay answers
        it.  Closing the stream there would close the relay and cancel the
        read; the caller closes it once the read settles.
        """
        async for _event in stream:
            pass

    async def _collect(
        self, stream: _CliStream
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Consume the turn's stream and keep its whole-message facts."""
        try:
            async for _event in stream:
                pass
            return stream.folded_turn()
        finally:
            await stream.close()


def _is_synthetic_assistant(message: dict[str, Any] | None) -> bool:
    """Whether the CLI built *message* itself instead of returning the model's."""
    return isinstance(message, dict) and message.get("model") == "<synthetic>"


def _with_streamed_thinking(
    assistant: dict[str, Any] | None, streamed: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Give a whole ``assistant`` message the thinking its stream carried.

    The CLI's final ``assistant`` event omits ``thinking`` blocks, while the
    turn's stream events carry them.  When the two disagree, the streamed
    blocks are the complete answer and replace the message's content; the
    message's other fields (id, model, usage) are kept.  With no thinking on
    the stream, the whole message stays as the CLI emitted it.

    Args:
        assistant: The CLI's last whole ``assistant`` message, if any.
        streamed: The blocks assembled from the turn's stream events.

    Returns:
        The message to build the response from, or *assistant* unchanged.
    """
    if not streamed:
        return assistant
    if not any(
        isinstance(block, dict) and block.get("type") == "thinking"
        for block in streamed
    ):
        return assistant
    if assistant is None:
        return {"role": "assistant", "content": streamed}
    content = assistant.get("content")
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "thinking" for block in content
    ):
        return assistant
    return {**assistant, "content": streamed}


def _stop_details(
    result: dict[str, Any] | None, message: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The refusal details a turn carries, from the result or the message.

    An upstream refusal arrives as ``stop_reason: "refusal"`` plus a
    ``stop_details`` object naming the category and explanation.  The CLI
    reports the whole message on the stream path; a synthesised or folded
    response must carry the object too, or the client loses the reason.
    """
    for source in (result, message):
        if not isinstance(source, dict):
            continue
        details = source.get("stop_details")
        if isinstance(details, dict):
            return details
    return None


def _response_body(
    assistant: dict[str, Any] | None,
    result: dict[str, Any] | None,
    model: str,
    readings: list[Any] | None = None,
) -> UpstreamResponse:
    """Build one Messages response body from the turn's facts."""
    result = result or {}
    message = assistant or {}
    blocks = message.get("content")
    if not isinstance(blocks, list) or not blocks:
        text = str(result.get("result") or "")
        blocks = [{"type": "text", "text": text}] if text else []
    usage = _mapping(message.get("usage"))
    result_usage = _mapping(result.get("usage"))
    merged_usage = {**usage, **result_usage}
    body: dict[str, Any] = {
        "id": message.get("id") or f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": message.get("model") or model,
        "content": blocks,
        "stop_reason": result.get("stop_reason")
        or message.get("stop_reason")
        or _DEFAULT_STOP_REASON,
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(merged_usage.get("input_tokens") or 0),
            "output_tokens": int(merged_usage.get("output_tokens") or 0),
            **{
                key: merged_usage[key]
                for key in (
                    "cache_creation_input_tokens",
                    "cache_read_input_tokens",
                )
                if key in merged_usage
            },
        },
    }
    details = _stop_details(result, message)
    if details is not None:
        body["stop_details"] = details
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    return UpstreamResponse(
        status_code=200,
        body=body,
        raw_content=raw,
        meta=_lane_facts(result, readings or []),
    )


def _stderr_suffix(cli: _CliProcess) -> str:
    """The child's last stderr lines, when it wrote any."""
    tail = cli.stderr_tail()
    return f"; stderr: {tail}" if tail else ""
