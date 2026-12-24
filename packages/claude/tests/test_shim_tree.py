"""The claude extension's shim tree after the ACP lane was removed.

The tree is data, not importable code: parse the YAML and assert the facts the
gateway reads (shim names, the quota probe and the command it runs).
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


def test_the_leaf_keeps_its_name_and_declares_the_usage_probe():
    """The shim name stays ``claude--messages``; quota rides on ``get_usage``."""
    leaf = _yaml(_LEAF)

    assert leaf["name"] == "claude--messages"
    assert leaf["model_type"] == "llm"
    assert leaf["format"] == "messages"
    quota = leaf["quota"]
    assert quota["probe"] == "claude-get-usage"
    argv = quota["local"]["argv"]
    assert argv[0:2] == ["sh", "-c"]
    command = argv[2]
    assert "{acp_argv0}" in command
    assert "{acp_home}/claude" in command
    assert "get_usage" in command
    assert '"type":"control_response"' in command
    assert "unset ANTHROPIC_API_KEY" in command
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in command
    assert 0 < quota["local"]["timeout"] <= 30


def test_the_shim_loader_reads_the_command():
    """Core's loader uses a vendored parser: pin the shape it must see.

    A ``>-`` block scalar inside ``argv`` is mis-read by that parser, so the
    command must stay a plain scalar on one line.
    """
    from llm_rosetta._vendor.yaml import load as loader_yaml

    leaf = loader_yaml(_LEAF.read_text(encoding="utf-8"))
    local = leaf["quota"]["local"]

    assert len(local["argv"]) == 3
    assert local["argv"][2].startswith("unset ANTHROPIC_API_KEY")
    assert local["argv"][2].endswith('grep -m1 \'"type":"control_response"\'')
    assert local["timeout"] == 20


def test_the_probe_ships_beside_the_leaf():
    quota_module = _FOLDER / "llm" / "quota.py"

    assert quota_module.is_file()
    assert 'id = "claude-get-usage"' in quota_module.read_text(encoding="utf-8")


def test_external_cli_pin_and_minimum_are_distinct():
    """New installs use the canaried CLI; older compatible installs remain valid."""
    plugin = _yaml(_FOLDER / "plugin.yaml")
    program = plugin["external"][0]

    assert program["minimum"] == "2.1.299"
    assert program["install"]["version"] == "2.1.356"
    assert program["install"]["npm"] == "@anthropic-ai/claude-code"
    assert "ext install-cli claude" in program["install_hint"]


def test_quota_probe_preserves_auth_and_disables_only_optional_traffic():
    """Usage reading keeps its own login and does not opt out of inference."""
    command = _yaml(_LEAF)["quota"]["local"]["argv"][2]

    assert command.startswith(
        "unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL"
    )
    assert "CLAUDE_CONFIG_DIR=" in command
    assert "get_usage" in command
    assert "DISABLE_TELEMETRY" not in command
    assert "DISABLE_AUTOUPDATER" not in command
    # The quota command's existing unset list is unchanged; no broad
    # nonessential-traffic opt-out is added to it.
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in command


def test_the_manifest_and_project_versions_agree():
    plugin = _yaml(_FOLDER / "plugin.yaml")
    text = (_FOLDER / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == plugin["version"]


def test_the_package_version_agrees_with_the_manifest():
    from llm_rosetta_ext.claude import __version__

    plugin = _yaml(_FOLDER / "plugin.yaml")

    assert __version__ == plugin["version"]


def test_the_reasoning_policy_mirrors_the_anthropic_shim():
    """The CLI's upstream is the same Messages API, so the policy must match.

    ``unsigned_blocks: preserve`` is the part that matters in history: a
    foreign reasoning block has no Anthropic signature, and sending it as an
    unsigned ``thinking`` block is a 400 (#954).  The rest of the block
    (thinking modes, effort, per-model overrides) is Anthropic's own support
    matrix; a core change there is a prompt to update this leaf.
    """
    import llm_rosetta

    builtin = (
        Path(llm_rosetta.__file__).resolve().parent
        / "shims"
        / "builtin"
        / "anthropic"
        / "llm"
        / "provider.yaml"
    )
    assert builtin.is_file(), builtin
    assert _yaml(_LEAF)["reasoning"] == _yaml(builtin)["reasoning"]
