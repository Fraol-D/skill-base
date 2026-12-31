"""Phase 2: Canonical SKILL.md & topic-based references/ generation and parsing.

Follows the agentskills.io specification:
- Folder layout: <library>/<category-slug>/SKILL.md + <library>/<category-slug>/references/*.md
- Valid YAML frontmatter with name, description, metadata.{category, sources, updated_at}
- Thin SKILL.md body with [EXECUTE] / [HAND OFF] / [DECIDE], [status: ...], and [source: <id>@MM:SS]
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from skill_base.models import IngestedVideo, SkillDocument, SkillStep, VALID_STATUSES, VALID_STEP_TAGS
from skill_base.utils import (
    category_to_slug,
    dump_yaml,
    format_provenance,
    format_timestamp,
    normalize_category,
    parse_yaml_frontmatter,
    utc_now_iso,
)

DEFAULT_REFERENCE_FILES = [
    "references/commands.md",
    "references/keyframes.md",
    "references/transcript-notes.md",
]

_STEP_HEADER_RE = re.compile(
    r"^\s*\d+\.\s+\[(?P<tag>EXECUTE|HAND OFF|DECIDE)\]\s+"
    r"\[status:\s*(?P<status>verified|partial|unverified)\]\s+"
    r"\[source:\s*(?P<sources>[^\]]+)\]\s+"
    r"(?P<summary>.+?)\s*$"
)


def build_description(category: str, sources: list[dict[str, str]]) -> str:
    """Build a concise progressive-disclosure trigger description for YAML frontmatter."""
    titles = [s.get("title", "").strip() for s in sources if s.get("title", "").strip()]
    count = len(sources)
    noun = "source" if count == 1 else "sources"
    if titles:
        preview = "; ".join(titles[:2])
        if len(titles) > 2:
            preview += f" (+{len(titles) - 2} more)"
        return (
            f"Use when working on {category} tasks. "
            f"Canonical workflow distilled from {count} video {noun}: {preview}."
        )
    return f"Use when working on {category} tasks. Canonical workflow distilled from {count} video {noun}."


def build_skill_document(
    ingested: IngestedVideo,
    category: str,
    steps: list[SkillStep],
) -> SkillDocument:
    """Construct a canonical SkillDocument from an IngestedVideo and extracted steps."""
    norm_cat = normalize_category(category)
    slug = category_to_slug(norm_cat)
    sources = [ingested.metadata.to_source_dict()]
    now = utc_now_iso()
    overview = (
        f"Canonical agent skill for `{norm_cat}`. Execute `[EXECUTE]` steps safely, "
        f"evaluate `[DECIDE]` tradeoffs in context, and escalate `[HAND OFF]` steps to a human."
    )
    return SkillDocument(
        name=slug,
        description=build_description(norm_cat, sources),
        category=norm_cat,
        sources=sources,
        updated_at=now,
        steps=steps,
        overview=overview,
        references=list(DEFAULT_REFERENCE_FILES),
        verification_summary=["Not yet verified. Run `skill_base verify <skill-dir>` to verify safe `[EXECUTE]` steps in a blind sandbox."],
        extra_metadata={"visibility": "private"},
    )


def render_skill_markdown(doc: SkillDocument) -> str:
    """Render a SkillDocument into a compact, agentskills.io-compliant SKILL.md."""
    metadata_block: dict[str, Any] = {
        "category": doc.category,
        "sources": doc.sources,
        "updated_at": doc.updated_at or utc_now_iso(),
    }
    for k, v in doc.extra_metadata.items():
        if k not in metadata_block:
            metadata_block[k] = v

    frontmatter = {
        "name": doc.name,
        "description": doc.description,
        "metadata": metadata_block,
    }

    lines: list[str] = [
        "---",
        dump_yaml(frontmatter),
        "---",
        "",
        f"# {doc.name}",
        "",
        doc.overview or f"Canonical skill for `{doc.category}`.",
        "",
        "## Steps",
        "",
    ]

    for idx, step in enumerate(doc.steps, start=1):
        tag = step.tag if step.tag in VALID_STEP_TAGS else "HAND OFF"
        status = step.status if step.status in VALID_STATUSES else "unverified"
        src_str = ", ".join(step.sources) if step.sources else "unknown@00:00"
        lines.append(f"{idx}. [{tag}] [status: {status}] [source: {src_str}] {step.summary}")
        if step.commands:
            lines.append("   ```sh")
            for cmd in step.commands:
                lines.append(f"   {cmd}")
            lines.append("   ```")
        if step.details:
            lines.append(f"   {step.details}")
        if step.verification_note:
            lines.append(f"   > Verification: {step.verification_note}")

    lines.extend(["", "## References", ""])
    refs = doc.references or DEFAULT_REFERENCE_FILES
    ref_labels = {
        "references/commands.md": "Extracted command catalog and provenance",
        "references/keyframes.md": "Extracted video keyframes with exact timestamps",
        "references/transcript-notes.md": "Timestamped transcript excerpts per video source",
    }
    for ref in refs:
        label = ref_labels.get(ref, Path(ref).stem.replace("-", " ").title())
        lines.append(f"- [{ref}]({ref}) — {label}")

    lines.extend(["", "## Verification Summary", ""])
    if doc.verification_summary:
        for vline in doc.verification_summary:
            lines.append(vline)
    else:
        lines.append("Not yet verified.")

    lines.append("")
    return "\n".join(lines)


def parse_skill_markdown(content: str) -> SkillDocument:
    """Parse a SKILL.md string back into a SkillDocument."""
    frontmatter: dict[str, Any] = {}
    body = content

    fm_match = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", content, flags=re.DOTALL)
    if fm_match:
        frontmatter = parse_yaml_frontmatter(fm_match.group(1))
        body = fm_match.group(2)

    metadata = frontmatter.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    name = str(frontmatter.get("name") or "") if "name" in frontmatter else "untitled-skill"
    description = str(frontmatter.get("description") or "")
    category = str(metadata.get("category") or "") if "category" in metadata else name
    raw_sources = metadata.get("sources")
    sources: list[dict[str, str]] = []
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if isinstance(item, dict):
                sources.append({str(k): str(v) for k, v in item.items()})
    updated_at = str(metadata.get("updated_at") or "")
    extra_meta = {
        k: v for k, v in metadata.items() if k not in {"category", "sources", "updated_at"}
    }

    # Parse body sections
    overview_lines: list[str] = []
    steps: list[SkillStep] = []
    references: list[str] = []
    verification_summary: list[str] = []

    section = "overview"
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("# ") and section == "overview":
            i += 1
            continue
        if stripped == "## Steps":
            section = "steps"
            i += 1
            continue
        if stripped == "## References":
            section = "references"
            i += 1
            continue
        if stripped == "## Verification Summary":
            section = "verification"
            i += 1
            continue

        if section == "overview":
            if stripped:
                overview_lines.append(stripped)
            i += 1
        elif section == "steps":
            m = _STEP_HEADER_RE.match(line)
            if m:
                src_list = [s.strip() for s in m.group("sources").split(",") if s.strip()]
                step = SkillStep(
                    tag=m.group("tag"),
                    status=m.group("status"),
                    sources=src_list,
                    summary=m.group("summary").strip(),
                )
                i += 1
                # Collect indented code blocks / verification notes / details belonging to this step
                while i < len(lines):
                    sub = lines[i]
                    sub_stripped = sub.strip()
                    if sub_stripped.startswith("## ") or _STEP_HEADER_RE.match(sub):
                        break
                    if sub_stripped.startswith("```"):
                        i += 1
                        while i < len(lines) and not lines[i].strip().startswith("```"):
                            cmd_line = lines[i].strip()
                            if cmd_line:
                                step.commands.append(cmd_line)
                            i += 1
                        if i < len(lines) and lines[i].strip().startswith("```"):
                            i += 1
                        continue
                    if sub_stripped.startswith("> Verification:"):
                        step.verification_note = sub_stripped[len("> Verification:") :].strip()
                        i += 1
                        continue
                    if sub_stripped:
                        step.details = (step.details + " " + sub_stripped).strip()
                    i += 1
                steps.append(step)
            else:
                i += 1
        elif section == "references":
            ref_m = re.match(r"^\s*-\s*\[([^\]]+)\]\(([^)]+)\)", line)
            if ref_m:
                references.append(ref_m.group(2).strip())
            i += 1
        elif section == "verification":
            if stripped:
                verification_summary.append(line.rstrip())
            i += 1

    return SkillDocument(
        name=name,
        description=description,
        category=category,
        sources=sources,
        updated_at=updated_at,
        steps=steps,
        overview=" ".join(overview_lines).strip(),
        references=references or list(DEFAULT_REFERENCE_FILES),
        verification_summary=verification_summary,
        extra_metadata=extra_meta,
    )


# ---------------------------------------------------------------------------
# Topic-based references/ generators
# ---------------------------------------------------------------------------


def render_commands_reference(doc: SkillDocument) -> str:
    """Render references/commands.md from all [EXECUTE] steps in the skill."""
    lines = [
        f"# Commands Reference — {doc.name}",
        "",
        f"Canonical category: `{doc.category}`",
        "",
    ]
    exec_steps = [s for s in doc.steps if s.tag == "EXECUTE"]
    if not exec_steps:
        lines.append("No executable commands recorded yet.")
        lines.append("")
        return "\n".join(lines)

    for idx, step in enumerate(exec_steps, start=1):
        src = ", ".join(step.sources)
        lines.append(f"## {idx}. {step.summary}")
        lines.append(f"- Provenance: `{src}`")
        lines.append(f"- Verification status: `{step.status}`")
        if step.commands:
            lines.append("")
            lines.append("```sh")
            lines.extend(step.commands)
            lines.append("```")
        lines.append("")
    return "\n".join(lines)


def render_keyframes_section(ingested: IngestedVideo, skill_dir: Path) -> str:
    """Render a per-video section for references/keyframes.md."""
    meta = ingested.metadata
    lines = [
        f"## Source: {meta.title} (`{meta.video_id}`)",
        f"- URL: {meta.url}",
        "",
    ]
    if not ingested.keyframes:
        lines.append("_No keyframes extracted (local video unavailable or ffmpeg skipped)._")
        lines.append("")
        return "\n".join(lines)

    lines.append("| # | Timestamp | Provenance | Method | File |")
    lines.append("| --- | --- | --- | --- | --- |")
    for kf in ingested.keyframes:
        ts = format_timestamp(kf.timestamp_sec)
        prov = format_provenance(meta.video_id, kf.timestamp_sec)
        kf_path = Path(kf.path)
        try:
            rel = kf_path.resolve().relative_to(skill_dir.resolve()).as_posix()
        except ValueError:
            rel = kf_path.name
        lines.append(f"| {kf.frame_index} | `{ts}` | `{prov}` | {kf.note or 'scene'} | `{rel}` |")
    lines.append("")
    return "\n".join(lines)


def render_transcript_section(ingested: IngestedVideo) -> str:
    """Render a per-video section for references/transcript-notes.md."""
    meta = ingested.metadata
    lines = [
        f"## Source: {meta.title} (`{meta.video_id}`)",
        f"- URL: {meta.url}",
        f"- Published: {meta.published_at or 'unknown'}",
        f"- Ingested: {meta.ingested_at}",
        "",
    ]
    if not ingested.transcript:
        lines.append("_No transcript segments available._")
        lines.append("")
        return "\n".join(lines)

    for seg in ingested.transcript:
        prov = format_provenance(meta.video_id, seg.start_sec)
        lines.append(f"- `[{prov}]` {seg.text}")
    lines.append("")
    return "\n".join(lines)


def _upsert_source_section(existing_text: str, header_title: str, video_id: str, new_section: str) -> str:
    """Insert or replace a `## Source: ... (`<video_id>`)` section cleanly."""
    if not existing_text.strip():
        return f"# {header_title}\n\n{new_section}"

    marker = f"(`{video_id}`)"
    lines = existing_text.splitlines()
    start_idx: int | None = None
    end_idx: int = len(lines)

    for idx, line in enumerate(lines):
        if line.startswith("## Source:") and marker in line:
            start_idx = idx
            for j in range(idx + 1, len(lines)):
                if lines[j].startswith("## Source:"):
                    end_idx = j
                    break
            break

    if start_idx is not None:
        updated = lines[:start_idx] + new_section.rstrip().splitlines() + [""] + lines[end_idx:]
        return "\n".join(updated).rstrip() + "\n"

    return existing_text.rstrip() + "\n\n" + new_section.rstrip() + "\n"


def write_skill_folder(
    skill_dir: str | Path,
    doc: SkillDocument,
    ingested: IngestedVideo | None = None,
) -> Path:
    """Write SKILL.md and update topic-based references/*.md inside skill_dir."""
    sdir = Path(skill_dir)
    refs_dir = sdir / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)

    skill_md_path = sdir / "SKILL.md"
    skill_md_path.write_text(render_skill_markdown(doc), encoding="utf-8")

    # Always regenerate commands reference from canonical doc steps
    (refs_dir / "commands.md").write_text(render_commands_reference(doc), encoding="utf-8")

    # Update keyframes.md and transcript-notes.md when an ingested video is supplied
    if ingested is not None:
        kf_path = refs_dir / "keyframes.md"
        existing_kf = kf_path.read_text(encoding="utf-8") if kf_path.exists() else ""
        kf_section = render_keyframes_section(ingested, sdir)
        kf_path.write_text(
            _upsert_source_section(
                existing_kf,
                f"Keyframes Reference — {doc.name}",
                ingested.metadata.video_id,
                kf_section,
            ),
            encoding="utf-8",
        )

        tr_path = refs_dir / "transcript-notes.md"
        existing_tr = tr_path.read_text(encoding="utf-8") if tr_path.exists() else ""
        tr_section = render_transcript_section(ingested)
        tr_path.write_text(
            _upsert_source_section(
                existing_tr,
                f"Transcript Notes — {doc.name}",
                ingested.metadata.video_id,
                tr_section,
            ),
            encoding="utf-8",
        )
    else:
        # Ensure reference files exist even without a fresh ingestion
        for fname, title in (
            ("keyframes.md", f"Keyframes Reference — {doc.name}"),
            ("transcript-notes.md", f"Transcript Notes — {doc.name}"),
        ):
            fpath = refs_dir / fname
            if not fpath.exists():
                fpath.write_text(f"# {title}\n\n_No entries recorded yet._\n", encoding="utf-8")

    return skill_md_path
