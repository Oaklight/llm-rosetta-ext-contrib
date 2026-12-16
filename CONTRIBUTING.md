# Contributing

1. Run `llm-rosetta ext new <id> --dest packages` (see `AGENTS.md`, *Creating an extension*), then edit `plugin.yaml`.
2. Keep it self-contained (see `AGENTS.md`). Add tests under `tests/`.
3. `python scripts/check_layout.py`, `llm-rosetta ext check packages/<id>`, then run your package's tests against current llm-rosetta core.
4. Open a pull request that touches only your folder (plus the regenerated README extension table whenever it changes, including a metadata-only update to an existing extension).

Maturity ladder: `experimental` (new) → `beta` (tests and one live verification) → `stable` (candidate for core).
Releases: do not bump `version` in a pull request. Before dispatching the *Release* workflow with a tag, a maintainer pushes one `chore: bump ...` commit to `main` that bumps only the extensions whose folders changed since the previous release tag; the workflow does not bump versions. It rebuilds every wheel from a clean copy, merges the previous `index.json` (so older versions stay installable) and uploads the wheels and the new `index.json` as one GitHub release. `plugin.yaml` and `pyproject.toml` must agree (see `AGENTS.md`, *Versioning and releases*).

Users install with `llm-rosetta ext install <id>` and update with `llm-rosetta ext update`; both read the latest release's `index.json` and check each wheel's sha256.
