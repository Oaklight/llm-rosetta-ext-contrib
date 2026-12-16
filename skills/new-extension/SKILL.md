---
name: new-extension
description: Add a new extension folder under packages/ (shim, sidecar, transport) following this repo's layout.
---

1. Pick an id (lowercase letters, digits and underscores, not reserved) whose generated shim names (e.g. `<id>--<format>`) do not collide with a core built-in shim name; do not reuse a core vendor id (`openai`, `anthropic`, `deepseek`, `google`, `cohere`, `jina`, `minimax`, `typesafe`, `voyage`). Then run `llm-rosetta ext new <id> --dest packages` with the complete comma-separated `--provides` list, e.g. `--provides shims,transports` or `--provides shims,commands --verb VERB` (`--provides` replaces the default `shims`; `--format` picks the shim lane). Do not copy an existing folder.
2. Edit `plugin.yaml` (`summary`, `maturity`, `requires`, `provides`) and `pyproject.toml` (description; keep the `llm_rosetta_ext.<id>` package-dir and entry point; `requires-python = ">=3.10"`).
3. Write the lane files for the kinds you provide. A first shim lane sits at `llm/provider.yaml`; a second lane under the same model type moves both to `llm/<format>/provider.yaml`. Declare every credential field the user must supply.
4. Import only stdlib and `llm_rosetta.contracts.*`.
5. Add tests. Run `python scripts/check_layout.py`, `llm-rosetta ext check packages/<id>` and `python -m pytest packages/<id> -q`.
6. Run `python scripts/gen_readme_table.py` to update the README extension table. Do not bump the version; versions are bumped only at release time.
7. In the PR body record what you verified live, or say that nothing was.
