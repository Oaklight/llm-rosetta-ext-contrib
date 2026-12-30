"""The extension folder follows the layout `llm-rosetta ext check` enforces."""

from pathlib import Path

from llm_rosetta.api import run_ext_check
from llm_rosetta.contracts.transform import hoist_late_system_messages


def test_folder_passes_ext_check():
    assert run_ext_check(Path(__file__).resolve().parent.parent, build=False) == 0


def test_lane_loads(register):  # noqa: F811
    from llm_rosetta.api import get_shim

    register("codex")
    shim = get_shim("codex--open_responses")
    assert shim is not None
    assert shim.format == "open_responses"
    assert shim.connection.base_url == "https://chatgpt.com/backend-api/codex"
    assert shim.connection.stream_required is True
    assert shim.connection.transport == "codex"
    assert shim.auth is not None and shim.auth.kind == "device"
    assert [probe.id for probe in shim.quota_probes] == ["codex"]
    assert shim.quota.probe == "codex"
    assert shim.store_default is False
    assert shim.hoist_system_messages is True


def test_the_request_forces_store_false(register):  # noqa: F811
    from llm_rosetta.api import get_shim

    register("codex")
    shim = get_shim("codex--open_responses")
    apply = lambda body: [b for t in shim.post_ir_transforms for b in [t(body)]][-1]  # noqa: E731
    assert apply({"model": "m", "store": True})["store"] is False
    assert apply({"model": "m"})["store"] is False


def test_system_items_leave_the_input(register):  # noqa: F811
    from llm_rosetta.api import get_shim

    register("codex")
    shim = get_shim("codex--open_responses")
    assert [repr(t) for t in shim.ir_transforms] == [
        repr(t) for t in (hoist_late_system_messages(),)
    ]
