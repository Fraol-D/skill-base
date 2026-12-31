"""Tests for the Lean Web UI HTTP server & REST API routes."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from v2s.library import ingest_into_library
from v2s.server import create_server


SAMPLE_TRANSCRIPT = """\
[00:15] Run `python --version` to verify Python runtime.
[00:45] Choose between rebase vs merge depending on repository history policy.
[01:20] Obtain SSH deploy credentials from your administrator before pushing.
"""


def _encode_multipart(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> tuple[str, bytes]:
    boundary = "----V2STestBoundary7MA4YWxkTrZu0gW"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    for name, (filename, content, content_type) in (files or {}).items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class TestWebServerAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tdir = Path(self._tmp.name)
        self.lib = self.tdir / "skills"

        # Seed one canonical YouTube-sourced skill
        tr = self.tdir / "git.txt"
        tr.write_text(SAMPLE_TRANSCRIPT, encoding="utf-8")
        ingest_into_library(
            "https://www.youtube.com/watch?v=hwP7WQkmECE",
            "devops/git",
            self.lib,
            transcript_file=tr,
            title="Git in 100 Seconds",
            published_at="2026-01-15",
            verify=True,
            yt_dlp_bin="",
            ffmpeg_bin="",
        )

        # Ensure clean Local Mode environment by default
        self.server = create_server(
            "127.0.0.1",
            0,
            library_dir=self.lib,
            supabase_url="",
            supabase_anon_key="",
        )
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def _req(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read()

    def test_static_spa_and_health_and_local_config(self) -> None:
        status, headers, html = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"skill-base", html)

        status_css, _, css = self._req("/static/app.css")
        self.assertEqual(status_css, 200)
        self.assertIn(b"--accent", css)

        status_js, _, js = self._req("/static/app.js")
        self.assertEqual(status_js, 200)
        self.assertIn(b"/api/ingest", js)

        status_h, _, raw_h = self._req("/api/health")
        self.assertEqual(status_h, 200)
        health = json.loads(raw_h.decode("utf-8"))
        self.assertEqual(health["status"], "ok")

        status_c, _, raw_c = self._req("/api/config")
        self.assertEqual(status_c, 200)
        cfg = json.loads(raw_c.decode("utf-8"))
        self.assertEqual(cfg["mode"], "local")
        self.assertFalse(cfg["supabase_configured"])
        self.assertEqual(cfg["supabase_url"], "")

    def test_supabase_configured_mode(self) -> None:
        sb_server = create_server(
            "127.0.0.1",
            0,
            library_dir=self.lib,
            supabase_url="https://demo.supabase.co/",
            supabase_anon_key="anon-test-key",
        )
        host, port = sb_server.server_address[:2]
        t = threading.Thread(target=sb_server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/api/config", timeout=10) as resp:
                cfg = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(cfg["mode"], "supabase")
            self.assertTrue(cfg["supabase_configured"])
            self.assertEqual(cfg["supabase_url"], "https://demo.supabase.co")
            self.assertEqual(cfg["supabase_anon_key"], "anon-test-key")
        finally:
            sb_server.shutdown()
            sb_server.server_close()
            t.join(timeout=5)

    def test_list_search_detail_and_youtube_timestamps(self) -> None:
        status, _, raw = self._req("/api/skills")
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["categories"], ["devops/git"])
        self.assertEqual(data["skills"][0]["slug"], "devops-git")
        self.assertEqual(data["skills"][0]["visibility"], "private")

        # Search query filter
        status_q, _, raw_q = self._req("/api/skills?q=rebase")
        self.assertEqual(status_q, 200)
        self.assertEqual(json.loads(raw_q.decode("utf-8"))["total"], 1)

        status_miss, _, raw_miss = self._req("/api/skills?q=kubernetes-nomatch")
        self.assertEqual(status_miss, 200)
        self.assertEqual(json.loads(raw_miss.decode("utf-8"))["total"], 0)

        # Detail endpoint includes clickable YouTube timestamp URLs & verification badges
        status_d, _, raw_d = self._req("/api/skills/devops-git")
        self.assertEqual(status_d, 200)
        detail = json.loads(raw_d.decode("utf-8"))
        self.assertEqual(detail["category"], "devops/git")
        self.assertEqual(len(detail["steps"]), 3)
        self.assertEqual(detail["steps"][0]["tag"], "EXECUTE")
        self.assertEqual(detail["steps"][0]["status"], "verified")
        self.assertEqual(
            detail["steps"][0]["provenance"][0]["youtube_url"],
            "https://www.youtube.com/watch?v=hwP7WQkmECE&t=15s",
        )
        self.assertEqual(detail["steps"][1]["tag"], "DECIDE")
        self.assertEqual(detail["steps"][2]["tag"], "HAND OFF")

        # Raw SKILL.md download
        status_r, headers_r, raw_md = self._req("/api/skills/devops-git/raw?download=1")
        self.assertEqual(status_r, 200)
        self.assertIn("attachment", headers_r.get("Content-Disposition", ""))
        self.assertIn(b"name: devops-git", raw_md)

    def test_reference_read_and_path_traversal_blocked(self) -> None:
        status, _, body = self._req("/api/skills/devops-git/references/commands.md")
        self.assertEqual(status, 200)
        self.assertIn(b"python --version", body)

        # Path traversal attempt via percent-encoded ..
        status_t, _, err = self._req("/api/skills/devops-git/references/%2e%2e/SKILL.md")
        self.assertEqual(status_t, 403)
        self.assertIn("traversal", json.loads(err.decode("utf-8"))["error"].lower())

    def test_export_zip_and_github_package_zip(self) -> None:
        st_exp, hdr_exp, exp_bytes = self._req("/api/skills/devops-git/export.zip")
        self.assertEqual(st_exp, 200)
        self.assertIn("application/zip", hdr_exp.get("Content-Type", ""))
        with zipfile.ZipFile(io.BytesIO(exp_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("devops-git/SKILL.md", names)
            self.assertIn("devops-git/references/commands.md", names)

        st_pkg, hdr_pkg, pkg_bytes = self._req("/api/skills/devops-git/package.zip")
        self.assertEqual(st_pkg, 200)
        self.assertIn("github-package.zip", hdr_pkg.get("Content-Disposition", ""))
        with zipfile.ZipFile(io.BytesIO(pkg_bytes), "r") as zf:
            names = set(zf.namelist())
            for req_file in (
                "SKILL.md",
                "README.md",
                ".gitignore",
                "LICENSE",
                "skill-package.json",
                "references/commands.md",
            ):
                self.assertIn(req_file, names)

    def test_visibility_update_and_validation(self) -> None:
        # Invalid visibility -> 400
        st_bad, _, _ = self._req(
            "/api/skills/devops-git/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "secret-club"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 400)

        # Valid update to public
        st_pub, _, raw_pub = self._req(
            "/api/skills/devops-git/visibility",
            method="PATCH",
            body=json.dumps(
                {"visibility": "public", "share_url": "http://localhost:8765/?share=abc123"}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_pub, 200)
        pub_skill = json.loads(raw_pub.decode("utf-8"))["skill"]
        self.assertEqual(pub_skill["visibility"], "public")
        self.assertEqual(pub_skill["share_url"], "http://localhost:8765/?share=abc123")

        # Valid update to group
        st_grp, _, raw_grp = self._req(
            "/api/skills/devops-git/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "group", "group_id": "grp-42"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_grp, 200)
        grp_skill = json.loads(raw_grp.decode("utf-8"))["skill"]
        self.assertEqual(grp_skill["visibility"], "group")
        self.assertEqual(grp_skill["group_id"], "grp-42")

        # Persisted on reload
        st_get, _, raw_get = self._req("/api/skills/devops-git")
        self.assertEqual(st_get, 200)
        reloaded = json.loads(raw_get.decode("utf-8"))
        self.assertEqual(reloaded["visibility"], "group")
        self.assertEqual(reloaded["group_id"], "grp-42")

    def test_ingest_validation_and_multipart_upload_and_async_job(self) -> None:
        # Missing category -> 400
        st_no_cat, _, err_cat = self._req(
            "/api/ingest",
            method="POST",
            body=json.dumps({"youtube_url": "https://youtu.be/hwP7WQkmECE"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_no_cat, 400)
        self.assertIn("category", json.loads(err_cat.decode("utf-8"))["error"].lower())

        # Missing source/file -> 400
        st_no_src, _, _ = self._req(
            "/api/ingest",
            method="POST",
            body=json.dumps({"category": "backend/docker"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_no_src, 400)

        # Multipart transcript file upload (sync)
        ctype, payload = _encode_multipart(
            fields={
                "category": "backend/docker",
                "title": "Docker Quickstart",
                "verify": "true",
            },
            files={
                "file": (
                    "docker_notes.txt",
                    b"[00:08] Run `echo docker-ok` to verify shell.\n",
                    "text/plain",
                )
            },
        )
        st_ok, _, raw_ok = self._req(
            "/api/ingest",
            method="POST",
            body=payload,
            headers={"Content-Type": ctype},
        )
        self.assertEqual(st_ok, 200)
        res = json.loads(raw_ok.decode("utf-8"))
        self.assertEqual(res["skill"]["slug"], "backend-docker")
        self.assertEqual(res["skill"]["steps"][0]["status"], "verified")
        self.assertFalse(res["merged"])

        # Async job ingest merges into the same category
        ctype2, payload2 = _encode_multipart(
            fields={
                "category": "backend/docker",
                "title": "Docker Part 2",
                "verify": "true",
            },
            files={
                "transcript_file": (
                    "docker_part2.txt",
                    b"[00:12] Run `python --version` to verify Python.\n",
                    "text/plain",
                )
            },
        )
        st_async, _, raw_async = self._req(
            "/api/ingest?async=1",
            method="POST",
            body=payload2,
            headers={"Content-Type": ctype2},
        )
        self.assertEqual(st_async, 202)
        job_id = json.loads(raw_async.decode("utf-8"))["job_id"]

        final_job = None
        for _ in range(40):
            _, _, jraw = self._req(f"/api/jobs/{job_id}")
            final_job = json.loads(jraw.decode("utf-8"))
            if final_job["status"] in ("done", "error"):
                break
            time.sleep(0.1)

        self.assertIsNotNone(final_job)
        self.assertEqual(final_job["status"], "done")
        self.assertTrue(final_job["result"]["merged"])
        self.assertEqual(len(final_job["result"]["skill"]["steps"]), 2)

    def test_verify_endpoint(self) -> None:
        st, _, raw = self._req("/api/skills/devops-git/verify", method="POST")
        self.assertEqual(st, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["verification"]["verified_count"], 1)
        self.assertEqual(body["verification"]["unverified_count"], 2)
        self.assertEqual(body["skill"]["slug"], "devops-git")


if __name__ == "__main__":
    unittest.main()
