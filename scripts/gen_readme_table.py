"""Write the extension table of README_en.md and README_zh.md from the manifest files.

The table sits between ``<!-- extensions:start -->`` and
``<!-- extensions:end -->``.  ``python scripts/gen_readme_table.py`` rewrites
it; ``--check`` exits 1 when the committed table is stale, which is what CI runs,
so the table can never drift from the manifests.  The columns come from
``plugin.yaml``; the mark comes from the vendor ``logo:`` of ``provider.yaml``.
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _plugin_text

ROOT = Path(__file__).resolve().parent.parent
START, END = "<!-- extensions:start -->", "<!-- extensions:end -->"
LOGO_RE = re.compile(r"^logo:\s*(.+?)\s*$", re.MULTILINE)


def vendor_logo(folder: Path) -> str | None:
    """The vendor-level ``logo:`` of a shim tree, if the folder has one."""
    manifest = folder / "provider.yaml"
    if not manifest.is_file():
        return None
    match = LOGO_RE.search(manifest.read_text(encoding="utf-8"))
    return match.group(1).strip("\"'") if match else None


def table() -> str:
    rows = [
        "| Logo | Id | Name | Provides | Maturity | Tags |",
        "|---|---|---|---|---|---|",
    ]
    for folder in sorted((ROOT / "packages").iterdir()):
        if not (folder / "plugin.yaml").is_file():
            continue
        info = _plugin_text.read(folder)
        provides = []
        if info["shims"]:
            provides.append("shims " + ", ".join(f"`{s}`" for s in info["shims"]))
        if info["transports"]:
            provides.append(
                "transport " + ", ".join(f"`{s}`" for s in info["transports"])
            )
        tags = ", ".join(f"`{t}`" for t in info["tags"])
        logo = vendor_logo(folder)
        mark = (
            f'<img src="{html.escape(logo, quote=True)}" alt="" width="20" height="20">'
            if logo
            else "—"
        )
        rows.append(
            f"| {mark} | [`{info['id']}`](packages/{folder.name}) | {info['name']} | "
            f"{'; '.join(provides)} | {info['maturity']} | {tags} |"
        )
    return "\n".join(rows)


def rewrite(text: str) -> str:
    start, end = text.index(START), text.index(END)
    return text[: start + len(START)] + "\n" + table() + "\n" + text[end:]


READMES = ("README_en.md", "README_zh.md")


def main(argv: list[str]) -> int:
    """Rewrite (or ``--check``) the table in both language READMEs.

    ``README.md`` is a symlink to ``README_en.md``, so it is not listed.
    """
    stale = False
    for name in READMES:
        readme = ROOT / name
        current = readme.read_text(encoding="utf-8")
        updated = rewrite(current)
        if "--check" in argv:
            if updated != current:
                print(f"{name} extension table is stale: run scripts/gen_readme_table.py")
                stale = True
        elif updated != current:
            readme.write_text(updated, encoding="utf-8")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
