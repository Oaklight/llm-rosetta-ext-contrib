"""Default gateway config path for the claude extension."""
from __future__ import annotations
from pathlib import Path
import os

def default_config_path() -> str | None:
    env = os.environ.get("LLM_ROSETTA_CONFIG")
    if env:
        return env
    # Let the gateway resolve its default; passing None omits --config.
    return None
