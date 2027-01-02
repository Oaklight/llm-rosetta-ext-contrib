"""The ``chatgpt_web`` transport."""

from __future__ import annotations

from .transport import ChatGPTWebTransport

#: Transport id to factory.  The gateway reads this mapping when it builds a
#: lane; each factory accepts ``timeout=`` and returns an ``UpstreamTransport``.
TRANSPORTS = {"chatgpt_web": ChatGPTWebTransport}

__all__ = ["TRANSPORTS", "ChatGPTWebTransport"]
