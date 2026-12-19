"""The ``fim_bridge`` transport for the opt-in FIM Chat Completions prototype."""

from __future__ import annotations

from .transport import FIMBridgeTransport

#: Transport id to factory (the gateway reads this mapping when building lanes).
TRANSPORTS = {"fim_bridge": FIMBridgeTransport}

__all__ = ["TRANSPORTS", "FIMBridgeTransport"]
