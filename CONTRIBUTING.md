# Contributing

1. Run `llm-rosetta ext new <id> --dest packages` (see `AGENTS.md`, *Creating an extension*), then edit `plugin.yaml`.
2. Keep it self-contained (see `AGENTS.md`). Add tests under `tests/`.
3. `python scripts/check_layout.py`, `llm-rosetta ext check packages/<id>`, then run your package's tests against current llm-rosetta core.
4. Open a pull request that touches only your folder.

Maturity ladder: `experimental` (new) → `beta` (tests and one live verification) → `stable` (candidate for core).
Releases: a maintainer runs the *Release* workflow with a tag. It rebuilds every wheel from the current tree, merges the previous `index.json` (a rebuilt extension's entry for the same version is replaced with the new wheel URL, while entries for other versions stay installable) and uploads the wheels and the new `index.json` as one GitHub release. Do not bump `version` in a pull request. Versions are bumped only at release time, in one `chore: bump ...` commit, and only for the extensions that changed (see `AGENTS.md`, *Versioning and releases*). `plugin.yaml`, `pyproject.toml` and, when present, `__init__.py` (`__version__`) must agree.

Users install with `llm-rosetta ext install <id>` and update with `llm-rosetta ext update`; both read the latest release's `index.json` and check each wheel's sha256.
