"""Extension transports: ``fim_bridge`` (FIM prototype) and ``copilot_http``
(native chat lane with body-dependent Copilot headers)."""

from __future__ import annotations

from .transport import CopilotHTTPTransport, FIMBridgeTransport

#: Transport id to factory (the gateway reads this mapping when building lanes).
TRANSPORTS = {
    "fim_bridge": FIMBridgeTransport,
    "copilot_http": CopilotHTTPTransport,
}

__all__ = [
    "TRANSPORTS",
    "CopilotHTTPTransport",
    "FIMBridgeTransport",
]
