# AGENTS.md

Rules for coding agents working in this repository.

## Shape

- An extension is `packages/<id>/` with `plugin.yaml`, `pyproject.toml`, `README.md`, `__init__.py` (the folder is the package, imported as `llm_rosetta_ext.<id>`; the parent `llm_rosetta_ext` is a PEP 420 namespace and must never get an `__init__.py`) and `tests/`.
- One pull request changes one extension; the generated README extension table travels in that pull request. Other repo-level files (`scripts/`, `skills/`, CI) go in their own pull request.
- Run `python scripts/check_layout.py` before you push; CI also runs `llm-rosetta ext check`, `scripts/check_wheels.py` and the tests of the changed packages.
- `requires-python` is core's floor (`>=3.10`); `check_layout.py` enforces it.

## Imports

- An extension imports only the standard library and `llm_rosetta.contracts.*`. Never `llm_rosetta_gateway`, never a private core name, never another extension.
- No third-party dependencies. The gateway may run where pip is absent, so an extension must work from a plain unzip.
- The id is the vendor key and the import name: lowercase letters, digits and underscores (`kilo_free`, not `kilo-free`). A shim name is `<id>`, `<id>--<name>` or `<id>_<lane>--<name>` (`alcf_sophia--chat_completions` under `alcf`). It must not equal a core built-in shim name; ids are unique across extension repositories.

## Manifest

`plugin.yaml` keys: `id`, `name`, `version`, `maturity` (`experimental|beta|stable`), `tags`, `requires.surface`, `requires.ir`, `provides.shims`, `provides.transports`, `provides.commands` (a verb-to-summary mapping: `llm-rosetta <id> <verb>`; the folder's `commands.py` exposes `COMMANDS`), `external` (name, check, minimum, install_hint), `platforms`, `summary.en`, `summary.zh`.

## Creating an extension

Use the CLI, not a copy of an existing folder:

```bash
llm-rosetta ext new <id> --dest packages
# options: --name "Display Name" --provides shims,transports,commands
#          --format <format>   (shim lane; default chat_completions)
#          --verb <VERB>       (commands kind; repeat; -> llm-rosetta <id> <VERB>)
```

`ext new` writes the skeleton from the same templates `ext check` enforces: `plugin.yaml`, `pyproject.toml`, `__init__.py`, `README.md`, `tests/`, a vendor `provider.yaml` and `llm/provider.yaml` for the shims kind, `transport/` for transports, and `commands.py` for commands. It prints the next step (`llm-rosetta ext check packages/<id>`).

Then:

1. Edit `plugin.yaml` (`summary`, `maturity`, `requires`, `tags`, `provides`) and `pyproject.toml` (description; keep the `llm_rosetta_ext.<id>` package-dir and entry point, `requires-python = ">=3.10"`).
2. Write the lane files for the kinds you provide. A first shim lane sits at `llm/provider.yaml`; a second lane under the same model type moves both to `llm/<format>/provider.yaml`. Declare every credential the user must supply.
3. Import only stdlib and `llm_rosetta.contracts.*`.
4. Add tests; run `python scripts/check_layout.py`, `llm-rosetta ext check packages/<id>` and `python -m pytest packages/<id> -q`.
5. Run `python scripts/gen_readme_table.py` to regenerate the README extension table (CI fails on a stale one); do not hand-edit the table.

## Versioning and releases

- Each extension is versioned independently; there is no repository-wide version.
- The version lives in `plugin.yaml` and `pyproject.toml`, which must agree (`llm-rosetta ext check` enforces it). An `__init__.py` that exposes `__version__` must use the same version.
- Do not bump the version in a feature or fix pull request. Versions are bumped only at release time: the maintainer pushes one `chore: bump ...` commit to `main` before dispatching the *Release* workflow, bumping only the extensions whose folders changed since the previous release tag. The workflow does not bump versions. Earlier releases bumped the version inside the feature commit; follow this procedure from now on.
- The *Release* workflow (manual, tag `rYYYY.MM.DD[-N]`) rebuilds every wheel from a clean copy and merges the previous release's `index.json` (older versions stay installable); a version rebuilt in this run replaces its earlier entry.
- Maturity is per extension and independent of the version: `experimental` → `beta` (tests plus one dated live verification) → `stable`.

## Rules that cost us before

- Credentials stay in the vendor's own store or in the gateway's credential block. Never write a token to a file in the extension.
- Record live verification in the extension's README (date, what was called). `beta` needs tests plus one live verification.
- Do not hard-wrap prose in issues and pull requests.
