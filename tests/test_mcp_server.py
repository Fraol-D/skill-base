"""Tests for the Lightweight Stdio MCP Server (`python -m skill_base mcp`)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skill_base.library import ingest_into_library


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
            ["list_skills", "search_skills", "get_skill", "get_skill_reference"],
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


if __name__ == "__main__":
    unittest.main()
