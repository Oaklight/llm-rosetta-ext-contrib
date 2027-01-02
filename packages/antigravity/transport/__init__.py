"""The ``antigravity_acp`` transport: agy 1.6.x over ACP."""

from __future__ import annotations

from .transport import AgyAcpTransport

#: The transport ids this extension provides, as the gateway reads them.
TRANSPORTS = {"antigravity_acp": AgyAcpTransport}

__all__ = ["TRANSPORTS", "AgyAcpTransport"]
