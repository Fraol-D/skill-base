"""Tests for One-Command GitHub Packaging Fallback (CLI & API)."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from skill_base.cli import main as cli_main
from skill_base.library import ingest_into_library


SAMPLE_TRANSCRIPT = """\
[00:10] Run `python --version` to verify Python runtime.
[00:30] Choose between rebase vs merge depending on team workflow.
[00:55] Obtain deploy token from team admin before tagging a release.
"""


class TestGitHubPackager(unittest.TestCase):
    def _seed_skill(self, tmp: Path) -> Path:
        lib = tmp / "skills"
        tr = tmp / "git_basics.txt"
        tr.write_text(SAMPLE_TRANSCRIPT, encoding="utf-8")
        ingest_into_library(
            "https://www.youtube.com/watch?v=hwP7WQkmECE",
            "devops/git",
            lib,
            transcript_file=tr,
            title="Git Essentials",
            published_at="2026-02-01",
            verify=True,
            yt_dlp_bin="",
            ffmpeg_bin="",
        )
        return lib

    def test_cli_package_directory_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib = self._seed_skill(tdir)
            out_dir = tdir / "dist-git-skill"

            rc = cli_main(
                [
                    "package",
                    "devops/git",
                    "--out",
                    str(out_dir),
                    "--library",
                    str(lib),
                ]
            )
            self.assertEqual(rc, 0)

            self.assertTrue((out_dir / "SKILL.md").is_file())
            self.assertTrue((out_dir / "README.md").is_file())
            self.assertTrue((out_dir / ".gitignore").is_file())
            self.assertTrue((out_dir / "LICENSE").is_file())
            self.assertTrue((out_dir / "skill-package.json").is_file())
            self.assertTrue((out_dir / "references" / "commands.md").is_file())
            self.assertTrue((out_dir / "references" / "transcript-notes.md").is_file())

            license_text = (out_dir / "LICENSE").read_text(encoding="utf-8")
            self.assertIn("MIT License", license_text)

            readme_text = (out_dir / "README.md").read_text(encoding="utf-8")
            self.assertIn("devops-git", readme_text)
            self.assertIn("Claude Code", readme_text)

            pkg_meta = json.loads((out_dir / "skill-package.json").read_text(encoding="utf-8"))
            self.assertEqual(pkg_meta["name"], "devops-git")
            self.assertEqual(pkg_meta["category"], "devops/git")
            self.assertEqual(pkg_meta["license"], "MIT")
            self.assertEqual(pkg_meta["visibility"], "private")
            self.assertGreaterEqual(pkg_meta["step_count"], 3)
            self.assertEqual(pkg_meta["verification_counts"]["verified"], 1)
            self.assertIn("references/commands.md", pkg_meta["references"])

    def test_cli_package_zip_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib = self._seed_skill(tdir)
            out_zip = tdir / "devops-git-github.zip"

            rc = cli_main(
                [
                    "package",
                    "devops-git",
                    "--out",
                    str(out_zip),
                    "--library",
                    str(lib),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_zip.is_file())

            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
                for required in (
                    "SKILL.md",
                    "README.md",
                    ".gitignore",
                    "LICENSE",
                    "skill-package.json",
                    "references/commands.md",
                ):
                    self.assertIn(required, names)

                meta = json.loads(zf.read("skill-package.json").decode("utf-8"))
                self.assertEqual(meta["name"], "devops-git")
                self.assertEqual(meta["category"], "devops/git")

    def test_cli_package_missing_skill_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib = tdir / "empty_skills"
            lib.mkdir()
            rc = cli_main(
                [
                    "package",
                    "nonexistent/skill",
                    "--out",
                    str(tdir / "out.zip"),
                    "--library",
                    str(lib),
                ]
            )
            self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
