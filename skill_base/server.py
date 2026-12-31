"""Lean stdlib HTTP server for the skill-base Web UI & REST API.

Zero third-party dependencies — built on Python 3.13 `http.server.ThreadingHTTPServer`.
"""

from __future__ import annotations

import email.parser
import email.policy
import json
import mimetypes
import os
import shutil
import tempfile
import threading
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from skill_base import __version__
from skill_base.guardrails import REPORT_REASONS
from skill_base.library import (
    VALID_VISIBILITIES,
    PublishValidationError,
    get_skill_detail,
    ingest_into_library,
    list_skill_reports,
    list_skills,
    load_env_config,
    read_reference_file,
    resolve_skill_dir,
    search_skills,
    submit_skill_report,
    update_skill_visibility,
)
from skill_base.packager import build_github_package_zip_bytes, export_skill_zip_bytes
from skill_base.utils import normalize_category
from skill_base.verifier import verify_skill

WEB_ASSETS_DIR = Path(__file__).resolve().parent / "web"
MAX_UPLOAD_BYTES = 256 * 1024 * 1024  # 256 MiB safety cap for local video uploads
_VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}
_TRANSCRIPT_EXTS = {".txt", ".vtt", ".srt", ".json", ".json3", ".xml", ".md"}
CORS_ALLOW_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
CORS_ALLOW_HEADERS = (
    "Content-Type, Authorization, X-Requested-With, "
    "X-LLM-API-Key, X-LLM-Provider, X-LLM-Model, X-LLM-Base-Url"
)


def _sanitize_secret(text: str, secret: str | None) -> str:
    if not secret:
        return text
    cleaned = text.replace(secret, "[REDACTED]")
    encoded = urllib.parse.quote(secret, safe="")
    if encoded and encoded != secret:
        cleaned = cleaned.replace(encoded, "[REDACTED]")
    return cleaned


def get_default_port() -> int:
    raw = (os.environ.get("PORT") or "").strip()
    return int(raw) if raw else 8765


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def parse_multipart_form_data(
    content_type: str, body: bytes
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Parse `multipart/form-data` using Python 3.13 stdlib `email.parser` (no `cgi`).

    Returns `(fields, files)` where `files[name] = (filename, raw_bytes)`.
    """
    header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header_block + body)
    if not msg.is_multipart():
        raise ValueError("Invalid multipart/form-data payload.")

    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}

    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None and filename != "":
            safe_name = Path(filename).name
            files[str(name)] = (safe_name, payload)
        else:
            charset = part.get_content_charset() or "utf-8"
            fields[str(name)] = payload.decode(charset, errors="replace")

    return fields, files


class SkillBaseWebServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying skill library path, optional Supabase config, and job registry."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        library_dir: str | Path = "skills",
        dotenv_path: str | Path | None = None,
        supabase_url: str | None = None,
        supabase_anon_key: str | None = None,
        cors_allowed_origins: str | None = None,
    ) -> None:
        self.library_dir = Path(library_dir)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        env_cfg = load_env_config(dotenv_path=dotenv_path)
        self.supabase_url = (
            supabase_url if supabase_url is not None else env_cfg["SUPABASE_URL"]
        ).strip().rstrip("/")
        self.supabase_anon_key = (
            supabase_anon_key if supabase_anon_key is not None else env_cfg["SUPABASE_ANON_KEY"]
        ).strip()
        self.cors_allowed_origins = cors_allowed_origins
        self.jobs: dict[str, dict[str, Any]] = {}
        self.jobs_lock = threading.Lock()
        super().__init__(server_address, SkillBaseRequestHandler)

    def get_public_config(self) -> dict[str, Any]:
        configured = bool(self.supabase_url and self.supabase_anon_key)
        return {
            "mode": "supabase" if configured else "local",
            "supabase_configured": configured,
            "supabase_url": self.supabase_url if configured else "",
            "supabase_anon_key": self.supabase_anon_key if configured else "",
            "library": str(self.library_dir),
            "version": __version__,
            "report_reasons": list(REPORT_REASONS),
        }

    def set_job_state(self, job_id: str, **updates: Any) -> dict[str, Any]:
        with self.jobs_lock:
            job = self.jobs.setdefault(job_id, {"job_id": job_id})
            job.update(updates)
            return dict(job)

    def get_job_state(self, job_id: str) -> dict[str, Any] | None:
        with self.jobs_lock:
            job = self.jobs.get(job_id)
            return dict(job) if job is not None else None


class SkillBaseRequestHandler(BaseHTTPRequestHandler):
    server: SkillBaseWebServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep server output clean during tests and CLI usage
        return

    # ------------------------------------------------------------------
    # Response Helpers
    # ------------------------------------------------------------------

    def _compute_cors_headers(self) -> list[tuple[str, str]]:
        raw = (
            self.server.cors_allowed_origins
            if self.server.cors_allowed_origins is not None
            else os.environ.get("CORS_ALLOWED_ORIGINS", "")
        )
        raw = (raw or "").strip()
        if not raw or raw == "*":
            return [
                ("Access-Control-Allow-Origin", "*"),
                ("Access-Control-Allow-Methods", CORS_ALLOW_METHODS),
                ("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS),
            ]

        allowed = {
            entry.strip().rstrip("/")
            for entry in raw.split(",")
            if entry.strip()
        }
        if "*" in allowed:
            return [
                ("Access-Control-Allow-Origin", "*"),
                ("Access-Control-Allow-Methods", CORS_ALLOW_METHODS),
                ("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS),
            ]

        req_origin = (self.headers.get("Origin") or "").strip()
        if req_origin and req_origin.rstrip("/") in allowed:
            return [
                ("Access-Control-Allow-Origin", req_origin),
                ("Vary", "Origin"),
                ("Access-Control-Allow-Methods", CORS_ALLOW_METHODS),
                ("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS),
            ]

        return [("Vary", "Origin")]

    def _send_cors_headers(self) -> None:
        for key, value in self._compute_cors_headers():
            self.send_header(key, value)

    def _send_bytes(
        self,
        data: bytes,
        *,
        status: int = HTTPStatus.OK,
        content_type: str = "application/octet-stream",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._send_cors_headers()
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, payload: Any, *, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, status=status, content_type="application/json; charset=utf-8")

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"error": message}, status=status)

    def _send_publish_validation_error(self, exc: PublishValidationError) -> None:
        v = exc.validation
        self._send_json(
            {
                "error": str(exc),
                "errors": list(v.errors),
                "warnings": list(v.warnings),
                "duplicate_of": v.duplicate_of,
                "ymyl": {
                    "is_ymyl": v.ymyl.is_ymyl,
                    "domains": list(v.ymyl.domains),
                    "matched_terms": list(v.ymyl.matched_terms),
                    "warning_banner": v.ymyl.warning_banner,
                },
            },
            status=HTTPStatus.BAD_REQUEST,
        )

    def _read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("Invalid Content-Length header.")
        if length < 0 or length > MAX_UPLOAD_BYTES:
            raise ValueError(f"Request body exceeds maximum allowed size ({MAX_UPLOAD_BYTES} bytes).")
        return self.rfile.read(length) if length > 0 else b""

    def _read_json_body(self) -> dict[str, Any]:
        raw = self._read_body()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid JSON body: {exc}")
        if not isinstance(parsed, dict):
            raise ValueError("JSON request body must be an object.")
        return parsed

    # ------------------------------------------------------------------
    # HTTP Method Routing
    # ------------------------------------------------------------------

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/healthz":
                self._send_json({"status": "ok"})
                return
            if path in ("/", "/index.html"):
                self._serve_static("index.html")
                return
            if path in ("/app.css", "/app.js"):
                self._serve_static(path.lstrip("/"))
                return
            if path.startswith("/static/"):
                rel = urllib.parse.unquote(path[len("/static/") :])
                self._serve_static(rel)
                return
            if path == "/api/health":
                self._send_json(
                    {
                        "status": "ok",
                        "version": __version__,
                        "library": str(self.server.library_dir),
                    }
                )
                return
            if path == "/api/config":
                self._send_json(self.server.get_public_config())
                return
            if path == "/api/skills":
                self._handle_list_skills(qs)
                return
            if path == "/api/public/skills":
                pub_qs = dict(qs)
                pub_qs["visibility"] = ["public"]
                self._handle_list_skills(pub_qs)
                return
            if path.startswith("/api/jobs/"):
                job_id = urllib.parse.unquote(path[len("/api/jobs/") :]).strip("/")
                job = self.server.get_job_state(job_id)
                if job is None:
                    self._send_error_json(HTTPStatus.NOT_FOUND, f"Job not found: {job_id}")
                    return
                self._send_json(job)
                return
            if path.startswith("/api/skills/"):
                self._handle_skill_get(path[len("/api/skills/") :], qs)
                return

            self._send_error_json(HTTPStatus.NOT_FOUND, f"Route not found: {path}")
        except PermissionError as exc:
            self._send_error_json(HTTPStatus.FORBIDDEN, str(exc))
        except FileNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, str(exc))
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Server error: {exc}")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/api/ingest":
                self._handle_ingest(qs)
                return
            if path.startswith("/api/skills/"):
                rest = path[len("/api/skills/") :]
                parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
                if len(parts) == 2 and parts[1] == "verify":
                    self._handle_verify_skill(parts[0])
                    return
                if len(parts) == 2 and parts[1] == "visibility":
                    self._handle_update_visibility(parts[0])
                    return
                if len(parts) == 2 and parts[1] == "report":
                    self._handle_report_skill(parts[0])
                    return

            self._send_error_json(HTTPStatus.NOT_FOUND, f"Route not found: {path}")
        except PublishValidationError as exc:
            self._send_publish_validation_error(exc)
        except PermissionError as exc:
            self._send_error_json(HTTPStatus.FORBIDDEN, str(exc))
        except FileNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, str(exc))
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Server error: {exc}")

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/skills/"):
                rest = path[len("/api/skills/") :]
                parts = [urllib.parse.unquote(p) for p in rest.split("/") if p]
                if len(parts) == 2 and parts[1] == "visibility":
                    self._handle_update_visibility(parts[0])
                    return
            self._send_error_json(HTTPStatus.NOT_FOUND, f"Route not found: {path}")
        except PublishValidationError as exc:
            self._send_publish_validation_error(exc)
        except PermissionError as exc:
            self._send_error_json(HTTPStatus.FORBIDDEN, str(exc))
        except FileNotFoundError as exc:
            self._send_error_json(HTTPStatus.NOT_FOUND, str(exc))
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Server error: {exc}")

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _serve_static(self, filename: str) -> None:
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            raise PermissionError("Invalid static asset path.")
        target = (WEB_ASSETS_DIR / filename).resolve()
        if not target.is_relative_to(WEB_ASSETS_DIR.resolve()) or not target.is_file():
            raise FileNotFoundError(f"Static asset not found: {filename}")
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self._send_bytes(target.read_bytes(), content_type=ctype or "application/octet-stream")

    def _handle_list_skills(self, qs: dict[str, list[str]]) -> None:
        category = (qs.get("category") or [""])[0].strip() or None
        visibility = (qs.get("visibility") or [""])[0].strip().lower() or None
        query = (qs.get("q") or [""])[0].strip()
        all_skills = list_skills(self.server.library_dir, visibility=visibility)
        categories = sorted({s["category"] for s in all_skills if s.get("category")})

        if query:
            items = search_skills(
                self.server.library_dir,
                query,
                category=category,
                visibility=visibility,
            )
        else:
            items = list_skills(
                self.server.library_dir,
                category=category,
                visibility=visibility,
            )

        self._send_json(
            {
                "skills": items,
                "categories": categories,
                "total": len(items),
                "visibility": visibility or "all",
            }
        )

    def _handle_skill_get(self, rest: str, qs: dict[str, list[str]]) -> None:
        segments = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg != ""]
        if not segments:
            raise FileNotFoundError("Skill identifier is required.")
        slug = segments[0]

        if len(segments) == 1:
            detail = get_skill_detail(self.server.library_dir, slug)
            self._send_json(detail)
            return

        action = segments[1]
        skill_dir = resolve_skill_dir(self.server.library_dir, slug)

        if action == "raw" and len(segments) == 2:
            raw_bytes = (skill_dir / "SKILL.md").read_bytes()
            headers: dict[str, str] = {}
            if _parse_bool((qs.get("download") or [""])[0]):
                headers["Content-Disposition"] = f'attachment; filename="{skill_dir.name}-SKILL.md"'
            self._send_bytes(
                raw_bytes,
                content_type="text/markdown; charset=utf-8",
                extra_headers=headers,
            )
            return

        if action == "export.zip" and len(segments) == 2:
            zip_bytes = export_skill_zip_bytes(skill_dir)
            self._send_bytes(
                zip_bytes,
                content_type="application/zip",
                extra_headers={
                    "Content-Disposition": f'attachment; filename="{skill_dir.name}-skill.zip"'
                },
            )
            return

        if action == "package.zip" and len(segments) == 2:
            doc, zip_bytes = build_github_package_zip_bytes(skill_dir)
            self._send_bytes(
                zip_bytes,
                content_type="application/zip",
                extra_headers={
                    "Content-Disposition": f'attachment; filename="{doc.name}-github-package.zip"'
                },
            )
            return

        if action == "reports" and len(segments) == 2:
            reports = list_skill_reports(self.server.library_dir, slug)
            self._send_json({"skill_id": skill_dir.name, "reports": reports, "total": len(reports)})
            return

        if action == "references" and len(segments) >= 3:
            rel_ref = "/".join(segments[2:])
            ref_path, raw_bytes, is_text = read_reference_file(skill_dir, rel_ref)
            ctype, _ = mimetypes.guess_type(str(ref_path))
            if is_text:
                ctype = (ctype or "text/plain") + "; charset=utf-8"
            self._send_bytes(raw_bytes, content_type=ctype or "application/octet-stream")
            return

        raise FileNotFoundError(f"Unknown skill sub-route: {rest}")

    def _handle_verify_skill(self, slug: str) -> None:
        skill_dir = resolve_skill_dir(self.server.library_dir, slug)
        report = verify_skill(skill_dir)
        detail = get_skill_detail(self.server.library_dir, slug)
        self._send_json(
            {
                "skill": detail,
                "verification": {
                    "verified_at": report.verified_at,
                    "verified_count": report.verified_count,
                    "partial_count": report.partial_count,
                    "unverified_count": report.unverified_count,
                    "results": [
                        {
                            "step_index": r.step_index,
                            "tag": r.tag,
                            "summary": r.summary,
                            "status": r.status,
                            "reason": r.reason,
                        }
                        for r in report.results
                    ],
                },
            }
        )

    def _handle_update_visibility(self, slug: str) -> None:
        body = self._read_json_body()
        visibility = str(body.get("visibility") or "").strip().lower()
        if visibility not in VALID_VISIBILITIES:
            raise ValueError(
                f"Invalid visibility '{visibility}'. Choose one of: {', '.join(VALID_VISIBILITIES)}."
            )
        updated = update_skill_visibility(
            self.server.library_dir,
            slug,
            visibility,
            group_id=body.get("group_id"),
            share_url=body.get("share_url"),
            remote_id=body.get("remote_id"),
        )
        warnings = [updated["ymyl_warning_banner"]] if updated.get("ymyl_flagged") else []
        self._send_json({"skill": updated, "warnings": warnings})

    def _handle_report_skill(self, slug: str) -> None:
        body = self._read_json_body()
        reason = str(body.get("reason") or "").strip()
        details = body.get("details", "")
        if details is None:
            details = ""
        elif not isinstance(details, str):
            raise ValueError("details must be a string.")
        reporter = str(body.get("reporter") or "local-user").strip() or "local-user"
        report = submit_skill_report(
            self.server.library_dir,
            slug,
            reason=reason,
            details=details,
            reporter=reporter,
        )
        cfg = self.server.get_public_config()
        mode = cfg["mode"]
        self._send_json(
            {
                "report": report,
                "mode": mode,
                "persisted": "local",
                "message": (
                    "Report recorded for moderation review."
                    if mode == "supabase"
                    else "Report recorded in local preview mode (Supabase not configured)."
                ),
            },
            status=HTTPStatus.CREATED,
        )

    def _handle_ingest(self, qs: dict[str, list[str]]) -> None:
        ctype = self.headers.get("Content-Type", "")
        raw_body = self._read_body()
        fields: dict[str, str] = {}
        files: dict[str, tuple[str, bytes]] = {}

        if ctype.lower().startswith("multipart/form-data"):
            fields, files = parse_multipart_form_data(ctype, raw_body)
        else:
            if raw_body:
                try:
                    data = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ValueError(f"Invalid JSON payload: {exc}")
                if not isinstance(data, dict):
                    raise ValueError("JSON payload must be an object.")
                for k, v in data.items():
                    if v is not None:
                        fields[str(k)] = str(v) if not isinstance(v, bool) else ("true" if v else "false")

        raw_category = (fields.get("category") or "").strip()
        if not raw_category:
            raise ValueError("Category is required (e.g. devops/git).")
        category = normalize_category(raw_category)

        source = (fields.get("source") or fields.get("youtube_url") or fields.get("url") or "").strip()
        title = (fields.get("title") or "").strip() or None
        published_at = (fields.get("published_at") or fields.get("date") or "").strip() or None
        transcript_text = (fields.get("transcript_text") or "").strip()
        verify = _parse_bool(fields.get("verify"))
        keep_video = _parse_bool(fields.get("keep_video"))
        run_async = _parse_bool((qs.get("async") or [""])[0]) or _parse_bool(fields.get("async"))

        # Classify uploaded files (supports dedicated `video_file` / `transcript_file` or unified `file`)
        video_upload: tuple[str, bytes] | None = files.get("video_file")
        transcript_upload: tuple[str, bytes] | None = files.get("transcript_file")
        generic_upload = files.get("file")
        if generic_upload is not None:
            fname, fbytes = generic_upload
            ext = Path(fname).suffix.lower()
            if ext in _VIDEO_EXTS and video_upload is None:
                video_upload = (fname, fbytes)
            elif ext in _TRANSCRIPT_EXTS and transcript_upload is None:
                transcript_upload = (fname, fbytes)
            elif video_upload is None and not source:
                # Default unknown binary/text upload based on UTF-8 decodability
                try:
                    fbytes.decode("utf-8")
                    transcript_upload = (fname, fbytes)
                except UnicodeDecodeError:
                    video_upload = (fname, fbytes)

        if not source and video_upload is None and transcript_upload is None and not transcript_text:
            raise ValueError(
                "Provide a YouTube URL/ID, upload a local video or transcript file, or supply transcript text."
            )

        if not source:
            if video_upload is not None:
                source = Path(video_upload[0]).stem
            elif transcript_upload is not None:
                source = Path(transcript_upload[0]).stem
            else:
                source = title or f"local-{category.replace('/', '-')}"

        # Optional per-request BYOK LLM headers (never logged, stored, echoed, or written to os.environ)
        llm_api_key = (self.headers.get("X-LLM-API-Key") or "").strip() or None
        llm_provider = (self.headers.get("X-LLM-Provider") or "").strip() or None
        llm_model = (self.headers.get("X-LLM-Model") or "").strip() or None
        llm_base_url = (self.headers.get("X-LLM-Base-Url") or "").strip() or None

        def _execute_ingest(job_id: str | None = None) -> dict[str, Any]:
            tmp_dir = Path(tempfile.mkdtemp(prefix="skill-base-upload-"))
            try:
                if job_id:
                    self.server.set_job_state(
                        job_id,
                        status="running",
                        stage="preparing",
                        progress=15,
                        message="Preparing source inputs...",
                    )

                local_video_path: Path | None = None
                transcript_path: Path | None = None

                if video_upload is not None:
                    vname, vbytes = video_upload
                    local_video_path = tmp_dir / (Path(vname).name or "upload.mp4")
                    local_video_path.write_bytes(vbytes)

                if transcript_upload is not None:
                    tname, tbytes = transcript_upload
                    transcript_path = tmp_dir / (Path(tname).name or "transcript.txt")
                    transcript_path.write_bytes(tbytes)
                elif transcript_text:
                    transcript_path = tmp_dir / "transcript.txt"
                    transcript_path.write_text(transcript_text, encoding="utf-8")

                if job_id:
                    self.server.set_job_state(
                        job_id,
                        stage="ingesting",
                        progress=45,
                        message=f"Ingesting '{source}' into category '{category}'...",
                    )

                result = ingest_into_library(
                    source,
                    category,
                    self.server.library_dir,
                    local_video=local_video_path,
                    transcript_file=transcript_path,
                    title=title,
                    published_at=published_at,
                    verify=verify,
                    keep_video=keep_video,
                    llm_api_key=llm_api_key,
                    llm_provider=llm_provider,
                    llm_model=llm_model,
                    llm_base_url=llm_base_url,
                )

                # If user uploaded a local video and explicitly checked keep_video, preserve a copy
                if keep_video and local_video_path is not None and local_video_path.is_file():
                    kept_dir = result.skill_dir / "videos"
                    kept_dir.mkdir(parents=True, exist_ok=True)
                    kept_target = kept_dir / local_video_path.name
                    shutil.copy2(local_video_path, kept_target)
                    result.ingested.kept_video_path = str(kept_target)

                if job_id:
                    self.server.set_job_state(
                        job_id,
                        stage="finalizing",
                        progress=90,
                        message="Loading updated canonical SKILL.md...",
                    )

                detail = get_skill_detail(self.server.library_dir, result.document.name)
                safe_warnings = [
                    _sanitize_secret(str(w), llm_api_key) for w in result.ingested.warnings
                ]
                payload = {
                    "skill": detail,
                    "merged": result.merged,
                    "warnings": safe_warnings,
                    "extractor_used": result.extractor_used,
                    "keyframes_attached": result.keyframes_attached,
                    "stats": {
                        "video_id": result.ingested.metadata.video_id,
                        "title": result.ingested.metadata.title,
                        "transcript_segments": len(result.ingested.transcript),
                        "keyframes": len(result.ingested.keyframes),
                        "keyframes_attached": result.keyframes_attached,
                        "extractor_used": result.extractor_used,
                        "temp_video_deleted": result.ingested.temp_video_deleted,
                        "kept_video_path": result.ingested.kept_video_path,
                    },
                    "verification": (
                        {
                            "verified_at": result.verification_report.verified_at,
                            "verified_count": result.verification_report.verified_count,
                            "partial_count": result.verification_report.partial_count,
                            "unverified_count": result.verification_report.unverified_count,
                        }
                        if result.verification_report is not None
                        else None
                    ),
                }
                if job_id:
                    self.server.set_job_state(
                        job_id,
                        status="done",
                        stage="done",
                        progress=100,
                        message=(
                            f"Merged into '{detail['name']}'"
                            if result.merged
                            else f"Created canonical skill '{detail['name']}'"
                        ),
                        result=payload,
                    )
                return payload
            except Exception as exc:
                safe_msg = _sanitize_secret(str(exc), llm_api_key)
                if job_id:
                    self.server.set_job_state(
                        job_id,
                        status="error",
                        stage="error",
                        progress=100,
                        error=safe_msg,
                        message=f"Ingest failed: {safe_msg}",
                    )
                if safe_msg != str(exc):
                    raise RuntimeError(safe_msg) from None
                raise
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

        if run_async:
            job_id = uuid.uuid4().hex[:12]
            job = self.server.set_job_state(
                job_id,
                status="queued",
                stage="queued",
                progress=5,
                message="Queued ingestion job...",
                result=None,
                error=None,
            )

            def _worker() -> None:
                try:
                    _execute_ingest(job_id=job_id)
                except Exception:
                    # Error already captured into job state
                    pass

            threading.Thread(target=_worker, daemon=True).start()
            self._send_json(job, status=HTTPStatus.ACCEPTED)
            return

        payload = _execute_ingest(job_id=None)
        self._send_json(payload, status=HTTPStatus.OK)


def create_server(
    host: str = "127.0.0.1",
    port: int | None = None,
    *,
    library_dir: str | Path = "skills",
    dotenv_path: str | Path | None = None,
    supabase_url: str | None = None,
    supabase_anon_key: str | None = None,
    cors_allowed_origins: str | None = None,
) -> SkillBaseWebServer:
    """Create and bind a `SkillBaseWebServer` instance (useful for both CLI and automated tests)."""
    resolved_port = get_default_port() if port is None else port
    return SkillBaseWebServer(
        (host, resolved_port),
        library_dir=library_dir,
        dotenv_path=dotenv_path,
        supabase_url=supabase_url,
        supabase_anon_key=supabase_anon_key,
        cors_allowed_origins=cors_allowed_origins,
    )


def run_server(
    host: str = "127.0.0.1",
    port: int | None = None,
    *,
    library_dir: str | Path = "skills",
) -> int:
    """Run the skill-base Web UI until interrupted."""
    resolved_port = get_default_port() if port is None else port
    server = create_server(host, resolved_port, library_dir=library_dir)
    actual_host, actual_port = server.server_address[:2]
    cfg = server.get_public_config()
    mode_label = "Supabase Sharing Enabled" if cfg["supabase_configured"] else "Local Mode (100% offline)"
    print(f"skill-base Web UI running at http://{actual_host}:{actual_port}")
    print(f"Library: {Path(library_dir).resolve()} | Mode: {mode_label}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping skill-base Web UI...")
    finally:
        server.server_close()
    return 0
