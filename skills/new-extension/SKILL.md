---
name: new-extension
description: Add a new extension folder under packages/ (shim, sidecar, transport) following this repo's layout.
---

1. Pick an id (lowercase letters, digits and underscores, not reserved, not equal to a core built-in shim name), then run `llm-rosetta ext new <id> --dest packages` (add `--provides transports` or `--provides commands --verb VERB` for those parts; `--format` picks the shim lane). Do not copy an existing folder.
2. Edit `plugin.yaml` (`summary`, `maturity`, `requires`, `provides`) and `pyproject.toml` (description; keep the `llm_rosetta_ext.<id>` package-dir and entry point; `requires-python = ">=3.10"`).
3. Write the shim leaf at `llm/provider.yaml` with its `format:` field (or one leaf per `llm/<format>/provider.yaml` when a type has several formats). Declare every credential field the user must supply.
4. Import only stdlib and `llm_rosetta.contracts.*`.
5. Add tests. Run `python scripts/check_layout.py` and `llm-rosetta ext check packages/<id>`.
6. Do not bump the version; versions are bumped only at release time.
7. In the PR body record what you verified live, or say that nothing was.
