"""Phase 2 tests: Canonical SKILL.md generation, YAML frontmatter, step tags, provenance, references, extractors."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skill_base.cli import main as cli_main
from skill_base.extractor import LLMExtractor, LocalStructuredExtractor, get_extractor
from skill_base.ingestion import ingest_video
from skill_base.skill_io import build_skill_document, parse_skill_markdown, write_skill_folder
from skill_base.utils import parse_yaml_frontmatter


SAMPLE_TRANSCRIPT = """\
[00:00] Hey everyone welcome back to the channel!
[00:12] First, run `python --version` to verify Python is installed.
[00:35] Choose between python:3.13-slim vs alpine depending on native C extensions.
[01:05] Obtain container registry credentials from your team administrator before pushing.
[01:25] Run mkdir -p workspace_demo to create a working directory.
"""


class TestSkillGeneration(unittest.TestCase):
    def test_canonical_skill_folder_and_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr_file = tdir / "docker_intro.txt"
            tr_file.write_text(SAMPLE_TRANSCRIPT, encoding="utf-8")

            ingested = ingest_video(
                "https://www.youtube.com/watch?v=vidAlpha001",
                transcript_file=tr_file,
                title="Docker Setup Basics",
                published_at="2026-01-20",
                yt_dlp_bin="",
                ffmpeg_bin="",
            )

            extractor = LocalStructuredExtractor()
            steps = extractor.extract(ingested, "backend/docker")
            self.assertEqual(len(steps), 4)
            self.assertEqual([s.tag for s in steps], ["EXECUTE", "DECIDE", "HAND OFF", "EXECUTE"])
            self.assertEqual(steps[0].commands, ["python --version"])
            self.assertEqual(steps[0].sources, ["vidAlpha001@00:12"])
            self.assertEqual(steps[1].sources, ["vidAlpha001@00:35"])
            self.assertEqual(steps[2].sources, ["vidAlpha001@01:05"])
            self.assertEqual(steps[3].sources, ["vidAlpha001@01:25"])
            self.assertTrue(all(s.status == "unverified" for s in steps))

            doc = build_skill_document(ingested, "backend/docker", steps)
            skill_dir = tdir / "skills" / "backend-docker"
            skill_md_path = write_skill_folder(skill_dir, doc, ingested=ingested)

            # Folder layout
            self.assertTrue(skill_md_path.exists())
            self.assertTrue((skill_dir / "references" / "commands.md").exists())
            self.assertTrue((skill_dir / "references" / "keyframes.md").exists())
            self.assertTrue((skill_dir / "references" / "transcript-notes.md").exists())

            raw = skill_md_path.read_text(encoding="utf-8")

            # Valid YAML frontmatter
            fm_match = re.match(r"^---\n(.*?)\n---\n", raw, flags=re.DOTALL)
            self.assertIsNotNone(fm_match)
            fm = parse_yaml_frontmatter(fm_match.group(1))
            self.assertEqual(fm["name"], "backend-docker")
            self.assertIn("backend/docker", fm["description"])
            self.assertEqual(fm["metadata"]["category"], "backend/docker")
            self.assertEqual(len(fm["metadata"]["sources"]), 1)
            self.assertEqual(fm["metadata"]["sources"][0]["video_id"], "vidAlpha001")
            self.assertEqual(fm["metadata"]["sources"][0]["title"], "Docker Setup Basics")
            self.assertEqual(fm["metadata"]["sources"][0]["published_at"], "2026-01-20")
            self.assertTrue(fm["metadata"]["updated_at"].endswith("Z"))

            # Round-trip parse via parse_skill_markdown
            parsed = parse_skill_markdown(raw)
            self.assertEqual(parsed.name, "backend-docker")
            self.assertEqual(parsed.category, "backend/docker")
            self.assertEqual(len(parsed.steps), 4)
            self.assertEqual(parsed.steps[0].tag, "EXECUTE")
            self.assertEqual(parsed.steps[0].commands, ["python --version"])
            self.assertEqual(parsed.steps[0].sources, ["vidAlpha001@00:12"])
            self.assertEqual(parsed.steps[1].tag, "DECIDE")
            self.assertEqual(parsed.steps[2].tag, "HAND OFF")

            # References contain deeper details so SKILL.md stays compact
            tr_notes = (skill_dir / "references" / "transcript-notes.md").read_text(encoding="utf-8")
            self.assertIn("vidAlpha001@00:12", tr_notes)
            cmds_ref = (skill_dir / "references" / "commands.md").read_text(encoding="utf-8")
            self.assertIn("python --version", cmds_ref)

    def test_extractor_factory_and_llm_fallback(self) -> None:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"SKILL_BASE_LLM_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"}
        }
        with mock.patch.dict(os.environ, clean_env, clear=True):
            ext = get_extractor()
            self.assertIsInstance(ext, LocalStructuredExtractor)

        with mock.patch.dict(os.environ, {**clean_env, "OPENAI_API_KEY": "test-key"}, clear=True):
            ext_llm = get_extractor()
            self.assertIsInstance(ext_llm, LLMExtractor)

            # Verify LLMExtractor parses valid JSON response and falls back on error
            with tempfile.TemporaryDirectory() as tmp:
                tr = Path(tmp) / "t.txt"
                tr.write_text("[00:10] Run echo ok\n", encoding="utf-8")
                ing = ingest_video("local-1", transcript_file=tr, title="Test", published_at="2026-01-01")

                mock_resp = json.dumps(
                    [
                        {
                            "tag": "EXECUTE",
                            "summary": "Print ok",
                            "timestamp_sec": 10,
                            "commands": ["echo ok"],
                        }
                    ]
                )
                with mock.patch.object(LLMExtractor, "_call_llm", return_value=mock_resp):
                    steps = ext_llm.extract(ing, "ops/test")
                    self.assertEqual(len(steps), 1)
                    self.assertEqual(steps[0].tag, "EXECUTE")
                    self.assertEqual(steps[0].sources, ["local-1@00:10"])

                with mock.patch.object(LLMExtractor, "_call_llm", side_effect=OSError("no net")):
                    steps_fb = ext_llm.extract(ing, "ops/test")
                    self.assertEqual(len(steps_fb), 1)
                    self.assertTrue(any("fell back" in w.lower() for w in ing.warnings))

    def test_cli_ingest_and_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr = tdir / "t.txt"
            tr.write_text(SAMPLE_TRANSCRIPT, encoding="utf-8")
            lib = tdir / "skills"
            rc = cli_main(
                [
                    "ingest",
                    "local-docker-1",
                    "--category",
                    "backend/docker",
                    "--library",
                    str(lib),
                    "--transcript-file",
                    str(tr),
                    "--title",
                    "Docker Basics",
                    "--date",
                    "2026-01-20",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((lib / "backend-docker" / "SKILL.md").exists())
            self.assertEqual(cli_main(["list", "--library", str(lib)]), 0)


if __name__ == "__main__":
    unittest.main()
