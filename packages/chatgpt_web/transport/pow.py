"""Proof-of-work and Turnstile tokens the ChatGPT web sentinel asks for.

The web app proves it is a browser before ``POST /backend-api/conversation``:
it posts a ``p`` token to ``/backend-api/sentinel/chat-requirements``, answers
the returned proof-of-work challenge with a SHA3-512 search over a JSON
browser-environment payload, and (when the endpoint asks) evaluates a small
Turnstile bytecode program over an obfuscated token list.  These routines port
that client side; none of it is an official, stable interface.

Every value here is reverse-engineered from the public web client's own
requests (the same shape open-source web clients implement).  When the web
client changes its challenge format, these functions are what to update.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import random
import time
import uuid
from typing import Any

_MAX_POW_ITERATIONS = 500_000
_POW_CORES = (8, 16, 24, 32)
_POW_SCRIPTS = (
    "https://cdn.oaistatic.com/_next/static/cXh69klOLzS0Gy2joLDRS/"
    "_ssgManifest.js?dpl=453ebaec0d44c2decab71692e1bfe39be35a24b3",
)
_POW_DPL = "prod-f501fe933b3edf57aea882da888e1a544df99840"
_POW_NAVIGATOR = (
    "webdriver\u2212false",
    "hardwareConcurrency\u221232",
    "language\u2212en-US",
)
_POW_DOCUMENT = ("location",)
_POW_WINDOW = ("window", "document", "navigator")


def _go_float(value: float) -> str:
    """Format a float roughly the way Go's ``%v`` does."""
    if math.isfinite(value) and value == int(value) and abs(value) < 1e16:
        return str(int(value))
    return repr(value)


def _pow_config(user_agent: str) -> list[Any]:
    now = time.time()
    struct = time.gmtime(now - 5 * 3600)
    parse_time = (
        time.strftime("%a %b %d %Y %H:%M:%S", struct)
        + " GMT-0500 (Eastern Standard Time)"
    )
    perf = float(time.time_ns() / 1e6)
    cores = random.choice(_POW_CORES)
    cores2 = random.choice(_POW_CORES)
    return [
        cores + 1920 + 1080,
        parse_time,
        4294705152,
        0,
        user_agent,
        random.choice(_POW_SCRIPTS),
        _POW_DPL,
        "en-US",
        "en-US,es-US,en,es",
        0,
        random.choice(_POW_NAVIGATOR),
        random.choice(_POW_DOCUMENT),
        random.choice(_POW_WINDOW),
        perf,
        str(uuid.uuid4()),
        "",
        cores2,
        time.time() * 1000.0 - perf,
    ]


def _static_parts(values: list[Any]) -> tuple[bytes, bytes, bytes]:
    part1 = json.dumps(values[:3], separators=(",", ":")).encode()
    part1 = part1[:-1] + b","
    mid = json.dumps(values[4:9], separators=(",", ":")).encode()
    part2 = b"," + mid[1:-1] + b","
    tail = json.dumps(values[10:], separators=(",", ":")).encode()
    part3 = b"," + tail[1:]
    return part1, part2, part3


def generate_pow_answer(
    seed: str, difficulty: str, user_agent: str
) -> tuple[str, bool]:
    """Return ``(answer, solved)`` for one challenge.

    ``answer`` is base64 of the JSON payload whose SHA3-512 with *seed* has a
    prefix at or below ``difficulty`` (hex).  On failure the fallback answer
    the web client also uses is returned with ``solved=False``.
    """
    try:
        target = bytes.fromhex(difficulty)
    except ValueError:
        target = b""
    diff_len = len(difficulty)
    fallback = "wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D" + base64.b64encode(
        (json.dumps(seed)).encode("utf-8")
    ).decode("ascii")
    if not target or diff_len > 64:
        return fallback, False
    seed_bytes = seed.encode("utf-8")
    part1, part2, part3 = _static_parts(_pow_config(user_agent))
    for i in range(_MAX_POW_ITERATIONS):
        payload = part1 + str(i).encode() + part2 + str(i >> 1).encode() + part3
        encoded = base64.b64encode(payload)
        digest = hashlib.sha3_512(seed_bytes + encoded).digest()
        if digest[:diff_len] <= target:
            return encoded.decode("ascii"), True
    return fallback, False


def _random_seed() -> str:
    bits = int.from_bytes(os.urandom(8), "big")
    value = _struct_unpack(bits)
    return _go_float(value)


def _struct_unpack(bits: int) -> float:
    import struct

    return struct.unpack(">d", bits.to_bytes(8, "big"))[0]


def requirements_token(user_agent: str) -> str:
    """The ``p`` value posted to ``/backend-api/sentinel/chat-requirements``."""
    answer, _ = generate_pow_answer(_random_seed(), "0fffff", user_agent)
    return "gAAAAAC" + answer


def answer_token(seed: str, difficulty: str, user_agent: str) -> str | None:
    """The proof token for the challenge the sentinel returned, or ``None``."""
    answer, solved = generate_pow_answer(seed, difficulty, user_agent)
    if not solved:
        return None
    return "gAAAAAB" + answer


# ---------------------------------------------------------------------------
# Turnstile bytecode interpreter
# ---------------------------------------------------------------------------


class _OrderedMap:
    """The small map object ``window.Object.create()`` answers."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    def add(self, key: str, value: Any) -> None:
        self._data[key] = value

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"OrderedMap({self._data!r})"


class _State:
    def __init__(self) -> None:
        self.start = time.monotonic()
        self.result = ""


def _to_bytes(text: str) -> bytes:
    try:
        return text.encode("latin-1")
    except UnicodeEncodeError:
        return text.encode("utf-8")


def _from_bytes(data: bytes) -> str:
    return data.decode("latin-1")


def xor_string(text: str, key: str) -> str:
    if not key:
        return text
    tb = _to_bytes(text)
    kb = _to_bytes(key)
    out = bytes(b ^ kb[i % len(kb)] for i, b in enumerate(tb))
    return _from_bytes(out)


def _turnstile_str(value: Any) -> str:
    special = {
        "window.Math": "[object Math]",
        "window.Reflect": "[object Reflect]",
        "window.performance": "[object Performance]",
        "window.localStorage": "[object Storage]",
        "window.Object": "function Object() { [native code] }",
        "window.Reflect.set": "function set() { [native code] }",
        "window.performance.now": "function () { [native code] }",
        "window.Object.create": "function create() { [native code] }",
        "window.Object.keys": "function keys() { [native code] }",
        "window.Math.random": "function random() { [native code] }",
    }
    if value is None:
        return "undefined"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, int):
            return str(value)
        if math.isfinite(value) and value == int(value):
            return str(int(value))
        return _go_float(value)
    if isinstance(value, str):
        return special.get(value, value)
    if isinstance(value, (list, tuple)):
        return ",".join(_turnstile_str(item) for item in value)
    if isinstance(value, _OrderedMap):
        return (
            "["
            + ", ".join(f"{k}:{_turnstile_str(v)}" for k, v in value._data.items())
            + "]"
        )
    if callable(value):
        return "function () { [native code] }"
    return str(value)


def _slot_id(args: list[Any], i: int) -> int:
    if i >= len(args):
        return 0
    value = args[i]
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


def _slot_arg(process: dict[int, Any], args: list[Any], i: int) -> Any:
    if i >= len(args):
        return None
    value = args[i]
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        return process.get(int(value))
    return value


def _init_process(token_list: list[Any], p: str, state: _State) -> dict[int, Any]:
    process: dict[int, Any] = {}

    def op1(args, proc, st):
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        proc[e] = xor_string(_turnstile_str(proc.get(e)), _turnstile_str(proc.get(t)))

    def op2(args, proc, st):
        e = _slot_id(args, 0)
        if len(args) >= 2:
            proc[e] = args[1]

    def op3(args, proc, st):
        e = _slot_id(args, 0)
        st.result = base64.b64encode(_to_bytes(_turnstile_str(proc.get(e)))).decode()

    def op5(args, proc, st):
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        current = proc.get(e)
        incoming = proc.get(t)
        if isinstance(current, list):
            proc[e] = current + [incoming]
            return
        if isinstance(current, (str, int, float)) and not isinstance(current, bool):
            proc[e] = _turnstile_str(current) + _turnstile_str(incoming)
            return
        if isinstance(incoming, (str, int, float)) and not isinstance(incoming, bool):
            proc[e] = _turnstile_str(current) + _turnstile_str(incoming)
            return
        proc[e] = "NaN"

    def op6(args, proc, st):
        e, t, n = _slot_id(args, 0), _slot_id(args, 1), _slot_id(args, 2)
        tv = proc.get(t) if isinstance(proc.get(t), str) else ""
        nv = proc.get(n) if isinstance(proc.get(n), str) else ""
        value = f"{tv}.{nv}"
        proc[e] = (
            "https://chatgpt.com/" if value == "window.document.location" else value
        )

    def op7(args, proc, st):
        e = _slot_id(args, 0)
        target = proc.get(e)
        values = [_slot_arg(proc, args, i) for i in range(1, len(args))]
        if isinstance(target, str):
            if target == "window.Reflect.set" and len(values) >= 3:
                obj = values[0]
                if isinstance(obj, _OrderedMap):
                    obj.add(_turnstile_str(values[1]), values[2])
        elif callable(target):
            target(args[1:], proc, _State())

    def op8(args, proc, st):
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        proc[e] = proc.get(t)

    def op14(args, proc, st):
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        try:
            proc[e] = json.loads(_turnstile_str(proc.get(t)))
        except (ValueError, TypeError):
            pass

    def op15(args, proc, st):
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        proc[e] = json.dumps(proc.get(t), separators=(",", ":"))

    def op17_factory(st):
        def op17(args, proc, state):
            e = _slot_id(args, 0)
            t = _slot_id(args, 1)
            target = proc.get(t) if isinstance(proc.get(t), str) else ""
            if target == "window.performance.now":
                elapsed = (time.monotonic() - st.start) * 1000.0
                proc[e] = elapsed + random.random() / 1e6
            elif target == "window.Object.create":
                proc[e] = _OrderedMap()
            elif target == "window.Object.keys":
                if len(args) >= 3 and _slot_arg(proc, args, 2) == "window.localStorage":
                    proc[e] = [
                        "STATSIG_LOCAL_STORAGE_INTERNAL_STORE_V4",
                        "STATSIG_LOCAL_STORAGE_STABLE_ID",
                        "client-correlated-secret",
                        "oai/apps/capExpiresAt",
                        "oai-did",
                        "STATSIG_LOCAL_STORAGE_LOGGING_REQUEST",
                        "UiState.isNavigationCollapsed.1",
                    ]
            elif target == "window.Math.random":
                proc[e] = random.random()

        return op17

    def op18(args, proc, st):
        e = _slot_id(args, 0)
        try:
            decoded = base64.b64decode(_turnstile_str(proc.get(e)), validate=True)
        except (ValueError, TypeError):
            return
        proc[e] = _from_bytes(decoded)

    def op19(args, proc, st):
        e = _slot_id(args, 0)
        proc[e] = base64.b64encode(_to_bytes(_turnstile_str(proc.get(e)))).decode()

    def op20(args, proc, st):
        if len(args) < 3:
            return
        e, t, n = _slot_id(args, 0), _slot_id(args, 1), _slot_id(args, 2)
        if _turnstile_str(proc.get(e)) == _turnstile_str(proc.get(t)):
            target = proc.get(n)
            if callable(target):
                target(args[3:], proc, _State())

    def op21(args, proc, st):
        return None

    def op23(args, proc, st):
        if len(args) < 2:
            return
        e, t = _slot_id(args, 0), _slot_id(args, 1)
        if proc.get(e) is None:
            return
        target = proc.get(t)
        if callable(target):
            target(args[2:], proc, _State())

    def op24(args, proc, st):
        e, t, n = _slot_id(args, 0), _slot_id(args, 1), _slot_id(args, 2)
        tv = proc.get(t) if isinstance(proc.get(t), str) else ""
        nv = proc.get(n) if isinstance(proc.get(n), str) else ""
        proc[e] = f"{tv}.{nv}"

    process[1] = op1
    process[2] = op2
    process[3] = op3
    process[5] = op5
    process[6] = op6
    process[7] = op7
    process[8] = op8
    process[14] = op14
    process[15] = op15
    process[17] = op17_factory(state)
    process[18] = op18
    process[19] = op19
    process[20] = op20
    process[21] = op21
    process[23] = op23
    process[24] = op24
    process[9] = token_list
    process[10] = "window"
    process[16] = p
    return process


def solve_turnstile_token(dx: str, p: str) -> str:
    """Evaluate the sentinel's Turnstile program, or return ``""``."""
    if not dx:
        return ""
    try:
        decoded = base64.b64decode(dx, validate=True)
    except (ValueError, TypeError):
        return ""
    xored = xor_string(decoded.decode("latin-1"), p)
    try:
        token_list = json.loads(_to_bytes(xored).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return ""
    if not isinstance(token_list, list):
        return ""
    state = _State()
    process = _init_process(token_list, p, state)
    for token in token_list:
        if not isinstance(token, list) or not token:
            continue
        opcode_id = _slot_id(token, 0)
        fn = process.get(opcode_id)
        if not callable(fn):
            continue
        try:
            fn(token[1:], process, state)
        except Exception:  # noqa: BLE001 - the VM swallows one bad instruction
            continue
    return state.result
