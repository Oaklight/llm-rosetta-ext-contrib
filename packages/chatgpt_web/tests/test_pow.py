"""PoW and Turnstile helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import struct

from llm_rosetta_ext.chatgpt_web.transport import pow as pow_module
from llm_rosetta_ext.chatgpt_web.transport.pow import (
    answer_token,
    generate_pow_answer,
    requirements_token,
    solve_turnstile_token,
    xor_string,
)


def test_pow_answer_verifies_against_the_challenge():
    answer, solved = generate_pow_answer("seed-1", "ffffffffffffffff", "ua/1")
    assert solved is True
    raw = base64.b64decode(answer)
    digest = hashlib.sha3_512(b"seed-1" + answer.encode()).digest()
    target = bytes.fromhex("ffffffffffffffff")
    assert digest[: len(target)] <= target
    # The payload is the browser-environment array the web client sends.
    assert json.loads(raw)[4] == "ua/1"


def test_answer_token_is_prefixed_and_none_when_unsolved(monkeypatch):
    assert answer_token("seed", "ffffffffffffffff", "ua").startswith("gAAAAAB")
    monkeypatch.setattr(
        pow_module, "generate_pow_answer", lambda s, d, u: ("fallback", False)
    )
    assert answer_token("seed", "0fffff", "ua") is None


def test_requirements_token_has_the_script_prefix():
    token = requirements_token("ua/1")
    assert token.startswith("gAAAAAC")
    assert token != "gAAAAAC"


def test_xor_string_round_trips():
    original = "hello turnstile"
    xored = xor_string(original, "key")
    assert xored != original
    assert xor_string(xored, "key") == original


def test_turnstile_solver_runs_a_synthetic_program():
    # A tiny program: slot 1 = "hello", result = base64(slot 1).
    program = [[2, 1, "hello"], [3, 1]]
    key = "p-key"
    xored = xor_string(json.dumps(program), key).encode("latin-1")
    dx = base64.b64encode(xored).decode("ascii")
    assert solve_turnstile_token(dx, key) == base64.b64encode(b"hello").decode()


def test_turnstile_solver_rejects_garbage():
    assert solve_turnstile_token("", "p") == ""
    assert solve_turnstile_token("!!!not-base64!!!", "p") == ""
    assert solve_turnstile_token(base64.b64encode(b"not json").decode(), "p") == ""


def test_random_seed_covers_double_space():
    for _ in range(20):
        seed = pow_module._random_seed()
        value = float(seed)
        assert struct.pack(">d", value)
