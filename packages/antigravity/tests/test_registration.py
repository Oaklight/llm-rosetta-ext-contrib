"""What the Antigravity shim declares.

Ported from llm-rosetta tests/gateway/test_antigravity_shim.py
``TestWhatTheShimDeclares`` (#1660 S7).  Shim facts are read from the contrib
copy, registered alone.
"""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_shim

SHIM = "antigravity--acp"


@pytest.fixture(autouse=True)
def _registered(register):
    register("antigravity")


def shim():
    loaded = get_shim(SHIM)
    assert loaded is not None
    return loaded


class TestWhatTheShimDeclares:
    def test_it_is_a_prompt_lane_on_the_acp_format(self):
        profile = shim()

        assert profile.format == "acp"
        assert profile.model_type == "llm"

    def test_the_transport_and_the_agent_command_are_declared(self):
        connection = shim().connection

        assert connection.transport == "antigravity_acp"
        assert connection.transport_options["argv"] == ["agy", "acp"]
        assert connection.transport_options["home"] == "{lane_home}"
        assert connection.transport_options["harden"] is True
        assert connection.acp_env == {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}

    def test_the_extension_ships_its_own_transport(self):
        from llm_rosetta_ext.antigravity.transport import TRANSPORTS

        assert set(TRANSPORTS) == {"antigravity_acp"}

    def test_the_quota_probe_uses_the_usage_subcommand(self):
        from llm_rosetta.api import get_shim

        quota = get_shim(SHIM).quota
        assert quota is not None
        assert quota.local_argv == (
            "agy",
            "--gemini_dir",
            "{lane_home}",
            "usage",
            "--output-format",
            "json",
        )

    def test_it_declares_no_credential_of_its_own(self):
        """``agy`` owns the Google token; the gateway must not hold one."""
        connection = shim().connection

        assert connection.keyless is True
        assert not connection.api_key_env

    def test_the_lane_does_not_pin_a_shared_profile(self):
        """The gateway names a per-lane home; the shim must not fix one."""
        env = shim().connection.acp_env
        assert set(env) == {"AGY_CLI_DISABLE_AUTO_UPDATE"}
        assert "{lane_home}" not in env.values()

    def test_built_in_tools_are_disabled_by_the_profile_and_the_session(self):
        """The transport hardens on disk and passes disabledTools per session."""
        assert shim().connection.acp_session_meta is None

    def test_the_vendor_title_names_the_product(self):
        """Antigravity's vendor title names the product, not the directory."""
        assert shim().group_label == "Google (Antigravity)"
