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

from skill_base.library import ingest_into_library
from skill_base.models import SkillDocument, SkillStep
from skill_base.server import create_server
from skill_base.skill_io import write_skill_folder


SAMPLE_TRANSCRIPT = """\
[00:15] Run `python --version` to verify Python runtime.
[00:45] Choose between rebase vs merge depending on repository history policy.
[01:20] Obtain SSH deploy credentials from your administrator before pushing.
"""


def _encode_multipart(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]] | None = None,
) -> tuple[str, bytes]:
    boundary = "----SkillBaseTestBoundary7MA4YWxkTrZu0gW"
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

    def test_guardrails_private_default_and_verified_first_public_ranking_and_ui_badges(self) -> None:
        # Web UI HTML/JS exposes Curator Verified badge, YMYL warning banner, and Report / Flag button
        st_html, _, html_bytes = self._req("/")
        self.assertEqual(st_html, 200)
        html_text = html_bytes.decode("utf-8")
        self.assertIn("Curator Verified", html_text)
        self.assertIn("ymyl-warning-banner", html_text)
        self.assertIn("Report / Flag", html_text)

        st_js, _, js_bytes = self._req("/static/app.js")
        self.assertEqual(st_js, 200)
        self.assertIn(b"/report", js_bytes)

        # Seed 4 public skills across all verification tiers + 1 private skill
        def _write_public_skill(
            slug: str,
            category: str,
            step_status: str,
            *,
            curator_verified: bool = False,
            visibility: str = "public",
        ) -> None:
            doc = SkillDocument(
                name=slug,
                description=f"Canonical workflow guide for {category}.",
                category=category,
                updated_at="2026-12-31T10:00:00Z",
                steps=[
                    SkillStep(
                        tag="EXECUTE",
                        summary=f"Run workflow check for {slug}",
                        sources=["vidRank0001@00:10"],
                        status=step_status,
                        commands=["python --version"],
                    ),
                    SkillStep(
                        tag="DECIDE",
                        summary=f"Choose workflow option for {slug}",
                        sources=["vidRank0001@00:45"],
                        status="unverified",
                    ),
                ],
                extra_metadata={
                    "visibility": visibility,
                    "curator_verified": curator_verified,
                },
            )
            write_skill_folder(self.lib / slug, doc)

        _write_public_skill("alpha-unverified", "ops/alpha", "unverified", curator_verified=False)
        _write_public_skill("beta-partial", "ops/beta", "partial", curator_verified=False)
        _write_public_skill("gamma-verified", "ops/gamma", "verified", curator_verified=False)
        _write_public_skill("delta-curator", "ops/delta", "unverified", curator_verified=True)
        _write_public_skill(
            "omega-private-curator",
            "ops/omega",
            "verified",
            curator_verified=True,
            visibility="private",
        )

        # Public listing endpoint excludes private skills and ranks curator -> verified -> partial -> unverified
        st_pub, _, raw_pub = self._req("/api/skills?visibility=public")
        self.assertEqual(st_pub, 200)
        pub_data = json.loads(raw_pub.decode("utf-8"))
        self.assertEqual(
            [s["slug"] for s in pub_data["skills"]],
            ["delta-curator", "gamma-verified", "beta-partial", "alpha-unverified"],
        )
        self.assertTrue(pub_data["skills"][0]["curator_verified"])
        self.assertEqual(pub_data["skills"][1]["verification_status"], "verified")
        self.assertEqual(pub_data["skills"][2]["verification_status"], "partial")
        self.assertEqual(pub_data["skills"][3]["verification_status"], "unverified")

        # Dedicated public discovery alias + search query keep verified-first ordering
        st_search, _, raw_search = self._req("/api/public/skills?q=workflow")
        self.assertEqual(st_search, 200)
        search_data = json.loads(raw_search.decode("utf-8"))
        self.assertEqual(
            [s["slug"] for s in search_data["skills"]],
            ["delta-curator", "gamma-verified", "beta-partial", "alpha-unverified"],
        )

    def test_guardrails_ymyl_public_block_and_private_group_warning_banner(self) -> None:
        tr_ymyl = self.tdir / "medical.txt"
        tr_ymyl.write_text(
            "[00:10] Review insulin prescription dosage with your physician before adjusting.\n"
            "[00:40] Track blood pressure symptoms and clinical notes daily.\n",
            encoding="utf-8",
        )
        ingest_into_library(
            "local-medical-1",
            "medical/pharmacy",
            self.lib,
            transcript_file=tr_ymyl,
            title="Insulin Prescription Dosage Guide",
            published_at="2026-03-01",
        )

        # Private default + YMYL warning banner populated
        st_get, _, raw_get = self._req("/api/skills/medical-pharmacy")
        self.assertEqual(st_get, 200)
        detail = json.loads(raw_get.decode("utf-8"))
        self.assertEqual(detail["visibility"], "private")
        self.assertTrue(detail["ymyl_flagged"])
        self.assertIn("medical", detail["ymyl_domains"])
        self.assertIn("not professional", detail["ymyl_warning_banner"].lower())

        # Hard-blocked from public publishing with HTTP 400
        st_pub, _, raw_pub = self._req(
            "/api/skills/medical-pharmacy/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_pub, 400)
        err_body = json.loads(raw_pub.decode("utf-8"))
        self.assertIn("ymyl", err_body["error"].lower())
        self.assertTrue(err_body["ymyl"]["is_ymyl"])
        self.assertIn("medical", err_body["ymyl"]["domains"])

        # Allowed in group visibility with explicit non-advice warning banner
        st_grp, _, raw_grp = self._req(
            "/api/skills/medical-pharmacy/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "group", "group_id": "friends-study"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_grp, 200)
        grp_body = json.loads(raw_grp.decode("utf-8"))
        self.assertEqual(grp_body["skill"]["visibility"], "group")
        self.assertTrue(grp_body["skill"]["ymyl_flagged"])
        self.assertTrue(any("not professional" in w.lower() for w in grp_body["warnings"]))

    def test_guardrails_pre_publish_gate_and_same_category_duplicate_rejection(self) -> None:
        # 1. Fewer than 2 concrete steps -> blocked (HTTP 400)
        one_step_doc = SkillDocument(
            name="single-step-skill",
            description="Only one step in this skill.",
            category="ops/single",
            updated_at="2026-12-31T10:00:00Z",
            steps=[
                SkillStep(
                    tag="EXECUTE",
                    summary="Run echo ok",
                    sources=["vidOne00001@00:05"],
                    commands=["echo ok"],
                )
            ],
            extra_metadata={"visibility": "private"},
        )
        write_skill_folder(self.lib / "single-step-skill", one_step_doc)
        st_one, _, raw_one = self._req(
            "/api/skills/single-step-skill/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_one, 400)
        self.assertIn("at least 2", json.loads(raw_one.decode("utf-8"))["error"].lower())

        # 2. Invalid timestamp provenance -> blocked (HTTP 400)
        bad_ts_doc = SkillDocument(
            name="bad-ts-skill",
            description="Skill with broken timestamp provenance.",
            category="ops/bad-ts",
            updated_at="2026-12-31T10:00:00Z",
            steps=[
                SkillStep(
                    tag="EXECUTE",
                    summary="Step one valid",
                    sources=["vidOne00001@00:10"],
                    commands=["echo one"],
                ),
                SkillStep(
                    tag="EXECUTE",
                    summary="Step two invalid timestamp",
                    sources=["vidOne00001@99:99"],
                    commands=["echo two"],
                ),
            ],
            extra_metadata={"visibility": "private"},
        )
        write_skill_folder(self.lib / "bad-ts-skill", bad_ts_doc)
        st_ts, _, raw_ts = self._req(
            "/api/skills/bad-ts-skill/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_ts, 400)
        self.assertIn("timestamp provenance", json.loads(raw_ts.decode("utf-8"))["error"].lower())

        # 3. Same-category near-duplicate -> first publishes, near-duplicate blocked with merge prompt
        st_first, _, _ = self._req(
            "/api/skills/devops-git/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_first, 200)

        dup_doc = SkillDocument(
            name="devops-git-copy",
            description="Duplicate git skill in the exact same category.",
            category="devops/git",
            updated_at="2026-12-31T10:00:00Z",
            steps=[
                SkillStep(
                    tag="EXECUTE",
                    summary="Run python --version to verify Python runtime.",
                    sources=["vidDup00001@00:15"],
                    commands=["python --version"],
                ),
                SkillStep(
                    tag="DECIDE",
                    summary="Choose between rebase vs merge depending on repository history policy.",
                    sources=["vidDup00001@00:45"],
                ),
                SkillStep(
                    tag="HAND OFF",
                    summary="Obtain SSH deploy credentials from your administrator before pushing.",
                    sources=["vidDup00001@01:20"],
                ),
            ],
            extra_metadata={"visibility": "private"},
        )
        write_skill_folder(self.lib / "devops-git-copy", dup_doc)
        st_dup, _, raw_dup = self._req(
            "/api/skills/devops-git-copy/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_dup, 400)
        dup_body = json.loads(raw_dup.decode("utf-8"))
        self.assertEqual(dup_body["duplicate_of"], "devops-git")
        self.assertIn("merge", dup_body["error"].lower())

    def test_report_flag_endpoint_local_preview_and_validation(self) -> None:
        # Publish devops-git first
        st_pub, _, _ = self._req(
            "/api/skills/devops-git/visibility",
            method="PATCH",
            body=json.dumps({"visibility": "public"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_pub, 200)

        # Valid report -> 201 Created and persisted in local preview mode
        st_rep, _, raw_rep = self._req(
            "/api/skills/devops-git/report",
            method="POST",
            body=json.dumps(
                {"reason": "inaccurate", "details": "Step 2 needs extra context."}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_rep, 201)
        rep_body = json.loads(raw_rep.decode("utf-8"))
        self.assertEqual(rep_body["mode"], "local")
        self.assertEqual(rep_body["report"]["skill_id"], "devops-git")
        self.assertEqual(rep_body["report"]["reason"], "inaccurate")
        self.assertEqual(rep_body["report"]["status"], "open")

        # Verify report is listed via GET /api/skills/<id>/reports
        st_list, _, raw_list = self._req("/api/skills/devops-git/reports")
        self.assertEqual(st_list, 200)
        list_body = json.loads(raw_list.decode("utf-8"))
        self.assertEqual(list_body["total"], 1)
        self.assertEqual(list_body["reports"][0]["reason"], "inaccurate")

        # Invalid reason -> 400
        st_bad, _, _ = self._req(
            "/api/skills/devops-git/report",
            method="POST",
            body=json.dumps({"reason": "made-up-reason"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 400)

        # Nonexistent skill -> 404
        st_404, _, _ = self._req(
            "/api/skills/no-such-skill/report",
            method="POST",
            body=json.dumps({"reason": "other"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_404, 404)

    def test_cors_allows_byok_headers_on_options_and_normal_responses(self) -> None:
        required_headers = (
            "X-LLM-API-Key",
            "X-LLM-Provider",
            "X-LLM-Model",
            "X-LLM-Base-Url",
        )
        st_opt, hdr_opt, _ = self._req(
            "/api/ingest",
            method="OPTIONS",
            headers={"Origin": "https://skill-base.vercel.app"},
        )
        self.assertEqual(st_opt, 204)
        allow_opt = hdr_opt.get("Access-Control-Allow-Headers", "")
        for h in required_headers:
            self.assertIn(h, allow_opt)

        st_get, hdr_get, _ = self._req(
            "/api/skills",
            headers={"Origin": "https://skill-base.vercel.app"},
        )
        self.assertEqual(st_get, 200)
        allow_get = hdr_get.get("Access-Control-Allow-Headers", "")
        for h in required_headers:
            self.assertIn(h, allow_get)

    def test_byok_headers_per_request_isolation_security_and_response_metadata(self) -> None:
        # Web UI exposes BYOK settings modal, privacy note, and header wiring
        st_html, _, html_bytes = self._req("/")
        self.assertEqual(st_html, 200)
        html_text = html_bytes.decode("utf-8")
        self.assertIn("AI Extractor / BYOK Settings", html_text)
        self.assertIn("Local Mode (Free)", html_text)
        self.assertIn("Gemini (Free Tier", html_text)
        self.assertIn("Custom OpenAI-Compatible", html_text)
        self.assertIn("localStorage", html_text)

        st_js, _, js_bytes = self._req("/static/app.js")
        self.assertEqual(st_js, 200)
        js_text = js_bytes.decode("utf-8")
        self.assertIn("X-LLM-API-Key", js_text)
        self.assertIn("X-LLM-Provider", js_text)
        self.assertIn("X-LLM-Model", js_text)
        self.assertIn("X-LLM-Base-Url", js_text)

        byok_secret = "AIzaSy-BYOK-SUPER-SECRET-TOKEN-12345"
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"SKILL_BASE_LLM_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"}
        }

        class _FakeResp:
            def __init__(self, data: dict) -> None:
                self._raw = json.dumps(data).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

        captured_req: dict[str, object] = {}
        real_urlopen = urllib.request.urlopen

        def _fake_urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.startswith(self.base_url):
                return real_urlopen(req, timeout=timeout)
            captured_req["url"] = url
            captured_req["headers"] = {k.lower(): v for k, v in req.header_items()}
            return _FakeResp(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            [
                                                {
                                                    "tag": "EXECUTE",
                                                    "summary": "Verify Python runtime via BYOK Gemini",
                                                    "timestamp_sec": 10,
                                                    "commands": ["python --version"],
                                                }
                                            ]
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                }
            )

        with mock.patch.dict(os.environ, clean_env, clear=True):
            env_before = dict(os.environ)

            # 1. Request WITH BYOK Gemini headers (and mocked extracted keyframes)
            from skill_base.models import Keyframe

            def _fake_extract_keyframes(video_path, output_dir, **kwargs):
                out = Path(output_dir)
                out.mkdir(parents=True, exist_ok=True)
                kf1 = out / "scene_001.jpg"
                kf2 = out / "scene_002.jpg"
                kf1.write_bytes(b"\xff\xd8\xff\xe0KF1")
                kf2.write_bytes(b"\xff\xd8\xff\xe0KF2")
                return [
                    Keyframe(timestamp_sec=5.0, path=str(kf1), frame_index=1, note="scene-change"),
                    Keyframe(timestamp_sec=10.0, path=str(kf2), frame_index=2, note="scene-change"),
                ], []

            ctype, payload = _encode_multipart(
                fields={
                    "category": "ops/byok-gemini",
                    "title": "BYOK Gemini Demo",
                },
                files={
                    "video_file": (
                        "demo.mp4",
                        b"FAKE_MP4_BYTES",
                        "video/mp4",
                    ),
                    "transcript_file": (
                        "notes.txt",
                        b"[00:10] Run `python --version` to verify.\n",
                        "text/plain",
                    ),
                },
            )
            with (
                mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen),
                mock.patch("skill_base.ingestion.extract_keyframes", side_effect=_fake_extract_keyframes),
            ):
                st, _, raw = self._req(
                    "/api/ingest",
                    method="POST",
                    body=payload,
                    headers={
                        "Content-Type": ctype,
                        "X-LLM-API-Key": byok_secret,
                        "X-LLM-Provider": "gemini",
                        "X-LLM-Model": "gemini-2.0-flash",
                    },
                )

            self.assertEqual(st, 200)
            resp_text = raw.decode("utf-8")
            self.assertNotIn(byok_secret, resp_text)
            body = json.loads(resp_text)
            self.assertEqual(body["extractor_used"], "llm:gemini")
            self.assertEqual(body["keyframes_attached"], 2)
            self.assertEqual(captured_req["headers"]["x-goog-api-key"], byok_secret)

            # Verify os.environ was NEVER mutated
            self.assertEqual(dict(os.environ), env_before)

            # Verify API key was NEVER written anywhere on disk in the library
            for fpath in self.lib.rglob("*"):
                if fpath.is_file():
                    content = fpath.read_bytes()
                    self.assertNotIn(byok_secret.encode("utf-8"), content)

            # 2. Next request WITHOUT BYOK headers falls back to local mode (no bleed-over!)
            ctype2, payload2 = _encode_multipart(
                fields={
                    "category": "ops/no-key-local",
                    "title": "Local Mode Demo",
                },
                files={
                    "transcript_file": (
                        "local.txt",
                        b"[00:05] Run `echo local-only` to check.\n",
                        "text/plain",
                    )
                },
            )
            st2, _, raw2 = self._req(
                "/api/ingest",
                method="POST",
                body=payload2,
                headers={"Content-Type": ctype2},
            )
            self.assertEqual(st2, 200)
            body2 = json.loads(raw2.decode("utf-8"))
            self.assertEqual(body2["extractor_used"], "local")
            self.assertEqual(body2["keyframes_attached"], 0)

            # 3. BYOK request where upstream LLM fails -> falls back to local, never leaks secret
            def _failing_urlopen(req, timeout=None):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if url.startswith(self.base_url):
                    return real_urlopen(req, timeout=timeout)
                raise RuntimeError(f"auth error for {byok_secret}")

            ctype3, payload3 = _encode_multipart(
                fields={
                    "category": "ops/byok-fallback",
                    "title": "BYOK Fallback Demo",
                },
                files={
                    "transcript_file": (
                        "fb.txt",
                        b"[00:07] Run `echo fallback-ok` to check.\n",
                        "text/plain",
                    )
                },
            )
            with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
                st3, _, raw3 = self._req(
                    "/api/ingest",
                    method="POST",
                    body=payload3,
                    headers={
                        "Content-Type": ctype3,
                        "X-LLM-API-Key": byok_secret,
                        "X-LLM-Provider": "openai",
                        "X-LLM-Base-Url": "https://custom.example.com/v1",
                    },
                )
            self.assertEqual(st3, 200)
            raw3_text = raw3.decode("utf-8")
            self.assertNotIn(byok_secret, raw3_text)
            body3 = json.loads(raw3_text)
            self.assertEqual(body3["extractor_used"], "local")
            self.assertEqual(body3["keyframes_attached"], 0)
            self.assertEqual(dict(os.environ), env_before)


if __name__ == "__main__":
    unittest.main()
