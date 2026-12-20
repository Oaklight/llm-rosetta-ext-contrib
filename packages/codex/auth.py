"""Codex CLI credential reuse — the plan lane's upstream credential.

This lane does not run its own sign-in.  It borrows the credential the
Codex CLI keeps for the user's own ChatGPT plan: ``$CODEX_HOME/auth.json``
(default ``~/.codex/auth.json``).  The file is read on every request, never
written, and never refreshed: refresh belongs to the Codex CLI, which owns
the rotating refresh token.  An expired access token is an error that names
the fix (``codex login`` or any Codex command), never a silent refresh.

The same file carries three shapes in the wild:

* the current one: ``{"tokens": {"access_token", "refresh_token",
  "account_id", "id_token"}, ...}`` — a ChatGPT plan sign-in;
* ``{"OPENAI_API_KEY": "sk-..."}`` — an API-key login: refused, with a
  pointer to the API lane;
* anything else: refused as unreadable.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from pathlib import Path
from typing import Any

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    BaseAuthExchange,
    InteractiveSetupRequired,
)

ENV_HOME = "CODEX_HOME"
AUTH_FILE = "auth.json"
_AUTH_CLAIM = "https://api.openai.com/auth"


def codex_home() -> Path:
    home = os.environ.get(ENV_HOME)
    return Path(home) if home else Path.home() / ".codex"


def auth_path() -> Path:
    return codex_home() / AUTH_FILE


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode the payload of a JWT without verifying it (local read only)."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1]
    try:
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
    except (ValueError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _parse(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise InteractiveSetupRequired(
            f"no Codex sign-in at {path}; this lane uses the Codex CLI's own "
            "credential — run `codex login` first"
        ) from None
    except OSError as exc:
        raise AuthExchangeError(
            f"the Codex credential at {path} is not readable: {exc}"
        ) from exc
    try:
        doc = json.loads(raw)
    except ValueError:
        raise AuthExchangeError(
            f"the Codex credential at {path} is not valid JSON"
        ) from None
    if not isinstance(doc, dict):
        raise AuthExchangeError(f"the Codex credential at {path} is not an object")
    return doc


def _tokens(doc: dict[str, Any], path: Path) -> dict[str, Any]:
    tokens = doc.get("tokens")
    if not isinstance(tokens, dict):
        if isinstance(doc.get("OPENAI_API_KEY"), str) and doc["OPENAI_API_KEY"]:
            raise AuthExchangeError(
                "the Codex CLI is signed in with an API key, not a ChatGPT plan; "
                "use the openai--open_responses lane (OPENAI_API_KEY) for API access"
            )
        raise AuthExchangeError(
            f"the Codex credential at {path} carries no tokens; run `codex login`"
        )
    access = tokens.get("access_token")
    if not isinstance(access, str) or not access:
        raise AuthExchangeError(
            f"the Codex credential at {path} carries no access token"
        )
    return tokens


def _access_token(path: Path) -> tuple[str, dict[str, Any]]:
    tokens = _tokens(_parse(path), path)
    access = tokens["access_token"]
    claims = _jwt_claims(access)
    exp = claims.get("exp")
    if isinstance(exp, (int, float)) and float(exp) <= time.time():
        raise InteractiveSetupRequired(
            "the Codex CLI's access token has expired; run any Codex command "
            "(or `codex login`) to renew it"
        )
    return access, tokens


def account_id_from(
    access_token: str, tokens: dict[str, Any] | None = None
) -> str | None:
    """The account id the Codex backend routes on.

    Prefer the id token / access token claim; the file's own ``account_id``
    field is the CLI's own copy and agrees when both exist.
    """
    claims = _jwt_claims(access_token)
    auth = claims.get("https://api.openai.com/auth")
    if isinstance(auth, dict):
        account = auth.get("chatgpt_account_id")
        if isinstance(account, str) and account:
            return account
    if isinstance(tokens, dict):
        account = tokens.get("account_id")
        if isinstance(account, str) and account:
            return account
    return None


class CodexCliAuth(BaseAuthExchange):
    """Serve the Codex CLI's own sign-in as this lane's credential."""

    kind = "oauth"
    consumes_key = False

    def needs_interactive_setup(self, ctx: AuthContext) -> bool:
        try:
            _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return True
        return False

    async def credential(self, ctx: AuthContext) -> str:
        # Read per call: the CLI rotates the file, and reading it is cheap.
        return await asyncio.to_thread(lambda: _access_token(auth_path())[0])

    def account_id(self, ctx: AuthContext) -> str | None:
        try:
            token, tokens = _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        return account_id_from(token, tokens)

    def describe(self, ctx: AuthContext) -> dict[str, Any] | None:
        try:
            token, tokens = _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        claims = _jwt_claims(token)
        exp = claims.get("exp")
        auth = claims.get("https://api.openai.com/auth")
        plan = auth.get("chatgpt_plan_type") if isinstance(auth, dict) else None
        return {
            "connected": True,
            "account_id": account_id_from(token, tokens),
            "plan": plan if isinstance(plan, str) else None,
            "expires_at": float(exp) if isinstance(exp, (int, float)) else None,
        }


EXCHANGE = CodexCliAuth()
