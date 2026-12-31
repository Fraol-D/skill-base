"""Tests for split production deployment config: /healthz, CORS, PORT fallback, Dockerfile, and Web UI."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from skill_base.cli import build_parser
from skill_base.server import create_server

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def running_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    server = create_server(
        "127.0.0.1",
        0,
        library_dir=tmp_path / "skills",
        supabase_url="",
        supabase_anon_key="",
    )
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        headers=headers or {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def test_healthz_returns_200_ok_json(running_server: str) -> None:
    status, headers, body = _request(running_server, "/healthz")
    assert status == 200
    assert "application/json" in headers.get("content-type", "")
    assert json.loads(body.decode("utf-8")) == {"status": "ok"}


def test_options_preflight_default_wildcard_cors(running_server: str) -> None:
    for path in ("/api/skills", "/healthz", "/api/ingest"):
        status, headers, body = _request(
            running_server,
            path,
            method="OPTIONS",
            headers={"Origin": "https://skill-base.vercel.app"},
        )
        assert status == 204
        assert body == b""
        assert headers.get("access-control-allow-origin") == "*"
        assert "OPTIONS" in headers.get("access-control-allow-methods", "")
        assert "PATCH" in headers.get("access-control-allow-methods", "")
        assert "DELETE" in headers.get("access-control-allow-methods", "")
        assert "Content-Type" in headers.get("access-control-allow-headers", "")
        assert "Authorization" in headers.get("access-control-allow-headers", "")
        assert "X-Requested-With" in headers.get("access-control-allow-headers", "")


def test_get_api_skills_includes_default_cors_headers(running_server: str) -> None:
    status, headers, body = _request(
        running_server,
        "/api/skills",
        headers={"Origin": "https://skill-base.vercel.app"},
    )
    assert status == 200
    assert "skills" in json.loads(body.decode("utf-8"))
    assert headers.get("access-control-allow-origin") == "*"
    assert "GET" in headers.get("access-control-allow-methods", "")
    assert "Content-Type" in headers.get("access-control-allow-headers", "")


def test_cors_allowed_origins_allowlist_matching_and_non_matching(
    running_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        " https://skill-base.vercel.app/ , https://preview.example.com ",
    )

    # Matching Origin (normalized without trailing slash) echoed with Vary: Origin
    st_match, hdr_match, _ = _request(
        running_server,
        "/api/skills",
        headers={"Origin": "https://skill-base.vercel.app"},
    )
    assert st_match == 200
    assert hdr_match.get("access-control-allow-origin") == "https://skill-base.vercel.app"
    assert hdr_match.get("vary") == "Origin"
    assert "PATCH" in hdr_match.get("access-control-allow-methods", "")
    assert "Authorization" in hdr_match.get("access-control-allow-headers", "")

    # Preflight OPTIONS with matching Origin
    st_opt_match, hdr_opt_match, _ = _request(
        running_server,
        "/api/skills",
        method="OPTIONS",
        headers={"Origin": "https://preview.example.com"},
    )
    assert st_opt_match == 204
    assert hdr_opt_match.get("access-control-allow-origin") == "https://preview.example.com"
    assert hdr_opt_match.get("vary") == "Origin"

    # Non-matching Origin omits Access-Control-Allow-Origin
    st_miss, hdr_miss, _ = _request(
        running_server,
        "/api/skills",
        headers={"Origin": "https://evil.example.org"},
    )
    assert st_miss == 200
    assert "access-control-allow-origin" not in hdr_miss

    st_opt_miss, hdr_opt_miss, _ = _request(
        running_server,
        "/api/skills",
        method="OPTIONS",
        headers={"Origin": "https://evil.example.org"},
    )
    assert st_opt_miss == 204
    assert "access-control-allow-origin" not in hdr_opt_miss

    # Blank CORS_ALLOWED_ORIGINS falls back to "*"
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "   ")
    st_blank, hdr_blank, _ = _request(
        running_server,
        "/api/skills",
        headers={"Origin": "https://anything.example.com"},
    )
    assert st_blank == 200
    assert hdr_blank.get("access-control-allow-origin") == "*"


def test_cli_port_env_var_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PORT", raising=False)
    args_default = build_parser().parse_args(["serve"])
    assert args_default.port == 8765

    monkeypatch.setenv("PORT", "10000")
    args_env = build_parser().parse_args(["serve"])
    assert args_env.port == 10000

    args_explicit = build_parser().parse_args(["serve", "--port", "9123"])
    assert args_explicit.port == 9123


def test_root_static_assets_and_web_api_base(running_server: str) -> None:
    # Both root-level (/app.css, /app.js for Vercel parity) and /static/* work locally
    for path in ("/app.css", "/app.js", "/static/app.css", "/static/app.js"):
        st, _, body = _request(running_server, path)
        assert st == 200
        assert len(body) > 0

    index_html = (REPO_ROOT / "skill_base" / "web" / "index.html").read_text(encoding="utf-8")
    assert 'href="./app.css"' in index_html
    assert 'src="./app.js"' in index_html

    app_js = (REPO_ROOT / "skill_base" / "web" / "app.js").read_text(encoding="utf-8")
    assert "SKILL_BASE_API_URL" in app_js
    assert "API_BASE" in app_js


def test_dockerfile_and_dockerignore_exist_with_expected_content() -> None:
    dockerfile = REPO_ROOT / "Dockerfile"
    dockerignore = REPO_ROOT / ".dockerignore"

    assert dockerfile.is_file()
    assert dockerignore.is_file()

    df_text = dockerfile.read_text(encoding="utf-8")
    assert "FROM python:3.13-slim" in df_text
    assert "ffmpeg" in df_text
    assert "ca-certificates" in df_text
    assert "yt-dlp" in df_text
    assert "PYTHONUNBUFFERED=1" in df_text
    assert "EXPOSE 8765" in df_text
    assert "${PORT:-8765}" in df_text
    assert "${SKILL_BASE_LIBRARY:-/tmp/skill-base-library}" in df_text

    di_lines = {line.strip() for line in dockerignore.read_text(encoding="utf-8").splitlines()}
    for expected in (
        ".git",
        ".pytest_cache",
        "__pycache__",
        "*.pyc",
        ".env",
        ".live_smoke",
        "tests",
        ".venv",
        "venv",
        "*.egg-info",
    ):
        assert expected in di_lines


def test_vercel_json_exists_and_rewrites_to_render_backend() -> None:
    vercel_config_path = REPO_ROOT / "skill_base" / "web" / "vercel.json"
    assert vercel_config_path.is_file()

    config = json.loads(vercel_config_path.read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    rewrites = config.get("rewrites")
    assert isinstance(rewrites, list)

    rewrite_map = {
        entry["source"]: entry["destination"]
        for entry in rewrites
        if isinstance(entry, dict) and "source" in entry and "destination" in entry
    }
    assert (
        rewrite_map.get("/api/:path*")
        == "https://skill-base-api.onrender.com/api/:path*"
    )
    assert (
        rewrite_map.get("/healthz")
        == "https://skill-base-api.onrender.com/healthz"
    )
