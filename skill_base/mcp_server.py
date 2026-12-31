"""Lightweight stdlib stdio MCP Server (JSON-RPC 2.0) for the skill-base library.

Exposes 6 tools over standard MCP stdio transport (newline-delimited JSON-RPC 2.0,
with graceful support for Content-Length LSP-style headers if received):
  - list_skills(category?)
  - search_skills(query, category?)
  - get_skill(skill_id? | category? | slug?)
  - get_skill_reference(skill_id, filename)  # strict path-traversal protection
  - extract_video_bundle(source, transcript_file?, max_keyframes?, keep_video?)
  - save_canonical_skill(category, markdown, title?, slug?, source?, verified?, keyframe_paths?)

Zero third-party dependencies — Python 3.13 stdlib only.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from skill_base import __version__
from skill_base.extractor import DEFAULT_MAX_KEYFRAMES, sample_keyframes
from skill_base.guardrails import detect_ymyl
from skill_base.ingestion import canonical_youtube_url, extract_video_id, ingest_video
from skill_base.library import (
    get_skill_detail,
    list_skills,
    read_reference_file,
    resolve_skill_dir,
    search_skills,
)
from skill_base.skill_io import (
    build_description,
    parse_skill_markdown,
    write_skill_folder,
)
from skill_base.utils import (
    category_to_slug,
    format_provenance,
    format_timestamp,
    normalize_category,
    slugify,
    utc_now_iso,
)
from skill_base.verifier import verify_skill

_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ALLOWED_KEYFRAME_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

_CANONICAL_AUTHORING_INSTRUCTIONS = """\
Synthesize a canonical agentskills.io SKILL.md from the video transcript and extracted keyframes in this bundle:
1. Inspect BOTH the timestamped transcript segments AND the extracted keyframe images at their file paths on disk.
   Capture on-screen terminal commands, CLI flags, code snippets, config changes, and UI steps even if not spoken aloud.
2. Distill story-format / narrative walkthroughs by stripping fluff, intros, and anecdotes into concise imperative steps.
3. Format SKILL.md with valid YAML frontmatter:
   ---
   name: <category-slug>
   description: "Use when working on <category> tasks. Canonical workflow distilled from ..."
   metadata:
     category: <category>
     sources:
       - video_id: <video_id>
         url: "<source_url>"
         title: "<video_title>"
         published_at: "<YYYY-MM-DD>"
         ingested_at: "<ISO-8601-UTC>"
     updated_at: "<ISO-8601-UTC>"
     visibility: private
   ---
4. Under `## Steps`, write numbered steps in this exact format:
   1. [EXECUTE] [status: unverified] [source: <video_id>@MM:SS] Short imperative action
      ```sh
      exact runnable command
      ```
   2. [DECIDE] [status: unverified] [source: <video_id>@MM:SS] Tradeoff or choice criteria
   3. [HAND OFF] [status: unverified] [source: <video_id>@MM:SS] Manual UI, login, credential, or approval step
5. Include exact `[source: <video_id>@MM:SS]` provenance on every step (at least 2 concrete steps).
6. Call `save_canonical_skill` with `category`, `markdown`, optional `title`, `slug`, `source`, `keyframe_paths`, and `verified: true` to save (and optionally sandbox-verify) the skill into the library.
"""

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = {
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
}

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "list_skills",
        "description": (
            "List canonical SKILL.md skills in the local skill-base library, "
            "optionally filtered by category prefix (e.g. 'devops' or 'devops/git')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional category or category prefix filter (e.g. 'devops/git').",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_skills",
        "description": (
            "Search canonical skills by keyword query across skill names, categories, "
            "descriptions, structured steps, commands, and video sources."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query string.",
                },
                "category": {
                    "type": "string",
                    "description": "Optional category or category prefix filter.",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_skill",
        "description": (
            "Fetch a canonical skill by skill_id, slug, or category. "
            "Returns the canonical SKILL.md content, structured metadata, and list of reference files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Skill identifier (canonical slug or category, e.g. 'devops-git' or 'devops/git').",
                },
                "category": {
                    "type": "string",
                    "description": "Canonical category hierarchy (e.g. 'devops/git').",
                },
                "slug": {
                    "type": "string",
                    "description": "Canonical skill folder slug (e.g. 'devops-git').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_skill_reference",
        "description": (
            "Read a reference file from a skill's references/ directory "
            "(e.g. 'commands.md', 'keyframes.md', 'transcript-notes.md'). "
            "Strictly rejects path traversal outside references/."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Canonical skill ID, slug, or category.",
                },
                "filename": {
                    "type": "string",
                    "description": "Relative filename inside references/ (e.g. 'commands.md').",
                },
            },
            "required": ["skill_id", "filename"],
            "additionalProperties": False,
        },
    },
    {
        "name": "extract_video_bundle",
        "description": (
            "Ingest a YouTube URL/ID or local video into a structured agent bundle "
            "(metadata, cleaned timestamped transcript, sampled keyframe paths + timestamps, "
            "and canonical SKILL.md authoring instructions) so the calling agent can synthesize "
            "SKILL.md directly with zero extra LLM API key. Cleans up temp video files unless keep_video=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "YouTube URL/ID or local video file path.",
                },
                "transcript_file": {
                    "type": "string",
                    "description": "Optional path to a local transcript file (JSON, VTT, SRT, or timestamped text).",
                },
                "max_keyframes": {
                    "type": "integer",
                    "description": "Maximum number of evenly sampled keyframes to return (default: 12).",
                    "minimum": 0,
                    "default": DEFAULT_MAX_KEYFRAMES,
                },
                "keep_video": {
                    "type": "boolean",
                    "description": "Keep downloaded video instead of automatically deleting temp video (default: false).",
                    "default": False,
                },
            },
            "required": ["source"],
            "additionalProperties": False,
        },
    },
    {
        "name": "save_canonical_skill",
        "description": (
            "Safely write an agent-authored canonical SKILL.md into the skill library with strict "
            "slug/category path-traversal validation, automatic references/ generation, optional "
            "keyframe copying, and optional blind sandbox verification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Canonical category hierarchy (e.g. 'devops/git').",
                },
                "markdown": {
                    "type": "string",
                    "description": "Canonical SKILL.md markdown content.",
                },
                "title": {
                    "type": "string",
                    "description": "Optional human-readable skill title.",
                },
                "slug": {
                    "type": "string",
                    "description": "Optional explicit folder slug (defaults to slugified category).",
                },
                "source": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "object"},
                    ],
                    "description": "Optional source video URL/ID or source metadata object.",
                },
                "verified": {
                    "type": "boolean",
                    "description": "If true, run blind sandbox verification immediately after saving.",
                    "default": False,
                },
                "keyframe_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of keyframe image file paths to copy into references/keyframes/.",
                },
            },
            "required": ["category", "markdown"],
            "additionalProperties": False,
        },
    },
]


def _validate_safe_category(raw_category: str) -> str:
    """Validate and normalize a category path while strictly rejecting traversal attempts."""
    if not isinstance(raw_category, str) or not raw_category.strip():
        raise ValueError("'category' must be a non-empty string.")
    raw = raw_category.strip()
    if (
        "\x00" in raw
        or "\\" in raw
        or raw.startswith("/")
        or re.match(r"^[A-Za-z]:", raw)
    ):
        raise PermissionError("Invalid category (path traversal or absolute path rejected).")
    segments = [seg.strip() for seg in raw.split("/")]
    if any(seg in ("", ".", "..") or ".." in seg for seg in segments):
        raise PermissionError("Invalid category (path traversal rejected).")
    return normalize_category(raw)


def _validate_safe_slug(raw_slug: str) -> str:
    """Validate an explicit skill folder slug while strictly rejecting traversal attempts."""
    if not isinstance(raw_slug, str) or not raw_slug.strip():
        raise ValueError("'slug' must be a non-empty string.")
    raw = raw_slug.strip()
    if (
        "\x00" in raw
        or ".." in raw
        or "/" in raw
        or "\\" in raw
        or ":" in raw
        or raw.startswith(".")
    ):
        raise PermissionError("Invalid skill slug (path traversal or absolute path rejected).")
    if not _SAFE_SLUG_RE.match(raw):
        raise ValueError(
            "Invalid skill slug; use lowercase letters, digits, hyphens, or underscores."
        )
    return raw


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    data: Any = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_text_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


class MCPServer:
    """Stateless-friendly MCP JSON-RPC 2.0 server backed by a local `skill_base` skill library."""

    def __init__(self, library_dir: str | Path = "skills") -> None:
        self.library_dir = Path(library_dir)
        self.initialized = False

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "JSON-RPC message must be an object.")

        if message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Invalid JSON-RPC version; expected '2.0'.",
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                message.get("id"),
                JSONRPC_INVALID_REQUEST,
                "Missing or invalid 'method' field.",
            )

        has_id = "id" in message
        req_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            if not has_id:
                return None
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'params' must be an object.")

        # Notifications (no id, or notifications/*)
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if not has_id or method.startswith("notifications/"):
            return None

        # Requests
        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "").strip()
            negotiated = (
                client_proto
                if client_proto in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "skill-base",
                        "version": __version__,
                    },
                },
            )

        if method == "ping":
            return _jsonrpc_result(req_id, {})

        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": TOOLS_SCHEMA})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")

    def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Tool 'name' is required.")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "Tool 'arguments' must be an object.")

        try:
            if tool_name == "list_skills":
                category = arguments.get("category")
                if category is not None and not isinstance(category, str):
                    return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'category' must be a string.")
                skills = list_skills(self.library_dir, category=category)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "library": str(self.library_dir),
                            "count": len(skills),
                            "skills": skills,
                        }
                    ),
                )

            if tool_name == "search_skills":
                query = arguments.get("query")
                if not isinstance(query, str) or not query.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'query' must be a non-empty string."
                    )
                category = arguments.get("category")
                if category is not None and not isinstance(category, str):
                    return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'category' must be a string.")
                matches = search_skills(self.library_dir, query, category=category)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "query": query,
                            "category": category or "",
                            "count": len(matches),
                            "skills": matches,
                        }
                    ),
                )

            if tool_name == "get_skill":
                ident = (
                    arguments.get("skill_id")
                    or arguments.get("slug")
                    or arguments.get("category")
                )
                if not isinstance(ident, str) or not ident.strip():
                    return _jsonrpc_error(
                        req_id,
                        JSONRPC_INVALID_PARAMS,
                        "Provide one of 'skill_id', 'slug', or 'category'.",
                    )
                detail = get_skill_detail(self.library_dir, ident)
                return _jsonrpc_result(
                    req_id,
                    _tool_text_result(
                        {
                            "skill_id": detail["skill_id"],
                            "slug": detail["slug"],
                            "name": detail["name"],
                            "category": detail["category"],
                            "description": detail["description"],
                            "metadata": detail["metadata"],
                            "references": detail["references"],
                            "verification_counts": detail["verification_counts"],
                            "skill_markdown": detail["skill_markdown"],
                        }
                    ),
                )

            if tool_name == "get_skill_reference":
                skill_id = arguments.get("skill_id")
                filename = arguments.get("filename")
                if not isinstance(skill_id, str) or not skill_id.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'skill_id' must be a non-empty string."
                    )
                if not isinstance(filename, str) or not filename.strip():
                    return _jsonrpc_error(
                        req_id, JSONRPC_INVALID_PARAMS, "'filename' must be a non-empty string."
                    )
                skill_dir = resolve_skill_dir(self.library_dir, skill_id)
                ref_path, raw_bytes, is_text = read_reference_file(skill_dir, filename)
                rel_name = ref_path.relative_to((skill_dir / "references").resolve()).as_posix()
                if is_text:
                    payload = {
                        "skill_id": skill_dir.name,
                        "filename": rel_name,
                        "encoding": "utf-8",
                        "content": raw_bytes.decode("utf-8", errors="replace"),
                    }
                else:
                    payload = {
                        "skill_id": skill_dir.name,
                        "filename": rel_name,
                        "encoding": "base64",
                        "size_bytes": len(raw_bytes),
                        "content": base64.b64encode(raw_bytes).decode("ascii"),
                    }
                return _jsonrpc_result(req_id, _tool_text_result(payload))

            if tool_name == "extract_video_bundle":
                return self._handle_extract_video_bundle(req_id, arguments)

            if tool_name == "save_canonical_skill":
                return self._handle_save_canonical_skill(req_id, arguments)

            return _jsonrpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Unknown tool: {tool_name}")

        except PermissionError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except FileNotFoundError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except ValueError as exc:
            return _jsonrpc_result(req_id, _tool_text_result({"error": str(exc)}, is_error=True))
        except Exception as exc:
            return _jsonrpc_error(req_id, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")

    def _handle_extract_video_bundle(
        self,
        req_id: Any,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        source = arguments.get("source")
        if not isinstance(source, str) or not source.strip():
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "'source' must be a non-empty string."
            )
        source = source.strip()

        transcript_file = arguments.get("transcript_file")
        if transcript_file is not None:
            if not isinstance(transcript_file, str) or not transcript_file.strip():
                return _jsonrpc_error(
                    req_id, JSONRPC_INVALID_PARAMS, "'transcript_file' must be a non-empty string."
                )
            if "\x00" in transcript_file:
                raise PermissionError("Invalid null byte in transcript_file.")
            transcript_file = transcript_file.strip()

        raw_max_kf = arguments.get("max_keyframes", DEFAULT_MAX_KEYFRAMES)
        if isinstance(raw_max_kf, bool) or not isinstance(raw_max_kf, int) or raw_max_kf < 0:
            return _jsonrpc_error(
                req_id,
                JSONRPC_INVALID_PARAMS,
                "'max_keyframes' must be a non-negative integer.",
            )
        max_keyframes = raw_max_kf

        keep_video = arguments.get("keep_video", False)
        if not isinstance(keep_video, bool):
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "'keep_video' must be a boolean."
            )

        lib_root = self.library_dir.resolve()
        bundle_root = (lib_root / ".bundles").resolve()
        if not bundle_root.is_relative_to(lib_root):
            raise PermissionError("Invalid bundle staging directory.")
        bundle_root.mkdir(parents=True, exist_ok=True)

        vid_preview, _ = extract_video_id(source)
        bundle_id = f"{slugify(vid_preview, max_length=32)}-{uuid.uuid4().hex[:8]}"
        bundle_dir = (bundle_root / bundle_id).resolve()
        if not bundle_dir.is_relative_to(bundle_root):
            raise PermissionError("Invalid bundle directory.")
        keyframes_dir = bundle_dir / "keyframes"
        keyframes_dir.mkdir(parents=True, exist_ok=True)

        ingested = ingest_video(
            source,
            transcript_file=transcript_file,
            keyframes_dir=keyframes_dir,
            keep_video=keep_video,
            video_download_dir=(bundle_dir / "videos") if keep_video else None,
        )

        # Sample keyframes evenly up to max_keyframes and prune unsampled temp files inside bundle_dir
        sampled_kfs = sample_keyframes(ingested.keyframes, max_keyframes=max_keyframes)
        kept_paths = {Path(kf.path).resolve() for kf in sampled_kfs if kf.path}
        for existing_kf in keyframes_dir.glob("*"):
            if existing_kf.is_file() and existing_kf.resolve() not in kept_paths:
                existing_kf.unlink(missing_ok=True)

        meta = ingested.metadata
        transcript_items: list[dict[str, Any]] = []
        for seg in ingested.transcript:
            cleaned = re.sub(r"\s+", " ", seg.text).strip()
            if not cleaned:
                continue
            transcript_items.append(
                {
                    "start_sec": round(float(seg.start_sec), 2),
                    "end_sec": round(float(seg.end_sec), 2),
                    "timestamp": format_timestamp(seg.start_sec),
                    "provenance": format_provenance(meta.video_id, seg.start_sec),
                    "text": cleaned,
                }
            )

        keyframe_items: list[dict[str, Any]] = []
        for idx, kf in enumerate(sampled_kfs, start=1):
            keyframe_items.append(
                {
                    "index": idx,
                    "timestamp_sec": round(float(kf.timestamp_sec), 2),
                    "timestamp": format_timestamp(kf.timestamp_sec),
                    "provenance": format_provenance(meta.video_id, kf.timestamp_sec),
                    "path": str(Path(kf.path).resolve()) if kf.path else "",
                    "note": kf.note,
                }
            )

        bundle_payload = {
            "bundle_id": bundle_id,
            "bundle_dir": str(bundle_dir),
            "metadata": {
                "video_id": meta.video_id,
                "title": meta.title,
                "url": meta.url,
                "source": source,
                "published_at": meta.published_at,
                "channel": meta.channel,
                "duration_sec": meta.duration_sec,
                "ingested_at": meta.ingested_at,
            },
            "transcript": transcript_items,
            "keyframes": keyframe_items,
            "warnings": list(ingested.warnings),
            "temp_video_deleted": ingested.temp_video_deleted,
            "kept_video_path": ingested.kept_video_path,
            "authoring_instructions": _CANONICAL_AUTHORING_INSTRUCTIONS,
        }
        return _jsonrpc_result(req_id, _tool_text_result(bundle_payload))

    def _handle_save_canonical_skill(
        self,
        req_id: Any,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        raw_category = arguments.get("category")
        if not isinstance(raw_category, str) or not raw_category.strip():
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "'category' must be a non-empty string."
            )
        markdown = arguments.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "'markdown' must be a non-empty string."
            )

        title = arguments.get("title")
        if title is not None and not isinstance(title, str):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'title' must be a string.")

        raw_slug = arguments.get("slug")
        if raw_slug is not None and not isinstance(raw_slug, str):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'slug' must be a string.")

        source = arguments.get("source")
        if source is not None and not isinstance(source, (str, dict)):
            return _jsonrpc_error(
                req_id, JSONRPC_INVALID_PARAMS, "'source' must be a string or object."
            )

        verified = arguments.get("verified", False)
        if not isinstance(verified, bool):
            return _jsonrpc_error(req_id, JSONRPC_INVALID_PARAMS, "'verified' must be a boolean.")

        keyframe_paths = arguments.get("keyframe_paths")
        if keyframe_paths is not None:
            if not isinstance(keyframe_paths, list) or not all(
                isinstance(p, str) for p in keyframe_paths
            ):
                return _jsonrpc_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    "'keyframe_paths' must be an array of file path strings.",
                )

        # Strict path-traversal validation BEFORE writing anything
        norm_cat = _validate_safe_category(raw_category)
        resolved_slug = (
            _validate_safe_slug(raw_slug) if raw_slug is not None else category_to_slug(norm_cat)
        )
        # Re-validate derived slug as defense in depth
        resolved_slug = _validate_safe_slug(resolved_slug)

        lib_root = self.library_dir.resolve()
        lib_root.mkdir(parents=True, exist_ok=True)
        skill_dir = (lib_root / resolved_slug).resolve()
        if (
            skill_dir == lib_root
            or skill_dir.parent != lib_root
            or not skill_dir.is_relative_to(lib_root)
        ):
            raise PermissionError("Skill path escapes the library root directory.")

        # Validate keyframe_paths strictly before mutating disk
        validated_kf_sources: list[Path] = []
        for raw_kf in keyframe_paths or []:
            cleaned_kf = raw_kf.strip()
            if not cleaned_kf:
                continue
            if "\x00" in cleaned_kf or ".." in Path(cleaned_kf).parts or ".." in cleaned_kf:
                raise PermissionError("Path traversal rejected in keyframe_paths.")
            kf_src = Path(cleaned_kf)
            if kf_src.suffix.lower() not in _ALLOWED_KEYFRAME_EXTS:
                raise PermissionError(
                    f"Unsupported keyframe file type '{kf_src.suffix}'; only image files are allowed."
                )
            if not kf_src.is_file():
                raise FileNotFoundError(f"Keyframe file not found: {cleaned_kf}")
            validated_kf_sources.append(kf_src.resolve())

        doc = parse_skill_markdown(markdown)
        doc.name = resolved_slug
        doc.category = norm_cat
        doc.updated_at = doc.updated_at or utc_now_iso()
        if not doc.extra_metadata.get("visibility"):
            doc.extra_metadata["visibility"] = "private"
        if title and title.strip():
            doc.extra_metadata["title"] = title.strip()

        if source is not None:
            if isinstance(source, dict):
                src_dict = {str(k): str(v) for k, v in source.items() if v is not None}
                vid = src_dict.get("video_id", "")
                if vid and not any(s.get("video_id") == vid for s in doc.sources):
                    doc.sources.append(src_dict)
                elif not vid and src_dict:
                    doc.sources.append(src_dict)
            elif source.strip():
                vid, is_yt = extract_video_id(source.strip())
                if not any(s.get("video_id") == vid for s in doc.sources):
                    doc.sources.append(
                        {
                            "video_id": vid,
                            "url": canonical_youtube_url(vid) if is_yt else source.strip(),
                            "title": (title or doc.extra_metadata.get("title") or resolved_slug),
                            "published_at": "",
                            "ingested_at": utc_now_iso(),
                        }
                    )

        if not doc.description.strip():
            doc.description = build_description(norm_cat, doc.sources)

        step_text = "\n".join(
            " ".join(p for p in (s.summary, s.details, " ".join(s.commands)) if p)
            for s in doc.steps
        )
        ymyl = detect_ymyl(
            title=str(doc.extra_metadata.get("title") or doc.name),
            category=doc.category,
            summary=doc.description or doc.overview,
            body=f"{doc.overview}\n{step_text}",
        )
        doc.extra_metadata["ymyl_flagged"] = ymyl.is_ymyl

        skill_md_path = write_skill_folder(skill_dir, doc)

        copied_keyframes: list[str] = []
        if validated_kf_sources:
            refs_kf_dir = (skill_dir / "references" / "keyframes").resolve()
            if not refs_kf_dir.is_relative_to(skill_dir):
                raise PermissionError("Keyframe destination escapes skill directory.")
            refs_kf_dir.mkdir(parents=True, exist_ok=True)
            kf_md_lines = [
                f"# Keyframes Reference — {doc.name}",
                "",
                "| # | File |",
                "| --- | --- |",
            ]
            for idx, src_file in enumerate(validated_kf_sources, start=1):
                safe_name = f"{idx:03d}_{slugify(src_file.stem, max_length=48)}{src_file.suffix.lower()}"
                dest = (refs_kf_dir / safe_name).resolve()
                if not dest.is_relative_to(refs_kf_dir):
                    raise PermissionError("Keyframe destination escapes references/keyframes/.")
                shutil.copy2(src_file, dest)
                rel = dest.relative_to(skill_dir).as_posix()
                copied_keyframes.append(rel)
                kf_md_lines.append(f"| {idx} | `{rel}` |")
            kf_md_lines.append("")
            (skill_dir / "references" / "keyframes.md").write_text(
                "\n".join(kf_md_lines), encoding="utf-8"
            )

        verification_payload: dict[str, Any] | None = None
        if verified:
            report = verify_skill(skill_md_path)
            verification_payload = {
                "verified_at": report.verified_at,
                "verified_count": report.verified_count,
                "partial_count": report.partial_count,
                "unverified_count": report.unverified_count,
            }

        detail = get_skill_detail(self.library_dir, resolved_slug)
        return _jsonrpc_result(
            req_id,
            _tool_text_result(
                {
                    "skill_id": detail["skill_id"],
                    "slug": detail["slug"],
                    "category": detail["category"],
                    "skill_md_path": str(skill_md_path),
                    "references": detail["references"],
                    "copied_keyframes": copied_keyframes,
                    "verified": verified,
                    "verification": verification_payload,
                    "verification_counts": detail["verification_counts"],
                    "skill_markdown": detail["skill_markdown"],
                }
            ),
        )

    # ------------------------------------------------------------------
    # Stdio Transport Loop (NDJSON default + Content-Length fallback)
    # ------------------------------------------------------------------

    def serve_stdio(
        self,
        in_stream: BinaryIO | None = None,
        out_stream: BinaryIO | None = None,
    ) -> int:
        """Read JSON-RPC 2.0 requests from `in_stream` and write responses to `out_stream`."""
        reader = in_stream if in_stream is not None else sys.stdin.buffer
        writer = out_stream if out_stream is not None else sys.stdout.buffer

        while True:
            raw_line = reader.readline()
            if not raw_line:
                break

            stripped = raw_line.strip()
            if not stripped:
                continue

            use_content_length = False
            payload_bytes: bytes

            if stripped.lower().startswith(b"content-length:"):
                use_content_length = True
                headers = {}
                line = raw_line
                while line and line.strip():
                    key, _, val = line.decode("ascii", errors="replace").partition(":")
                    headers[key.strip().lower()] = val.strip()
                    line = reader.readline()
                try:
                    content_len = int(headers.get("content-length", "0"))
                except ValueError:
                    resp = _jsonrpc_error(None, JSONRPC_PARSE_ERROR, "Invalid Content-Length header.")
                    self._write_message(writer, resp, content_length=True)
                    continue
                payload_bytes = reader.read(content_len) if content_len > 0 else b""
            else:
                payload_bytes = stripped

            try:
                decoded = json.loads(payload_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp = _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc}")
                self._write_message(writer, resp, content_length=use_content_length)
                continue

            resp = self.handle_message(decoded)
            if resp is not None:
                self._write_message(writer, resp, content_length=use_content_length)

        return 0

    @staticmethod
    def _write_message(writer: BinaryIO, payload: dict[str, Any], *, content_length: bool) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if content_length:
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            writer.write(header + encoded)
        else:
            writer.write(encoded + b"\n")
        writer.flush()


def run_mcp_server(library_dir: str | Path = "skills") -> int:
    """Entrypoint for `python -m skill_base mcp [--library <path>]`."""
    server = MCPServer(library_dir=library_dir)
    try:
        return server.serve_stdio()
    except KeyboardInterrupt:
        return 0
