"""The ``codex`` transport."""

from __future__ import annotations

from .transport import CodexTransport

#: Transport id to factory.  The gateway reads this mapping when it builds a
#: lane; each factory accepts ``timeout=`` and returns an ``UpstreamTransport``.
TRANSPORTS = {"codex": CodexTransport}

__all__ = ["TRANSPORTS", "CodexTransport"]
