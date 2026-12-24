"""The relay's per-turn CPU: one TLS context, one pass over the history.

A turn used to build a verifying TLS context per forward (a full CA-bundle
read) and, with fallbacks configured, parse and serialise the whole history
twice.  The bytes that reach the upstream must not change.
"""

from __future__ import annotations

import json
import os
import ssl
from pathlib import Path
from typing import Any

import pytest

from llm_rosetta_ext.claude.transport import relay as relay_module
from llm_rosetta_ext.claude.transport.relay import Relay

_FALLBACKS = ("claude-opus-5-5", "claude-sonnet-5-5")


@pytest.fixture(autouse=True)
def _fresh_contexts():
    relay_module._tls_context.cache_clear()
    yield
    relay_module._tls_context.cache_clear()


class TestSharedTlsContext:
    def test_turns_share_one_context(self, monkeypatch):
        built: list[ssl.SSLContext] = []
        real = ssl.create_default_context

        def counting(*args: Any, **kwargs: Any) -> ssl.SSLContext:
            built.append(real(*args, **kwargs))
            return built[-1]

        monkeypatch.setattr(relay_module.ssl, "create_default_context", counting)

        first = relay_module._default_tls_context()
        second = relay_module._default_tls_context()

        assert first is second
        assert len(built) == 1
        assert first.verify_mode == ssl.CERT_REQUIRED
        assert first.check_hostname is True

    def test_a_changed_bundle_variable_builds_a_new_context(
        self, monkeypatch, tmp_path: Path
    ):
        one, two = tmp_path / "one.pem", tmp_path / "two.pem"
        one.write_text("", encoding="utf-8")
        two.write_text("", encoding="utf-8")

        monkeypatch.setenv("SSL_CERT_FILE", str(one))
        first = relay_module._default_tls_context()
        monkeypatch.setenv("SSL_CERT_FILE", str(two))
        second = relay_module._default_tls_context()
        monkeypatch.setenv("SSL_CERT_FILE", str(one))

        assert first is not second
        assert relay_module._default_tls_context() is first

    def test_a_bundle_replaced_in_place_is_read_again(
        self, monkeypatch, tmp_path: Path
    ):
        bundle = tmp_path / "bundle.pem"
        bundle.write_text("", encoding="utf-8")
        monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
        first = relay_module._default_tls_context()

        bundle.write_text("# refreshed\n", encoding="utf-8")
        os.utime(bundle, ns=(1_000_000_000, 2_000_000_000))

        assert relay_module._default_tls_context() is not first


def _relay(rewrite=None, fallbacks=()) -> Relay:
    return Relay("http://127.0.0.1:9", rewrite=rewrite, fallbacks=fallbacks)


def _two_passes(relay: Relay, body: bytes) -> bytes:
    """What the relay forwarded before: the rewrite, then the fallbacks."""
    return relay._with_fallbacks(relay._rewritten(body))


def _drop_first(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "messages": payload["messages"][1:]}


def _boom(payload: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("a rewrite must never fail a turn")


_CASES: dict[str, tuple[Any, bytes]] = {
    "plain": (
        _drop_first,
        json.dumps(
            {"model": "m", "messages": [{"role": "user", "content": "a"}] * 3}
        ).encode(),
    ),
    "non-ascii": (
        _drop_first,
        json.dumps(
            {
                "model": "m",
                "messages": [{"role": "user", "content": "héllo 世界 🙂"}] * 2,
            },
            ensure_ascii=False,
        ).encode("utf-8"),
    ),
    "caller fallbacks win": (
        _drop_first,
        json.dumps(
            {
                "model": "m",
                "fallbacks": [{"model": "x"}],
                "messages": [{"role": "user", "content": "a"}] * 2,
            }
        ).encode(),
    ),
    "empty fallbacks list is replaced": (
        _drop_first,
        json.dumps(
            {
                "model": "m",
                "fallbacks": [],
                "messages": [{"role": "user", "content": "a"}] * 2,
            }
        ).encode(),
    ),
    "rewrite returns its input": (
        lambda payload: payload,
        json.dumps({"model": "m", "messages": []}).encode(),
    ),
    "rewrite raises": (_boom, json.dumps({"model": "m", "messages": []}).encode()),
    "rewrite returns a non-mapping": (lambda payload: [payload], b'{"model":"m"}'),
    "unparseable body": (_drop_first, b"not json"),
    "non-object body": (_drop_first, b"[1, 2]"),
    "empty body": (_drop_first, b""),
}


class TestOnePassBody:
    @pytest.mark.parametrize("name", sorted(_CASES))
    def test_the_bytes_match_the_two_pass_result(self, name: str):
        rewrite, body = _CASES[name]

        assert _relay(rewrite, _FALLBACKS)._forwarded_body(body) == _two_passes(
            _relay(rewrite, _FALLBACKS), body
        )

    @pytest.mark.parametrize("name", sorted(_CASES))
    def test_without_fallbacks_only_the_rewrite_applies(self, name: str):
        rewrite, body = _CASES[name]
        relay = _relay(rewrite)

        assert relay._forwarded_body(body) == _relay(rewrite)._rewritten(body)

    def test_the_restored_flag_is_still_set(self):
        relay = _relay(_drop_first, _FALLBACKS)
        relay._forwarded_body(_CASES["plain"][1])

        assert relay._restored is True

    def test_history_is_serialised_once(self, monkeypatch):
        dumps = []
        real = json.dumps

        def counting(*args: Any, **kwargs: Any) -> str:
            dumps.append(1)
            return real(*args, **kwargs)

        monkeypatch.setattr(relay_module.json, "dumps", counting)
        _relay(_drop_first, _FALLBACKS)._forwarded_body(_CASES["plain"][1])

        assert len(dumps) == 1
