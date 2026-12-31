"""Phase 4 E2E tests: Canonical skill merging across multiple videos in the same category."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.test_ingestion import _make_synthetic_video
from skill_base.cli import main as cli_main
from skill_base.skill_io import parse_skill_markdown


VIDEO_1_TRANSCRIPT = """\
[00:15] Run `python --version` to verify Python runtime.
[00:45] Choose between python:3.13-slim vs alpine depending on native C build extensions.
[01:15] Run `mkdir app_workspace` to initialize a workspace folder.
[01:40] Obtain registry credentials from your team administrator before pushing.
"""

VIDEO_2_TRANSCRIPT = """\
[00:12] First, run `python --version` to check your Python installation.
[00:42] Run `mkdir app_workspace` to create the workspace directory.
[01:05] Run `echo build-ready` to confirm shell output works.
[01:30] Decide whether to enable multi-stage builds to shrink final image size.
"""


class TestCanonicalSkillMergingE2E(unittest.TestCase):
    def test_merge_two_videos_same_category_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib = tdir / "skills"

            tr1 = tdir / "vid1.txt"
            tr1.write_text(VIDEO_1_TRANSCRIPT, encoding="utf-8")
            tr2 = tdir / "vid2.txt"
            tr2.write_text(VIDEO_2_TRANSCRIPT, encoding="utf-8")

            # Optional synthetic videos when ffmpeg is available
            vid1_mp4 = tdir / "vid1.mp4"
            vid2_mp4 = tdir / "vid2.mp4"
            has_ffmpeg = bool(shutil.which("ffmpeg"))
            if has_ffmpeg:
                self.assertTrue(_make_synthetic_video(vid1_mp4))
                self.assertTrue(_make_synthetic_video(vid2_mp4))

            # Ingest Video 1
            args1 = [
                "ingest",
                "https://www.youtube.com/watch?v=vidOne00001",
                "--category",
                "backend/docker",
                "--library",
                str(lib),
                "--transcript-file",
                str(tr1),
                "--title",
                "Docker Fundamentals Part 1",
                "--date",
                "2026-01-10",
                "--verify",
            ]
            if has_ffmpeg:
                args1.extend(["--local-video", str(vid1_mp4)])
            self.assertEqual(cli_main(args1), 0)

            # Ingest Video 2 into the SAME canonical category
            args2 = [
                "ingest",
                "https://www.youtube.com/watch?v=vidTwo00002",
                "--category",
                "backend/docker",
                "--library",
                str(lib),
                "--transcript-file",
                str(tr2),
                "--title",
                "Docker Production Tips Part 2",
                "--date",
                "2026-02-15",
                "--verify",
            ]
            if has_ffmpeg:
                args2.extend(["--local-video", str(vid2_mp4)])
            self.assertEqual(cli_main(args2), 0)

            # 1. Exactly ONE canonical skill folder and ONE SKILL.md (no duplicate per video)
            skill_files = list(lib.glob("*/SKILL.md"))
            self.assertEqual(len(skill_files), 1)
            skill_dir = lib / "backend-docker"
            skill_md = skill_dir / "SKILL.md"
            self.assertEqual(skill_files[0], skill_md)

            raw_md = skill_md.read_text(encoding="utf-8")
            doc = parse_skill_markdown(raw_md)

            # 2. Both videos present in metadata.sources and updated_at is populated
            self.assertEqual(doc.name, "backend-docker")
            self.assertEqual(doc.category, "backend/docker")
            source_ids = [s["video_id"] for s in doc.sources]
            self.assertEqual(source_ids, ["vidOne00001", "vidTwo00002"])
            self.assertTrue(doc.updated_at.endswith("Z"))

            # 3. Overlapping steps deduplicated while preserving BOTH timestamps
            # Video 1 had 4 steps, Video 2 had 4 steps with 2 overlapping -> expect 6 canonical steps
            self.assertEqual(len(doc.steps), 6)

            py_step = next(s for s in doc.steps if s.commands == ["python --version"])
            self.assertEqual(py_step.sources, ["vidOne00001@00:15", "vidTwo00002@00:12"])
            self.assertEqual(py_step.status, "verified")
            self.assertIn("[source: vidOne00001@00:15, vidTwo00002@00:12]", raw_md)

            mkdir_step = next(s for s in doc.steps if s.commands == ["mkdir app_workspace"])
            self.assertEqual(mkdir_step.sources, ["vidOne00001@01:15", "vidTwo00002@00:42"])
            self.assertEqual(mkdir_step.status, "verified")

            # New unique steps from Video 2 appended with vidTwo provenance
            echo_step = next(s for s in doc.steps if s.commands == ["echo build-ready"])
            self.assertEqual(echo_step.sources, ["vidTwo00002@01:05"])
            self.assertEqual(echo_step.status, "verified")

            # HAND OFF and DECIDE remain unverified
            non_exec = [s for s in doc.steps if s.tag in ("HAND OFF", "DECIDE")]
            self.assertEqual(len(non_exec), 3)
            self.assertTrue(all(s.status == "unverified" for s in non_exec))

            # 4. Topic references/ updated with BOTH videos
            cmds_ref = (skill_dir / "references" / "commands.md").read_text(encoding="utf-8")
            self.assertIn("vidOne00001@00:15, vidTwo00002@00:12", cmds_ref)
            self.assertIn("echo build-ready", cmds_ref)

            tr_ref = (skill_dir / "references" / "transcript-notes.md").read_text(encoding="utf-8")
            self.assertIn("vidOne00001", tr_ref)
            self.assertIn("vidTwo00002", tr_ref)

            kf_ref = (skill_dir / "references" / "keyframes.md").read_text(encoding="utf-8")
            self.assertIn("vidOne00001", kf_ref)
            self.assertIn("vidTwo00002", kf_ref)
            if has_ffmpeg:
                self.assertTrue(any((skill_dir / "references" / "keyframes" / "vidOne00001").glob("*.jpg")))
                self.assertTrue(any((skill_dir / "references" / "keyframes" / "vidTwo00002").glob("*.jpg")))

    def test_reingest_same_video_is_idempotent_and_separate_categories_stay_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lib = tdir / "skills"
            tr = tdir / "t.txt"
            tr.write_text("[00:10] Run `echo hello`\n", encoding="utf-8")

            # Ingest twice with the same video_id & category
            for _ in range(2):
                self.assertEqual(
                    cli_main(
                        [
                            "ingest",
                            "same-vid-1",
                            "--category",
                            "devops/shell",
                            "--library",
                            str(lib),
                            "--transcript-file",
                            str(tr),
                            "--title",
                            "Shell Basics",
                            "--date",
                            "2026-01-01",
                        ]
                    ),
                    0,
                )

            doc = parse_skill_markdown((lib / "devops-shell" / "SKILL.md").read_text(encoding="utf-8"))
            self.assertEqual(len(doc.sources), 1)
            self.assertEqual(len(doc.steps), 1)
            self.assertEqual(doc.steps[0].sources, ["same-vid-1@00:10"])

            # Ingest into a different category -> creates a second canonical folder
            self.assertEqual(
                cli_main(
                    [
                        "ingest",
                        "other-vid-2",
                        "--category",
                        "frontend/react",
                        "--library",
                        str(lib),
                        "--transcript-file",
                        str(tr),
                        "--title",
                        "React Intro",
                        "--date",
                        "2026-01-02",
                    ]
                ),
                0,
            )
            self.assertEqual(len(list(lib.glob("*/SKILL.md"))), 2)


if __name__ == "__main__":
    unittest.main()
