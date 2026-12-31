"""Tests for the Lightweight Stdio MCP Server (`python -m skill_base mcp`)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skill_base.library import ingest_into_library
from skill_base.mcp_server import MCPServer
from skill_base.models import Keyframe


GIT_TRANSCRIPT = """\
[00:10] Run `python --version` to verify local toolchain.
[00:35] Choose between git rebase vs git merge for feature branches.
"""

DOCKER_TRANSCRIPT = """\
[00:05] Run `echo container-check` to test command execution.
[00:40] Obtain Docker Hub credentials from your team lead before publishing.
"""


class TestMCPServerStdio(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tdir = Path(self._tmp.name)
        self.lib = self.tdir / "skills"

        tr_git = self.tdir / "git.txt"
        tr_git.write_text(GIT_TRANSCRIPT, encoding="utf-8")
        ingest_into_library(
            "https://www.youtube.com/watch?v=hwP7WQkmECE",
            "devops/git",
            self.lib,
            transcript_file=tr_git,
            title="Git Essentials",
            published_at="2026-01-10",
            verify=True,
            yt_dlp_bin="",
            ffmpeg_bin="",
        )

        tr_doc = self.tdir / "docker.txt"
        tr_doc.write_text(DOCKER_TRANSCRIPT, encoding="utf-8")
        ingest_into_library(
            "local-docker-1",
            "backend/docker",
            self.lib,
            transcript_file=tr_doc,
            title="Docker Basics",
            published_at="2026-01-12",
            verify=True,
        )

        # Create a secret file outside references/ to prove traversal cannot read it
        (self.tdir / "secret.txt").write_text("TOP_SECRET_DO_NOT_LEAK", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_mcp_session(self, messages: list[dict | str]) -> list[dict]:
        proc = subprocess.Popen(
            [sys.executable, "-m", "skill_base", "mcp", "--library", str(self.lib)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        lines = [
            (m if isinstance(m, str) else json.dumps(m)) + "\n"
            for m in messages
        ]
        stdout_bytes, stderr_bytes = proc.communicate("".join(lines).encode("utf-8"), timeout=20)
        self.assertEqual(proc.returncode, 0, f"MCP server exited non-zero: {stderr_bytes.decode()}")
        decoded_lines = [
            ln.strip()
            for ln in stdout_bytes.decode("utf-8").splitlines()
            if ln.strip()
        ]
        return [json.loads(ln) for ln in decoded_lines]

    def test_mcp_full_stdio_lifecycle_and_all_tools(self) -> None:
        responses = self._run_mcp_session(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "pytest"}},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "list_skills", "arguments": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "list_skills", "arguments": {"category": "devops"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "search_skills", "arguments": {"query": "rebase"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "get_skill", "arguments": {"category": "devops/git"}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "get_skill_reference",
                        "arguments": {"skill_id": "devops-git", "filename": "commands.md"},
                    },
                },
            ]
        )

        # notifications/initialized produces NO response, so 8 requests -> 8 responses
        self.assertEqual(len(responses), 8)
        by_id = {r["id"]: r for r in responses}

        # 1. initialize
        init_res = by_id[1]["result"]
        self.assertEqual(init_res["protocolVersion"], "2024-11-05")
        self.assertIn("tools", init_res["capabilities"])
        self.assertEqual(init_res["serverInfo"]["name"], "skill-base")

        # 2. ping
        self.assertEqual(by_id[2]["result"], {})

        # 3. tools/list
        tool_names = [t["name"] for t in by_id[3]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "list_skills",
                "search_skills",
                "get_skill",
                "get_skill_reference",
                "extract_video_bundle",
                "save_canonical_skill",
            ],
        )

        # 4. list_skills (all)
        list_all = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertFalse(by_id[4]["result"]["isError"])
        self.assertEqual(list_all["count"], 2)

        # 5. list_skills (filtered by category prefix)
        list_devops = json.loads(by_id[5]["result"]["content"][0]["text"])
        self.assertEqual(list_devops["count"], 1)
        self.assertEqual(list_devops["skills"][0]["slug"], "devops-git")

        # 6. search_skills
        search_res = json.loads(by_id[6]["result"]["content"][0]["text"])
        self.assertEqual(search_res["count"], 1)
        self.assertEqual(search_res["skills"][0]["slug"], "devops-git")

        # 7. get_skill (by category)
        skill_res = json.loads(by_id[7]["result"]["content"][0]["text"])
        self.assertEqual(skill_res["skill_id"], "devops-git")
        self.assertEqual(skill_res["category"], "devops/git")
        self.assertIn("name: devops-git", skill_res["skill_markdown"])
        self.assertIn("commands.md", skill_res["references"])
        self.assertEqual(skill_res["metadata"]["category"], "devops/git")

        # 8. get_skill_reference (valid file)
        ref_res = json.loads(by_id[8]["result"]["content"][0]["text"])
        self.assertFalse(by_id[8]["result"]["isError"])
        self.assertEqual(ref_res["filename"], "commands.md")
        self.assertIn("python --version", ref_res["content"])

    def test_mcp_path_traversal_and_error_handling(self) -> None:
        traversal_attempts = [
            "../SKILL.md",
            "../../secret.txt",
            "../../../secret.txt",
            "/etc/passwd",
            r"C:\Windows\win.ini",
            "sub/../../SKILL.md",
        ]
        reqs: list[dict | str] = ["{not valid json"]
        for idx, bad_name in enumerate(traversal_attempts, start=10):
            reqs.append(
                {
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {
                        "name": "get_skill_reference",
                        "arguments": {"skill_id": "devops-git", "filename": bad_name},
                    },
                }
            )
        reqs.append({"jsonrpc": "2.0", "id": 99, "method": "unknown/method"})
        reqs.append(
            {
                "jsonrpc": "2.0",
                "id": 100,
                "method": "tools/call",
                "params": {"name": "search_skills", "arguments": {}},
            }
        )

        responses = self._run_mcp_session(reqs)

        # Parse error (-32700)
        parse_err = responses[0]
        self.assertEqual(parse_err["error"]["code"], -32700)

        by_id = {r["id"]: r for r in responses if r.get("id") is not None}

        # Every path traversal attempt MUST fail with isError=True and never leak secret content
        for idx in range(10, 10 + len(traversal_attempts)):
            res = by_id[idx]["result"]
            self.assertTrue(res["isError"], f"Traversal attempt id={idx} was not rejected!")
            text = res["content"][0]["text"]
            self.assertNotIn("TOP_SECRET_DO_NOT_LEAK", text)
            self.assertNotIn("name: devops-git", text)

        # Unknown method -> -32601
        self.assertEqual(by_id[99]["error"]["code"], -32601)

        # Missing required query param -> -32602
        self.assertEqual(by_id[100]["error"]["code"], -32602)

    def test_extract_video_bundle_and_keyframe_sampling_and_temp_cleanup(self) -> None:
        tr_file = self.tdir / "story_walkthrough.txt"
        tr_file.write_text(
            "[00:05] First I opened the terminal.\n"
            "[00:18] Then I ran `python --version` to verify the runtime.\n"
            "[00:42] Choose between venv vs uv depending on team tooling.\n",
            encoding="utf-8",
        )
        # Create a fake local video file so extract_keyframes is invoked
        fake_video = self.tdir / "demo_story.mp4"
        fake_video.write_bytes(b"FAKE_MP4_DATA")

        def _fake_extract_keyframes(video_path, output_dir, **kwargs):
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            frames: list[Keyframe] = []
            for idx in range(16):
                fp = out / f"scene_{idx:03d}.jpg"
                fp.write_bytes(f"JPEG_{idx:03d}".encode("ascii"))
                frames.append(
                    Keyframe(
                        timestamp_sec=float(idx * 4),
                        path=str(fp),
                        frame_index=idx + 1,
                        note="scene-change",
                    )
                )
            return frames, []

        server = MCPServer(library_dir=self.lib)
        with mock.patch("skill_base.ingestion.extract_keyframes", side_effect=_fake_extract_keyframes):
            resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 201,
                    "method": "tools/call",
                    "params": {
                        "name": "extract_video_bundle",
                        "arguments": {
                            "source": str(fake_video),
                            "transcript_file": str(tr_file),
                            "max_keyframes": 5,
                            "keep_video": False,
                        },
                    },
                }
            )

        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        bundle = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(bundle["metadata"]["source"], str(fake_video))
        self.assertEqual(len(bundle["transcript"]), 3)
        self.assertEqual(bundle["transcript"][1]["timestamp"], "00:18")
        self.assertEqual(len(bundle["keyframes"]), 5)
        for kf in bundle["keyframes"]:
            self.assertTrue(Path(kf["path"]).is_file())
        self.assertIn("save_canonical_skill", bundle["authoring_instructions"])
        self.assertIn("[EXECUTE]", bundle["authoring_instructions"])
        # User-supplied local video is never deleted
        self.assertTrue(fake_video.is_file())

        # Also verify downloaded YouTube temp video IS cleaned up when keep_video=False
        downloaded_paths: list[Path] = []

        def _fake_download_youtube(video_id, output_dir, **kwargs):
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            vid_file = out / f"{video_id}.mp4"
            vid_file.write_bytes(b"TEMP_YT_VIDEO")
            downloaded_paths.append(vid_file)
            return vid_file, []

        with (
            mock.patch("skill_base.ingestion.resolve_yt_dlp_command", return_value=["yt-dlp"]),
            mock.patch("skill_base.ingestion.fetch_youtube_metadata_and_captions", return_value=({"title": "YT Story"}, [], [])),
            mock.patch("skill_base.ingestion.download_youtube_video", side_effect=_fake_download_youtube),
            mock.patch("skill_base.ingestion.extract_keyframes", side_effect=_fake_extract_keyframes),
        ):
            yt_resp = server.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 202,
                    "method": "tools/call",
                    "params": {
                        "name": "extract_video_bundle",
                        "arguments": {
                            "source": "https://www.youtube.com/watch?v=hwP7WQkmECE",
                            "transcript_file": str(tr_file),
                            "keep_video": False,
                        },
                    },
                }
            )
        assert yt_resp is not None
        self.assertFalse(yt_resp["result"]["isError"])
        yt_bundle = json.loads(yt_resp["result"]["content"][0]["text"])
        self.assertTrue(yt_bundle["temp_video_deleted"])
        self.assertIsNone(yt_bundle["kept_video_path"])
        self.assertEqual(len(yt_bundle["keyframes"]), 12)  # capped to default 12
        self.assertEqual(len(downloaded_paths), 1)
        self.assertFalse(downloaded_paths[0].exists())

    def test_save_canonical_skill_and_strict_path_traversal_rejection(self) -> None:
        kf_img = self.tdir / "screen_01.jpg"
        kf_img.write_bytes(b"\xff\xd8\xff\xe0VALID_JPG")

        sample_md = """\
---
name: backend-python
description: "Use when setting up Python environments."
metadata:
  category: backend/python
  updated_at: "2026-12-31T12:00:00Z"
  visibility: private
---

# backend-python

Canonical skill authored directly by the agent.

## Steps

1. [EXECUTE] [status: unverified] [source: vidPy000001@00:10] Verify Python version
   ```sh
   python --version
   ```
2. [DECIDE] [status: unverified] [source: vidPy000001@00:40] Choose between venv and uv depending on project size
"""

        responses = self._run_mcp_session(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 301,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "backend/python",
                            "title": "Python Setup Guide",
                            "markdown": sample_md,
                            "source": "https://www.youtube.com/watch?v=vidPy000001",
                            "verified": True,
                            "keyframe_paths": [str(kf_img)],
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 302,
                    "method": "tools/call",
                    "params": {
                        "name": "get_skill",
                        "arguments": {"slug": "backend-python"},
                    },
                },
                # Path traversal attempts via slug, category, and keyframe_paths
                {
                    "jsonrpc": "2.0",
                    "id": 303,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "devops/evil",
                            "slug": "../escaped-skill",
                            "markdown": sample_md,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 304,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "../../outside",
                            "markdown": sample_md,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 305,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "/etc/passwd",
                            "markdown": sample_md,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 306,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "devops/ok",
                            "slug": r"C:\Windows\evil",
                            "markdown": sample_md,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 307,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "devops/ok",
                            "markdown": sample_md,
                            "keyframe_paths": [str(self.tdir / "secret.txt")],
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 308,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canonical_skill",
                        "arguments": {
                            "category": "devops/ok",
                            "markdown": sample_md,
                            "keyframe_paths": ["../../secret.jpg"],
                        },
                    },
                },
            ]
        )

        by_id = {r["id"]: r for r in responses}

        # Valid save succeeded, ran verification, and copied keyframe
        save_res = by_id[301]["result"]
        self.assertFalse(save_res["isError"])
        saved = json.loads(save_res["content"][0]["text"])
        self.assertEqual(saved["slug"], "backend-python")
        self.assertEqual(saved["category"], "backend/python")
        self.assertTrue(saved["verified"])
        self.assertEqual(saved["verification"]["verified_count"], 1)
        self.assertEqual(len(saved["copied_keyframes"]), 1)
        self.assertTrue((self.lib / "backend-python" / "SKILL.md").is_file())

        # Subsequent get_skill returns the newly saved canonical skill
        get_res = json.loads(by_id[302]["result"]["content"][0]["text"])
        self.assertEqual(get_res["slug"], "backend-python")
        self.assertEqual(get_res["verification_counts"]["verified"], 1)

        # All traversal & invalid keyframe attempts MUST be rejected with isError=True
        for bad_id in (303, 304, 305, 306, 307, 308):
            res = by_id[bad_id]["result"]
            self.assertTrue(res["isError"], f"Traversal/bad request id={bad_id} was not rejected!")

        # Nothing written outside library root
        self.assertFalse((self.tdir / "escaped-skill").exists())
        self.assertFalse((self.lib / "devops-ok").exists())


if __name__ == "__main__":
    unittest.main()
