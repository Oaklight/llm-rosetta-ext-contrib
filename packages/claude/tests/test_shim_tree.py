"""The claude extension's shim tree after the ACP lane was removed.

The tree is data, not importable code: parse the YAML and assert the facts the
gateway reads (the shim name and the manifest's declarations).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_FOLDER = Path(__file__).resolve().parents[1]
_LEAF = _FOLDER / "llm" / "provider.yaml"


def _yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_only_the_direct_cli_lane_is_declared():
    """The ACP leaf is gone and the manifest names one shim."""
    assert not (_FOLDER / "llm" / "acp").exists()
    plugin = _yaml(_FOLDER / "plugin.yaml")

    assert plugin["provides"]["shims"] == ["claude--messages"]
    assert plugin["provides"]["transports"] == ["claude_cli"]


def test_the_leaf_keeps_its_name():
    """The shim name stays ``claude--messages`` at the one-lane tree path."""
    leaf = _yaml(_LEAF)

    assert leaf["name"] == "claude--messages"
    assert leaf["model_type"] == "llm"
    assert leaf["format"] == "messages"


def test_the_manifest_and_project_versions_agree():
    plugin = _yaml(_FOLDER / "plugin.yaml")
    text = (_FOLDER / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == plugin["version"]
