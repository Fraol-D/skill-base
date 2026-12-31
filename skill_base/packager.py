"""One-command GitHub Packaging Fallback & Skill Folder Zip Exporter.

Packages a canonical `skill_base` skill folder into a ready-to-push GitHub repository
directory or `.zip` archive containing:
- `SKILL.md`
- `references/` (copied cleanly if present)
- `README.md` (concise install/usage instructions for Claude Code, Cursor, Codex, and skill-base)
- `.gitignore`
- `LICENSE` (MIT)
- `skill-package.json` (structured package metadata)
"""

from __future__ import annotations

import datetime as _dt
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from skill_base import __version__
from skill_base.library import list_reference_files, resolve_skill_dir
from skill_base.models import SkillDocument
from skill_base.skill_io import parse_skill_markdown
from skill_base.utils import utc_now_iso

PACKAGE_GITIGNORE = """\
# OS & editor files
.DS_Store
Thumbs.db
.vscode/
.idea/

# Python / temporary files
__pycache__/
*.py[cod]
.venv/
.env
videos/
"""


def _mit_license_text(year: int | None = None) -> str:
    yr = year or _dt.datetime.now(_dt.timezone.utc).year
    return f"""\
MIT License

Copyright (c) {yr} skill-base contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


def _verification_counts(doc: SkillDocument) -> dict[str, int]:
    counts = {"verified": 0, "partial": 0, "unverified": 0}
    for s in doc.steps:
        counts[s.status if s.status in counts else "unverified"] += 1
    return counts


def build_package_readme(doc: SkillDocument, ref_files: list[str]) -> str:
    """Generate concise install and usage instructions for a GitHub-packaged skill."""
    vcounts = _verification_counts(doc)
    visibility = str(doc.extra_metadata.get("visibility") or "private")
    sources_md = "\n".join(
        f"- [{s.get('title') or s.get('video_id', 'Source')}]({s.get('url', '#')}) (`{s.get('video_id', 'local')}`)"
        if s.get("url", "").startswith("http")
        else f"- {s.get('title') or s.get('video_id', 'Source')} (`{s.get('video_id', 'local')}`)"
        for s in doc.sources
    ) or "- _No external sources recorded._"

    refs_md = (
        "\n".join(f"- `references/{rel}`" for rel in ref_files)
        if ref_files
        else "- _No additional reference files._"
    )

    return f"""\
# {doc.name}

> {doc.description or f"Canonical agent skill for `{doc.category}`."}

- **Category:** `{doc.category}`
- **Visibility:** `{visibility}`
- **Steps:** {len(doc.steps)} (`{vcounts['verified']}` verified · `{vcounts['partial']}` partial · `{vcounts['unverified']}` unverified)
- **Updated:** `{doc.updated_at or utc_now_iso()}`

## Install & Use

This repository follows the [`agentskills.io`](https://agentskills.io) skill folder convention (`SKILL.md` + `references/`).

### Claude Code / Cursor / Codex

Copy this folder into your agent's skills directory:

```bash
# Project-local skill folder (works with Claude Code, Cursor, and Codex)
mkdir -p .claude/skills/{doc.name}
cp -r SKILL.md references .claude/skills/{doc.name}/
```

Or drop it into your local `skill-base` library (`skills/{doc.name}/`) and expose it via the `skill_base` stdio MCP server:

```bash
python -m skill_base mcp --library skills
```

### Verify Locally (Blind Sandbox)

```bash
python -m skill_base verify .
```

## Sources

{sources_md}

## Included Files

- `SKILL.md` — Canonical agent skill instructions with `[EXECUTE]`, `[HAND OFF]`, `[DECIDE]` tags and timestamp provenance
- `skill-package.json` — Machine-readable package metadata
{refs_md}

## License

MIT — see [LICENSE](LICENSE).
"""


def build_package_metadata(doc: SkillDocument, ref_files: list[str]) -> dict[str, Any]:
    """Build structured `skill-package.json` metadata."""
    return {
        "schema_version": "1.0",
        "name": doc.name,
        "category": doc.category,
        "description": doc.description,
        "visibility": str(doc.extra_metadata.get("visibility") or "private"),
        "updated_at": doc.updated_at or utc_now_iso(),
        "packaged_at": utc_now_iso(),
        "step_count": len(doc.steps),
        "verification_counts": _verification_counts(doc),
        "sources": doc.sources,
        "references": [f"references/{rel}" for rel in ref_files],
        "generator": {
            "tool": "skill-base",
            "version": __version__,
        },
        "license": "MIT",
    }


def export_skill_zip_bytes(skill_dir: str | Path) -> bytes:
    """Create an in-memory `.zip` archive of the raw skill folder (`SKILL.md` + `references/`)."""
    sdir = Path(skill_dir)
    skill_md = sdir / "SKILL.md"
    if not skill_md.is_file():
        raise FileNotFoundError(f"SKILL.md not found in {sdir}")
    doc = parse_skill_markdown(skill_md.read_text(encoding="utf-8"))
    prefix = doc.name

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(skill_md, arcname=f"{prefix}/SKILL.md")
        refs_dir = sdir / "references"
        if refs_dir.is_dir():
            for item in sorted(refs_dir.rglob("*")):
                if item.is_file():
                    rel = item.relative_to(sdir).as_posix()
                    zf.write(item, arcname=f"{prefix}/{rel}")
    return buf.getvalue()


def build_github_package_files(skill_dir: str | Path) -> tuple[SkillDocument, dict[str, bytes]]:
    """Collect all files for a GitHub-ready skill bundle as `{relative_posix_path: bytes}`."""
    sdir = Path(skill_dir)
    skill_md = sdir / "SKILL.md"
    if not skill_md.is_file():
        raise FileNotFoundError(f"SKILL.md not found in {sdir}")

    raw_md = skill_md.read_text(encoding="utf-8")
    doc = parse_skill_markdown(raw_md)
    ref_files = list_reference_files(sdir)

    files: dict[str, bytes] = {
        "SKILL.md": raw_md.encode("utf-8"),
        "README.md": build_package_readme(doc, ref_files).encode("utf-8"),
        ".gitignore": PACKAGE_GITIGNORE.encode("utf-8"),
        "LICENSE": _mit_license_text().encode("utf-8"),
        "skill-package.json": (
            json.dumps(build_package_metadata(doc, ref_files), indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8"),
    }

    refs_dir = sdir / "references"
    if refs_dir.is_dir():
        for rel in ref_files:
            files[f"references/{rel}"] = (refs_dir / rel).read_bytes()

    return doc, files


def build_github_package_zip_bytes(skill_dir: str | Path) -> tuple[SkillDocument, bytes]:
    """Build an in-memory ready-to-push GitHub `.zip` bundle for a skill."""
    doc, files = build_github_package_files(skill_dir)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, data in files.items():
            zf.writestr(rel_path, data)
    return doc, buf.getvalue()


def package_skill_for_github(
    skill_or_category: str,
    out_path: str | Path,
    *,
    library_dir: str | Path = "skills",
) -> tuple[SkillDocument, Path, list[str]]:
    """Package a skill into a GitHub-ready directory or `.zip` file at `out_path`.

    Returns `(doc, written_path, relative_file_list)`.
    """
    skill_dir = resolve_skill_dir(library_dir, skill_or_category, allow_direct_path=True)
    doc, files = build_github_package_files(skill_dir)
    target = Path(out_path)

    if target.suffix.lower() == ".zip":
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path, data in files.items():
                zf.writestr(rel_path, data)
        return doc, target, sorted(files.keys())

    target.mkdir(parents=True, exist_ok=True)
    for rel_path, data in files.items():
        dest = target / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return doc, target, sorted(files.keys())
