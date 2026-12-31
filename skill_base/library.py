"""Shared skill library inspection, search, visibility, reference reading, and ingest orchestration.

Used across the CLI, Lean Web UI (`skill_base serve`), GitHub Packager (`skill_base package`),
and stdio MCP server (`skill_base mcp`) so every surface reads and writes the exact same
canonical `agentskills.io` skill folders.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skill_base.extractor import get_extractor
from skill_base.guardrails import (
    DEFAULT_VISIBILITY,
    REPORT_REASONS,
    VALID_VISIBILITIES,
    PublishValidationResult,
    YmylResult,
    check_ymyl_visibility,
    detect_ymyl,
    normalize_visibility,
    rank_public_skills,
    validate_for_public_publish,
    validate_report_payload,
    verification_rank_key,
)
from skill_base.ingestion import canonical_youtube_url, extract_video_id, ingest_video
from skill_base.merger import merge_skill_documents
from skill_base.models import IngestedVideo, SkillDocument, VerificationReport
from skill_base.skill_io import (
    build_skill_document,
    parse_skill_markdown,
    render_skill_markdown,
    write_skill_folder,
)
from skill_base.utils import category_to_slug, normalize_category, parse_timestamp, utc_now_iso
from skill_base.verifier import verify_skill

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


class PublishValidationError(ValueError):
    """Raised when a skill fails deterministic public pre-publish quality guardrails."""

    def __init__(self, validation: PublishValidationResult) -> None:
        self.validation = validation
        message = (
            " ".join(validation.errors)
            if validation.errors
            else "Public publish blocked by quality guardrails."
        )
        super().__init__(message)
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


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _visibility_from_doc(doc: SkillDocument) -> str:
    raw = doc.extra_metadata.get("visibility")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return DEFAULT_VISIBILITY
    try:
        return normalize_visibility(str(raw))
    except ValueError:
        return DEFAULT_VISIBILITY


def _overall_verification_status(doc: SkillDocument) -> str:
    exec_steps = [s for s in doc.steps if s.tag == "EXECUTE"]
    if exec_steps:
        statuses = {s.status for s in exec_steps}
        if statuses == {"verified"}:
            return "verified"
        if "verified" in statuses or "partial" in statuses:
            return "partial"
        return "unverified"
    statuses = {s.status for s in doc.steps}
    if "verified" in statuses:
        return "verified"
    if "partial" in statuses:
        return "partial"
    return "unverified"


def _detect_skill_ymyl(doc: SkillDocument) -> YmylResult:
    source_titles = " ".join(
        str(s.get("title") or "").strip() for s in doc.sources if s.get("title")
    )
    step_text = "\n".join(
        " ".join(
            p for p in (step.summary, step.details, " ".join(step.commands)) if p
        )
        for step in doc.steps
    )
    body = "\n".join(p for p in (doc.overview, source_titles, step_text) if p)
    title = str(doc.extra_metadata.get("title") or doc.name).strip()
    summary = doc.description.strip() or doc.overview.strip()
    return detect_ymyl(
        title=title,
        category=doc.category,
        summary=summary,
        body=body,
    )


def _doc_to_publish_candidate(doc: SkillDocument, *, skill_id: str | None = None) -> dict[str, Any]:
    source_titles = " ".join(
        str(s.get("title") or "").strip() for s in doc.sources if s.get("title")
    )
    title = str(doc.extra_metadata.get("title") or doc.name).strip()
    summary = doc.description.strip() or doc.overview.strip()
    body = "\n".join(p for p in (doc.overview, source_titles) if p)
    return {
        "id": (skill_id or doc.name).strip(),
        "slug": (skill_id or doc.name).strip(),
        "title": title,
        "category": doc.category.strip(),
        "summary": summary,
        "body": body,
        "steps": list(doc.steps),
    }


def _reports_log_path(library_dir: str | Path) -> Path:
    return Path(library_dir) / ".reports.jsonl"


def list_skill_reports(
    library_dir: str | Path,
    identifier: str | None = None,
) -> list[dict[str, Any]]:
    """Read locally persisted moderation reports from `<library>/.reports.jsonl`."""
    log_path = _reports_log_path(library_dir)
    if not log_path.is_file():
        return []
    target_slug: str | None = None
    if identifier is not None:
        target_slug = resolve_skill_dir(library_dir, identifier).name
    reports: list[dict[str, Any]] = []
    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            if target_slug is None or item.get("skill_id") == target_slug:
                reports.append(item)
    return reports


def submit_skill_report(
    library_dir: str | Path,
    identifier: str,
    reason: str,
    details: str = "",
    *,
    reporter: str = "local-user",
) -> dict[str, Any]:
    """Validate and record a lightweight moderation report for a skill."""
    skill_dir = resolve_skill_dir(library_dir, identifier)
    validated = validate_report_payload(
        skill_id=skill_dir.name,
        reason=reason,
        details=details,
    )
    record: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        **validated,
        "reporter": (reporter or "local-user").strip(),
        "created_at": utc_now_iso(),
    }
    log_path = _reports_log_path(library_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def _count_skill_reports(library_dir: Path, slug: str) -> int:
    log_path = _reports_log_path(library_dir)
    if not log_path.is_file():
        return 0
    count = 0
    try:
        for raw_line in log_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            item = json.loads(line)
            if isinstance(item, dict) and item.get("skill_id") == slug:
                count += 1
    except (OSError, json.JSONDecodeError):
        return count
    return count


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
    ymyl = _detect_skill_ymyl(doc)
    curator_verified = _as_bool(doc.extra_metadata.get("curator_verified"))
    overall_status = _overall_verification_status(doc)
    slug = skill_dir.name
    return {
        "id": slug,
        "skill_id": doc.name or slug,
        "slug": slug,
        "name": doc.name or slug,
        "title": str(doc.extra_metadata.get("title") or doc.name or slug),
        "category": doc.category,
        "description": doc.description,
        "updated_at": doc.updated_at,
        "source_count": len(doc.sources),
        "step_count": len(doc.steps),
        "verification_status": overall_status,
        "verification_counts": _verification_counts(doc),
        "curator_verified": curator_verified,
        "ymyl_flagged": ymyl.is_ymyl,
        "ymyl_domains": list(ymyl.domains),
        "ymyl_warning_banner": ymyl.warning_banner,
        "ymyl": {
            "is_ymyl": ymyl.is_ymyl,
            "domains": list(ymyl.domains),
            "matched_terms": list(ymyl.matched_terms),
            "warning_banner": ymyl.warning_banner,
        },
        "tag_counts": _tag_counts(doc),
        "visibility": _visibility_from_doc(doc),
        "group_id": str(doc.extra_metadata.get("group_id") or ""),
        "share_url": str(doc.extra_metadata.get("share_url") or ""),
        "remote_id": str(doc.extra_metadata.get("remote_id") or ""),
        "report_count": _count_skill_reports(skill_dir.parent, slug),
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
                "curator_verified": summary["curator_verified"],
                "ymyl_flagged": summary["ymyl_flagged"],
                "sources": doc.sources,
                **{
                    k: v
                    for k, v in doc.extra_metadata.items()
                    if k not in {"visibility", "curator_verified", "ymyl_flagged"}
                },
            },
        }
    )
    return summary


def list_skills(
    library_dir: str | Path,
    *,
    category: str | None = None,
    visibility: str | None = None,
) -> list[dict[str, Any]]:
    """List canonical skills in `library_dir`, optionally filtered by category and visibility.

    Public discovery (and general listing) ranks verification-first:
    ``curator_verified`` > ``verified`` > ``partial`` > ``unverified``.
    """
    lib = Path(library_dir)
    if not lib.is_dir():
        return []

    cat_filter = normalize_category(category) if category and category.strip() else None
    vis_filter = normalize_visibility(visibility) if visibility and visibility.strip() else None
    results: list[dict[str, Any]] = []
    for skill_md in sorted(lib.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8")
        doc = parse_skill_markdown(raw)
        if cat_filter:
            doc_cat = normalize_category(doc.category)
            if doc_cat != cat_filter and not doc_cat.startswith(cat_filter + "/"):
                continue
        item = skill_doc_to_summary(skill_md.parent, doc)
        if vis_filter and item["visibility"] != vis_filter:
            continue
        results.append(item)
    if vis_filter == "public":
        return rank_public_skills(results, public_only=True)
    return rank_public_skills(results, public_only=False)


def search_skills(
    library_dir: str | Path,
    query: str,
    *,
    category: str | None = None,
    visibility: str | None = None,
) -> list[dict[str, Any]]:
    """Search canonical skills by text query across name, category, description, steps, and commands.

    When ``visibility == "public"``, results are strictly ordered verification-first
    (``curator_verified`` > ``verified`` > ``partial`` > ``unverified``), with text
    relevance breaking ties within the same verification tier.
    """
    lib = Path(library_dir)
    if not lib.is_dir():
        return []

    q = (query or "").strip().lower()
    terms = [t for t in re.split(r"\s+", q) if t]
    cat_filter = normalize_category(category) if category and category.strip() else None
    vis_filter = normalize_visibility(visibility) if visibility and visibility.strip() else None

    scored: list[tuple[int, dict[str, Any]]] = []
    for skill_md in sorted(lib.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8")
        doc = parse_skill_markdown(raw)
        if cat_filter:
            doc_cat = normalize_category(doc.category)
            if doc_cat != cat_filter and not doc_cat.startswith(cat_filter + "/"):
                continue

        item = skill_doc_to_summary(skill_md.parent, doc)
        if vis_filter and item["visibility"] != vis_filter:
            continue

        if not terms:
            scored.append((1, item))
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
        item["score"] = score
        item["matched_steps"] = matched_steps
        scored.append((score, item))

    if vis_filter == "public":
        scored.sort(
            key=lambda tup: (
                verification_rank_key(tup[1])[0],
                verification_rank_key(tup[1])[1],
                -tup[0],
                verification_rank_key(tup[1])[2],
                verification_rank_key(tup[1])[3],
            )
        )
    else:
        scored.sort(key=lambda tup: (-tup[0], verification_rank_key(tup[1])))
    return [item for _, item in scored]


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
    """Persist sharing visibility metadata (`private` | `public` | `group`) in `SKILL.md`.

    Enforces all MVP quality-filtering guardrails when publishing to `"public"`:
    - Blocks YMYL (medical, legal, financial) skills from `"public"` (allows `"private"` / `"group"` with banner).
    - Requires non-empty title/category/summary, >= 2 concrete steps, valid timestamp provenance,
      and blocks same-category near-duplicates.
    """
    vis = normalize_visibility(visibility)
    skill_dir = resolve_skill_dir(library_dir, identifier)
    skill_md = skill_dir / "SKILL.md"
    doc = parse_skill_markdown(skill_md.read_text(encoding="utf-8"))
    ymyl = _detect_skill_ymyl(doc)

    if vis == "public":
        lib = Path(library_dir).resolve()
        current_resolved = skill_dir.resolve()
        existing_public: list[dict[str, Any]] = []
        if lib.is_dir():
            for other_md in sorted(lib.glob("*/SKILL.md")):
                other_dir = other_md.parent.resolve()
                if other_dir == current_resolved:
                    continue
                other_doc = parse_skill_markdown(other_md.read_text(encoding="utf-8"))
                if _visibility_from_doc(other_doc) == "public":
                    existing_public.append(
                        _doc_to_publish_candidate(other_doc, skill_id=other_dir.name)
                    )

        candidate = _doc_to_publish_candidate(doc, skill_id=skill_dir.name)
        validation = validate_for_public_publish(
            candidate,
            existing_public_skills=existing_public,
        )
        if not validation.allowed:
            raise PublishValidationError(validation)
    else:
        vis_check = check_ymyl_visibility(vis, ymyl)
        if not vis_check.allowed:
            raise ValueError(vis_check.error)

    doc.extra_metadata["visibility"] = vis
    doc.extra_metadata["ymyl_flagged"] = ymyl.is_ymyl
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
    extractor_used: str = "local"
    keyframes_attached: int = 0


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
    llm_api_key: str | None = None,
    llm_provider: str | None = None,
    llm_model: str | None = None,
    llm_base_url: str | None = None,
    max_keyframes: int | None = None,
) -> IngestPipelineResult:
    """Run the full skill_base ingest -> extract -> merge -> write -> optional verify pipeline."""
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

    extractor = get_extractor(
        api_key=llm_api_key,
        provider=llm_provider,
        model=llm_model,
        base_url=llm_base_url,
        max_keyframes=max_keyframes,
    )
    steps = extractor.extract(ingested, norm_cat)
    extractor_used = str(getattr(extractor, "last_extractor_used", "local") or "local")
    keyframes_attached = int(getattr(extractor, "last_keyframes_attached", 0) or 0)
    incoming_doc = build_skill_document(ingested, norm_cat, steps)

    merged = False
    if skill_md_path.exists():
        existing_doc = parse_skill_markdown(skill_md_path.read_text(encoding="utf-8"))
        final_doc = merge_skill_documents(existing_doc, incoming_doc)
        merged = True
    else:
        final_doc = incoming_doc

    # Enforce private-by-default visibility and record YMYL domain flag
    final_doc.extra_metadata["visibility"] = _visibility_from_doc(final_doc)
    ymyl = _detect_skill_ymyl(final_doc)
    final_doc.extra_metadata["ymyl_flagged"] = ymyl.is_ymyl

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
        extractor_used=extractor_used,
        keyframes_attached=keyframes_attached,
    )
