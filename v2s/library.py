"""Shared skill library inspection, search, visibility, reference reading, and ingest orchestration.

Used across the CLI, Lean Web UI (`v2s serve`), GitHub Packager (`v2s package`),
and stdio MCP server (`v2s mcp`) so every surface reads and writes the exact same
canonical `agentskills.io` skill folders.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from v2s.extractor import get_extractor
from v2s.ingestion import canonical_youtube_url, extract_video_id, ingest_video
from v2s.merger import merge_skill_documents
from v2s.models import IngestedVideo, SkillDocument, VerificationReport
from v2s.skill_io import (
    build_skill_document,
    parse_skill_markdown,
    render_skill_markdown,
    write_skill_folder,
)
from v2s.utils import category_to_slug, normalize_category, parse_timestamp, utc_now_iso
from v2s.verifier import verify_skill

VALID_VISIBILITIES = ("private", "public", "group")
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TEXT_EXTENSIONS = {
    ".md",
    ".markdown",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".sh",
    ".bash",
    ".py",
    ".toml",
    ".csv",
    ".vtt",
    ".srt",
    ".xml",
}


def load_env_config(dotenv_path: str | Path | None = None) -> dict[str, str]:
    """Read optional Supabase settings from environment variables (with local .env fallback).

    Never overwrites variables already set in `os.environ`. Stdlib-only.
    """
    file_vals: dict[str, str] = {}
    candidate = Path(dotenv_path) if dotenv_path is not None else Path.cwd() / ".env"
    if candidate.is_file():
        try:
            for raw_line in candidate.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                if (val.startswith('"') and val.endswith('"')) or (
                    val.startswith("'") and val.endswith("'")
                ):
                    val = val[1:-1]
                if key:
                    file_vals[key] = val
        except OSError:
            pass

    def _get(name: str) -> str:
        return (os.environ.get(name) or file_vals.get(name) or "").strip()

    supabase_url = _get("SUPABASE_URL").rstrip("/")
    supabase_anon_key = _get("SUPABASE_ANON_KEY")
    return {
        "SUPABASE_URL": supabase_url,
        "SUPABASE_ANON_KEY": supabase_anon_key,
    }


def _is_youtube_source(video_id: str, sources_by_id: dict[str, dict[str, str]]) -> bool:
    src = sources_by_id.get(video_id)
    if src:
        url = src.get("url", "").lower()
        if "youtube.com" in url or "youtu.be" in url:
            return True
        if url:
            return False
    return bool(_YT_ID_RE.match(video_id))


def parse_provenance_token(
    token: str,
    sources_by_id: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Parse `<video_id>@MM:SS` into structured provenance with clickable YouTube URL when applicable."""
    raw = token.strip()
    if "@" in raw:
        video_id, ts_str = raw.rsplit("@", 1)
    else:
        video_id, ts_str = raw, "00:00"
    video_id = video_id.strip()
    ts_str = ts_str.strip() or "00:00"
    seconds = int(round(parse_timestamp(ts_str)))
    is_yt = _is_youtube_source(video_id, sources_by_id or {})
    yt_url = f"{canonical_youtube_url(video_id)}&t={seconds}s" if is_yt else None
    return {
        "raw": raw,
        "video_id": video_id,
        "timestamp": ts_str,
        "seconds": seconds,
        "is_youtube": is_yt,
        "youtube_url": yt_url,
    }


def _visibility_from_doc(doc: SkillDocument) -> str:
    raw = str(doc.extra_metadata.get("visibility") or "private").strip().lower()
    return raw if raw in VALID_VISIBILITIES else "private"


def _verification_counts(doc: SkillDocument) -> dict[str, int]:
    counts = {"verified": 0, "partial": 0, "unverified": 0}
    for step in doc.steps:
        if step.status in counts:
            counts[step.status] += 1
        else:
            counts["unverified"] += 1
    return counts


def _tag_counts(doc: SkillDocument) -> dict[str, int]:
    counts = {"EXECUTE": 0, "HAND OFF": 0, "DECIDE": 0}
    for step in doc.steps:
        if step.tag in counts:
            counts[step.tag] += 1
    return counts


def list_reference_files(skill_dir: str | Path) -> list[str]:
    """Return sorted POSIX relative paths of all files inside `<skill_dir>/references/`."""
    refs_dir = Path(skill_dir) / "references"
    if not refs_dir.is_dir():
        return []
    files: list[str] = []
    for item in sorted(refs_dir.rglob("*")):
        if item.is_file():
            files.append(item.relative_to(refs_dir).as_posix())
    return files


def resolve_reference_path(skill_dir: str | Path, filename: str) -> Path:
    """Resolve `filename` inside `<skill_dir>/references/` with strict path-traversal protection."""
    if not filename or not isinstance(filename, str):
        raise ValueError("Reference filename is required.")
    if "\x00" in filename:
        raise PermissionError("Invalid null byte in reference filename.")

    cleaned = filename.strip().replace("\\", "/")
    if cleaned.startswith("references/"):
        cleaned = cleaned[len("references/") :]
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise PermissionError("Absolute paths are not allowed for reference files.")

    parts = [p for p in cleaned.split("/") if p != ""]
    if not parts or any(p in (".", "..") for p in parts):
        raise PermissionError("Path traversal outside references/ is not allowed.")

    refs_root = (Path(skill_dir) / "references").resolve()
    if not refs_root.is_dir():
        raise FileNotFoundError(f"References directory not found: {refs_root}")

    candidate = (refs_root.joinpath(*parts)).resolve()
    if candidate == refs_root or not candidate.is_relative_to(refs_root):
        raise PermissionError("Path traversal outside references/ is not allowed.")
    if not candidate.is_file():
        raise FileNotFoundError(f"Reference file not found: {cleaned}")
    return candidate


def read_reference_file(skill_dir: str | Path, filename: str) -> tuple[Path, bytes, bool]:
    """Safely read a reference file, returning `(resolved_path, raw_bytes, is_text)`."""
    path = resolve_reference_path(skill_dir, filename)
    raw = path.read_bytes()
    is_text = path.suffix.lower() in _TEXT_EXTENSIONS
    if not is_text:
        try:
            raw.decode("utf-8")
            is_text = b"\x00" not in raw
        except UnicodeDecodeError:
            is_text = False
    return path, raw, is_text


def resolve_skill_dir(
    library_dir: str | Path,
    identifier: str,
    *,
    allow_direct_path: bool = False,
) -> Path:
    """Resolve a skill identifier (slug, category like `devops/git`, or optional direct path)."""
    ident = identifier.strip()
    if not ident:
        raise ValueError("Skill identifier is required.")
    if "\x00" in ident:
        raise PermissionError("Invalid skill identifier.")

    if allow_direct_path:
        direct = Path(ident)
        if direct.is_file() and direct.name == "SKILL.md":
            return direct.parent
        if direct.is_dir() and (direct / "SKILL.md").is_file():
            return direct

    # Reject explicit traversal tokens before attempting library resolution
    if ".." in Path(ident).parts or ident.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", ident):
        raise PermissionError("Invalid skill identifier (path traversal rejected).")

    lib_root = Path(library_dir).resolve()
    if not lib_root.is_dir():
        raise FileNotFoundError(f"Skill library directory does not exist: {lib_root}")

    candidates = [ident, category_to_slug(ident)]
    seen: set[str] = set()
    for slug in candidates:
        if not slug or slug in seen:
            continue
        seen.add(slug)
        skill_dir = (lib_root / slug).resolve()
        if not skill_dir.is_relative_to(lib_root) or skill_dir == lib_root:
            continue
        if (skill_dir / "SKILL.md").is_file():
            return skill_dir

    # Fallback scan by metadata.category or doc.name
    norm_target = normalize_category(ident)
    for skill_md in sorted(lib_root.glob("*/SKILL.md")):
        doc = parse_skill_markdown(skill_md.read_text(encoding="utf-8"))
        if doc.name == ident or normalize_category(doc.category) == norm_target:
            return skill_md.parent

    raise FileNotFoundError(f"Skill not found in library '{library_dir}': {identifier}")


def skill_doc_to_summary(skill_dir: Path, doc: SkillDocument) -> dict[str, Any]:
    """Build a compact JSON-serializable summary of a canonical skill."""
    return {
        "skill_id": doc.name,
        "slug": doc.name,
        "name": doc.name,
        "category": doc.category,
        "description": doc.description,
        "updated_at": doc.updated_at,
        "source_count": len(doc.sources),
        "step_count": len(doc.steps),
        "verification_counts": _verification_counts(doc),
        "tag_counts": _tag_counts(doc),
        "visibility": _visibility_from_doc(doc),
        "group_id": str(doc.extra_metadata.get("group_id") or ""),
        "share_url": str(doc.extra_metadata.get("share_url") or ""),
        "remote_id": str(doc.extra_metadata.get("remote_id") or ""),
        "references": list_reference_files(skill_dir),
        "path": str(skill_dir),
    }


def skill_doc_to_detail(skill_dir: Path, doc: SkillDocument, raw_markdown: str) -> dict[str, Any]:
    """Build a full structured representation of a canonical skill for UI and MCP."""
    sources_by_id = {s.get("video_id", ""): s for s in doc.sources if s.get("video_id")}
    enriched_sources: list[dict[str, Any]] = []
    for src in doc.sources:
        vid = src.get("video_id", "")
        url = src.get("url", "")
        is_yt = _is_youtube_source(vid, sources_by_id)
        enriched_sources.append(
            {
                **src,
                "is_youtube": is_yt,
                "canonical_url": canonical_youtube_url(vid) if is_yt else url,
            }
        )

    enriched_steps: list[dict[str, Any]] = []
    for idx, step in enumerate(doc.steps, start=1):
        prov = [parse_provenance_token(tok, sources_by_id) for tok in step.sources]
        enriched_steps.append(
            {
                "index": idx,
                "tag": step.tag,
                "status": step.status,
                "summary": step.summary,
                "sources": step.sources,
                "provenance": prov,
                "commands": step.commands,
                "details": step.details,
                "verification_note": step.verification_note,
            }
        )

    summary = skill_doc_to_summary(skill_dir, doc)
    summary.update(
        {
            "overview": doc.overview,
            "sources": enriched_sources,
            "steps": enriched_steps,
            "verification_summary": doc.verification_summary,
            "skill_markdown": raw_markdown,
            "metadata": {
                "category": doc.category,
                "updated_at": doc.updated_at,
                "visibility": _visibility_from_doc(doc),
                "sources": doc.sources,
                **{k: v for k, v in doc.extra_metadata.items() if k != "visibility"},
            },
        }
    )
    return summary


def list_skills(
    library_dir: str | Path,
    *,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """List canonical skills in `library_dir`, optionally filtered by category prefix."""
    lib = Path(library_dir)
    if not lib.is_dir():
        return []

    cat_filter = normalize_category(category) if category and category.strip() else None
    results: list[dict[str, Any]] = []
    for skill_md in sorted(lib.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8")
        doc = parse_skill_markdown(raw)
        if cat_filter:
            doc_cat = normalize_category(doc.category)
            if doc_cat != cat_filter and not doc_cat.startswith(cat_filter + "/"):
                continue
        results.append(skill_doc_to_summary(skill_md.parent, doc))
    return results


def search_skills(
    library_dir: str | Path,
    query: str,
    *,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Search canonical skills by text query across name, category, description, steps, and commands."""
    lib = Path(library_dir)
    if not lib.is_dir():
        return []

    q = (query or "").strip().lower()
    terms = [t for t in re.split(r"\s+", q) if t]
    cat_filter = normalize_category(category) if category and category.strip() else None

    scored: list[tuple[int, str, dict[str, Any]]] = []
    for skill_md in sorted(lib.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8")
        doc = parse_skill_markdown(raw)
        if cat_filter:
            doc_cat = normalize_category(doc.category)
            if doc_cat != cat_filter and not doc_cat.startswith(cat_filter + "/"):
                continue

        if not terms:
            item = skill_doc_to_summary(skill_md.parent, doc)
            scored.append((1, doc.name, item))
            continue

        title_hay = f"{doc.name} {doc.category} {doc.description}".lower()
        steps_hay = " ".join(
            f"{s.tag} {s.summary} {' '.join(s.commands)} {s.details}" for s in doc.steps
        ).lower()
        sources_hay = " ".join(
            f"{s.get('title', '')} {s.get('video_id', '')}" for s in doc.sources
        ).lower()
        full_hay = f"{title_hay} {doc.overview.lower()} {steps_hay} {sources_hay}"

        if not all(term in full_hay for term in terms):
            continue

        score = 0
        for term in terms:
            if term in doc.name.lower() or term in doc.category.lower():
                score += 5
            if term in title_hay:
                score += 3
            if term in steps_hay:
                score += 2
            if term in sources_hay:
                score += 1

        matched_steps = [
            s.summary
            for s in doc.steps
            if any(term in f"{s.summary} {' '.join(s.commands)}".lower() for term in terms)
        ][:3]
        item = skill_doc_to_summary(skill_md.parent, doc)
        item["score"] = score
        item["matched_steps"] = matched_steps
        scored.append((score, doc.name, item))

    scored.sort(key=lambda tup: (-tup[0], tup[1]))
    return [item for _, _, item in scored]


def get_skill_detail(library_dir: str | Path, identifier: str) -> dict[str, Any]:
    """Load full canonical skill detail by slug or category."""
    skill_dir = resolve_skill_dir(library_dir, identifier)
    skill_md = skill_dir / "SKILL.md"
    raw = skill_md.read_text(encoding="utf-8")
    doc = parse_skill_markdown(raw)
    return skill_doc_to_detail(skill_dir, doc, raw)


def update_skill_visibility(
    library_dir: str | Path,
    identifier: str,
    visibility: str,
    *,
    group_id: str | None = None,
    share_url: str | None = None,
    remote_id: str | None = None,
) -> dict[str, Any]:
    """Persist sharing visibility metadata (`private` | `public` | `group`) in `SKILL.md`."""
    vis = visibility.strip().lower()
    if vis not in VALID_VISIBILITIES:
        raise ValueError(
            f"Invalid visibility '{visibility}'. Expected one of: {', '.join(VALID_VISIBILITIES)}."
        )
    skill_dir = resolve_skill_dir(library_dir, identifier)
    skill_md = skill_dir / "SKILL.md"
    doc = parse_skill_markdown(skill_md.read_text(encoding="utf-8"))

    doc.extra_metadata["visibility"] = vis
    if vis == "group":
        if group_id is not None:
            doc.extra_metadata["group_id"] = group_id.strip()
    else:
        doc.extra_metadata.pop("group_id", None)

    if share_url is not None:
        cleaned_url = share_url.strip()
        if cleaned_url:
            doc.extra_metadata["share_url"] = cleaned_url
        else:
            doc.extra_metadata.pop("share_url", None)
    elif vis == "private":
        doc.extra_metadata.pop("share_url", None)

    if remote_id is not None:
        cleaned_rid = remote_id.strip()
        if cleaned_rid:
            doc.extra_metadata["remote_id"] = cleaned_rid
        else:
            doc.extra_metadata.pop("remote_id", None)

    doc.updated_at = utc_now_iso()
    raw = render_skill_markdown(doc)
    skill_md.write_text(raw, encoding="utf-8")
    return skill_doc_to_detail(skill_dir, doc, raw)


@dataclass
class IngestPipelineResult:
    skill_dir: Path
    skill_md_path: Path
    document: SkillDocument
    ingested: IngestedVideo
    merged: bool
    verification_report: VerificationReport | None = None


def ingest_into_library(
    source: str,
    category: str,
    library_dir: str | Path,
    *,
    local_video: str | Path | None = None,
    transcript_file: str | Path | None = None,
    title: str | None = None,
    published_at: str | None = None,
    verify: bool = False,
    keep_video: bool = False,
    verify_timeout: float = 15.0,
    yt_dlp_bin: str | None = None,
    ffmpeg_bin: str | None = None,
) -> IngestPipelineResult:
    """Run the full v2s ingest -> extract -> merge -> write -> optional verify pipeline."""
    norm_cat = normalize_category(category)
    slug = category_to_slug(norm_cat)
    skill_dir = Path(library_dir) / slug
    skill_md_path = skill_dir / "SKILL.md"

    vid_preview, _ = extract_video_id(source)
    keyframes_dir = skill_dir / "references" / "keyframes" / vid_preview

    ingested = ingest_video(
        source,
        local_video=local_video,
        transcript_file=transcript_file,
        title=title,
        published_at=published_at,
        keyframes_dir=keyframes_dir,
        keep_video=keep_video,
        video_download_dir=(skill_dir / "videos") if keep_video else None,
        yt_dlp_bin=yt_dlp_bin,
        ffmpeg_bin=ffmpeg_bin,
    )

    extractor = get_extractor()
    steps = extractor.extract(ingested, norm_cat)
    incoming_doc = build_skill_document(ingested, norm_cat, steps)

    merged = False
    if skill_md_path.exists():
        existing_doc = parse_skill_markdown(skill_md_path.read_text(encoding="utf-8"))
        final_doc = merge_skill_documents(existing_doc, incoming_doc)
        merged = True
    else:
        final_doc = incoming_doc

    skill_md_path = write_skill_folder(skill_dir, final_doc, ingested=ingested)

    report: VerificationReport | None = None
    if verify:
        report = verify_skill(skill_md_path, timeout=verify_timeout)
        final_doc = parse_skill_markdown(skill_md_path.read_text(encoding="utf-8"))

    return IngestPipelineResult(
        skill_dir=skill_dir,
        skill_md_path=skill_md_path,
        document=final_doc,
        ingested=ingested,
        merged=merged,
        verification_report=report,
    )
