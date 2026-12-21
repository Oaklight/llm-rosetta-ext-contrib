"""The extension folder, its shim tree and the Chat Completions lane."""

from __future__ import annotations

from pathlib import Path

import yaml
from llm_rosetta.api import get_shim, run_ext_check
from llm_rosetta.contracts.quota import resolve_probe
from llm_rosetta.pipeline import ConversionPipeline

_ROOT = Path(__file__).resolve().parents[1]
SHIM = "github_copilot--chat_completions"


def test_folder_passes_ext_check():
    assert run_ext_check(_ROOT, build=False) == 0


def test_shim_tree_is_canonical_and_migration_stable():
    from llm_rosetta.authoring.tree_contract import check_tree, plan_migration

    assert check_tree(_ROOT.parent, only=_ROOT.name) == []
    moves, notes = plan_migration(_ROOT.parent, only=_ROOT.name)
    assert moves == []
    assert notes == []


def test_metadata_is_experimental_and_names_the_shim():
    plugin = yaml.safe_load((_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    assert plugin["id"] == "github_copilot"
    assert plugin["maturity"] == "experimental"
    assert plugin["version"] == "0.1.0"
    assert plugin["tags"] == ["tier:subscription", "auth:device"]
    assert plugin["provides"]["shims"] == [
        "github_copilot--chat_completions",
        "github_copilot--fim_chat_completions",
        "github_copilot--embedding",
        "github_copilot--systemone",
        "github_copilot--openai_decisions",
    ]

    pyproject = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.1.0"' in pyproject
    assert 'requires-python = ">=3.10"' in pyproject


def test_leaf_declares_the_probe_and_bilingual_hint():
    leaf = yaml.safe_load(
        (_ROOT / "chat" / "llm" / "provider.yaml").read_text(encoding="utf-8")
    )
    assert leaf["name"] == SHIM
    assert leaf["model_type"] == "llm"
    assert leaf["format"] == "chat_completions"
    assert leaf["quota"] == {
        "probe": "github_copilot",
        "url": "https://api.github.com/copilot_internal/user",
        "interval": 300,
    }
    assert set(leaf["hint_msg"]) == {"en", "zh"}
    assert all(value.strip() for value in leaf["hint_msg"].values())


def test_no_secret_or_real_token_is_in_the_package():
    patterns = ("gho_", "ghu_", "ghp_", "github_pat_")
    for path in _ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in {".py", ".yaml", ".toml", ".md"}:
            continue
        if "tests" in path.parts:
            continue  # fake token prefixes appear as test needles there
        text = path.read_text(encoding="utf-8")
        assert not any(pattern in text for pattern in patterns), path


def test_the_shim_loads_with_its_exchange_headers_and_probe(register):
    register("github_copilot")
    shim = get_shim(SHIM)
    assert shim is not None

    assert shim.format == "chat_completions"
    assert shim.model_type == "llm"
    assert shim.connection.base_url == "https://api.githubcopilot.com"
    assert shim.connection.models_path == "https://api.githubcopilot.com/models"
    assert shim.connection.api_key_env == "GITHUB_COPILOT_TOKEN"
    assert shim.connection.token_refresh_interval == 1800
    assert shim.connection.request_header == "x-request-id"

    headers = shim.connection.headers or {}
    assert headers["copilot-integration-id"] == "vscode-chat"
    assert headers["editor-version"] == "vscode/1.104.3"
    assert headers["editor-plugin-version"] == "copilot-chat/0.26.7"
    assert headers["user-agent"] == "GitHubCopilotChat/0.26.7"
    assert headers["openai-intent"] == "conversation-panel"
    assert headers["x-github-api-version"] == "2025-04-01"
    assert headers["x-vscode-user-agent-library-version"] == "electron-fetch"

    # The exchange owns the credential: a token supplied as api_key is its
    # input (consumes_key), never a static key sent upstream.
    assert shim.auth is not None
    assert shim.auth.kind == "device"
    assert shim.auth.consumes_key is True

    assert shim.quota is not None
    assert shim.quota.probe == "github_copilot"
    assert [probe.id for probe in shim.quota_probes] == ["github_copilot"]
    match = resolve_probe(
        shim.connection.base_url, probes=shim.quota_probes, probe_id="github_copilot"
    )
    assert match is not None
    assert match.url == "https://api.github.com/copilot_internal/user"


def test_chat_completions_request_with_tools_round_trips(register):
    register("github_copilot")
    pipeline = ConversionPipeline("messages", "chat_completions", target_shim=SHIM)
    converted = pipeline.convert_request(
        {
            "model": "gpt-4.1",
            "max_tokens": 128,
            "messages": [
                {"role": "user", "content": "read the file"},
            ],
            "tools": [
                {
                    "name": "read_file",
                    "description": "Read a file",
                    "input_schema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                    },
                }
            ],
            "tool_choice": {"type": "auto"},
        }
    )
    assert converted["model"] == "gpt-4.1"
    assert converted["tools"][0]["function"]["name"] == "read_file"
    assert converted["messages"][0]["role"] == "user"


def test_chat_completions_stream_handles_tool_call_deltas(register):
    register("github_copilot")
    pipeline = ConversionPipeline("messages", "chat_completions", target_shim=SHIM)
    pipeline.convert_request(
        {
            "model": "gpt-4.1",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "read it"}],
            "tools": [
                {
                    "name": "read_file",
                    "description": "Read a file",
                    "input_schema": {"type": "object"},
                }
            ],
        }
    )
    processor = pipeline.create_stream_processor()
    events = []
    events += processor.process_chunk(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-4.1",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "content": "checking",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":',
                                },
                            }
                        ],
                    },
                    "finish_reason": None,
                }
            ],
        }
    )
    events += processor.process_chunk(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-4.1",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"a.txt"}'}}
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        }
    )
    assert events  # the core converter produced Messages stream events
    joined = str(events)
    assert "tool_use" in joined
    assert "read_file" in joined
