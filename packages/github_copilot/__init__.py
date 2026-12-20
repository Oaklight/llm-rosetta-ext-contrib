"""GitHub Copilot (``github_copilot``): native Chat Completions shim with a GitHub
device-flow / existing-token exchange (auth.py) and an advisory allowance probe
(quota.py).

The folder is the package, imported as ``llm_rosetta_ext.github_copilot``; the
host reads ``plugin.yaml`` before it imports this module.  Import only the
standard library and ``llm_rosetta.contracts``.
"""
