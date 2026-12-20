"""Microsoft Foundry: the shim declares the v1 route facts and no default host."""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_model_list_transform, get_shim

SHIM = "microsoft_foundry--chat_completions"


@pytest.fixture()
def _registered(register):
    register("microsoft_foundry")


def test_registers_as_chat_completions(_registered):
    shim = get_shim(SHIM)
    assert shim is not None
    assert shim.model_type == "llm"
    assert shim.format == "chat_completions"


def test_has_no_default_base_url(_registered):
    """The host is the operator's own resource, so nothing is guessed."""
    shim = get_shim(SHIM)
    assert shim.connection.base_url is None
    assert shim.connection.keyless is False


def test_key_goes_in_the_api_key_header(_registered):
    shim = get_shim(SHIM)
    assert shim.connection.auth_header == "api-key"


def test_discovery_reads_models_and_ships_no_hook(_registered):
    shim = get_shim(SHIM)
    assert shim.connection.models_path == "/models"
    assert get_model_list_transform(SHIM) is None


def test_hint_names_the_v1_route(_registered):
    shim = get_shim(SHIM)
    assert "/openai/v1" in shim.hint_msg["en"]
    assert "api-version" not in shim.connection.models_path
