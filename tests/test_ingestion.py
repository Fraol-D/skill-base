"""Phase 1 tests: Video ingestion, transcript parsing, ffmpeg keyframe extraction, and graceful fallbacks."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from v2s.cli import main as cli_main
from v2s.ingestion import (
    extract_keyframes,
    extract_video_id,
    ingest_video,
    parse_transcript_file,
)
from v2s.utils import format_timestamp, parse_timestamp


def _make_synthetic_video(path: Path) -> bool:
    """Create a tiny 3-second MP4 with abrupt color switches using ffmpeg so scene detection triggers."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    # Concatenate 3 distinct solid-color 1-second clips so scene-change detection fires cleanly
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=160x120:d=1",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=160x120:d=1",
        "-f",
        "lavfi",
        "-i",
        "color=c=green:s=160x120:d=1",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0,format=yuv420p[v]",
        "-map",
        "[v]",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return proc.returncode == 0 and path.exists()


class TestVideoIdAndTimestamps(unittest.TestCase):
    def test_extract_youtube_urls_and_ids(self) -> None:
        cases = [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", ("dQw4w9WgXcQ", True)),
            ("https://youtu.be/dQw4w9WgXcQ?t=42", ("dQw4w9WgXcQ", True)),
            ("https://youtube.com/shorts/abcDEF12345", ("abcDEF12345", True)),
            ("https://www.youtube.com/embed/abcDEF12345", ("abcDEF12345", True)),
            ("dQw4w9WgXcQ", ("dQw4w9WgXcQ", True)),
            ("local_demo.mp4", ("local-demo", False)),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(extract_video_id(raw), expected)

    def test_timestamp_roundtrip(self) -> None:
        self.assertEqual(format_timestamp(0), "00:00")
        self.assertEqual(format_timestamp(75), "01:15")
        self.assertEqual(format_timestamp(3665), "01:01:05")
        self.assertAlmostEqual(parse_timestamp("01:15"), 75.0)
        self.assertAlmostEqual(parse_timestamp("01:01:05.500"), 3665.5)


class TestTranscriptParsers(unittest.TestCase):
    def test_parse_json_vtt_srt_and_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)

            # JSON
            json_path = tdir / "sample.json"
            json_path.write_text(
                json.dumps(
                    [
                        {"start": 5, "duration": 4, "text": "Run python --version"},
                        {"start": 12.5, "end": 18.0, "text": "Create a directory"},
                    ]
                ),
                encoding="utf-8",
            )
            segs = parse_transcript_file(json_path)
            self.assertEqual(len(segs), 2)
            self.assertEqual(segs[0].start_sec, 5.0)
            self.assertIn("python --version", segs[0].text)

            # YouTube json3
            json3_path = tdir / "sample.json3"
            json3_path.write_text(
                json.dumps(
                    {
                        "events": [
                            {
                                "tStartMs": 15000,
                                "dDurationMs": 3000,
                                "segs": [{"utf8": "Run "}, {"utf8": "echo hello"}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            segs3 = parse_transcript_file(json3_path)
            self.assertEqual(len(segs3), 1)
            self.assertEqual(segs3[0].start_sec, 15.0)
            self.assertEqual(segs3[0].text, "Run echo hello")

            # VTT
            vtt_path = tdir / "sample.vtt"
            vtt_path.write_text(
                "WEBVTT\n\n"
                "00:00:02.000 --> 00:00:05.000\n"
                "First step: run echo hi\n\n"
                "00:01:05.000 --> 00:01:10.000\n"
                "Decide between alpine and slim\n",
                encoding="utf-8",
            )
            segs_vtt = parse_transcript_file(vtt_path)
            self.assertEqual(len(segs_vtt), 2)
            self.assertEqual(segs_vtt[1].start_sec, 65.0)

            # SRT
            srt_path = tdir / "sample.srt"
            srt_path.write_text(
                "1\n00:00:10,000 --> 00:00:14,000\nCheck git status\n\n",
                encoding="utf-8",
            )
            segs_srt = parse_transcript_file(srt_path)
            self.assertEqual(len(segs_srt), 1)
            self.assertEqual(segs_srt[0].start_sec, 10.0)

            # Timestamped text
            txt_path = tdir / "sample.txt"
            txt_path.write_text(
                "[00:08] Run mkdir demo\n00:22 - Hand off credentials to admin\n",
                encoding="utf-8",
            )
            segs_txt = parse_transcript_file(txt_path)
            self.assertEqual(len(segs_txt), 2)
            self.assertEqual(segs_txt[0].start_sec, 8.0)
            self.assertEqual(segs_txt[1].start_sec, 22.0)


class TestKeyframeAndFallbackIngestion(unittest.TestCase):
    def test_real_ffmpeg_keyframe_extraction(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            video = tdir / "synthetic.mp4"
            self.assertTrue(_make_synthetic_video(video), "Failed to synthesize test video")
            kf_dir = tdir / "keyframes"
            frames, warnings = extract_keyframes(video, kf_dir)
            self.assertGreaterEqual(len(frames), 2, f"Expected >=2 keyframes, warnings={warnings}")
            for frame in frames:
                self.assertTrue(Path(frame.path).exists())
                self.assertGreaterEqual(frame.timestamp_sec, 0.0)

    def test_graceful_fallback_when_ffmpeg_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            fake_video = tdir / "dummy.mp4"
            fake_video.write_bytes(b"not-a-real-video")
            frames, warnings = extract_keyframes(fake_video, tdir / "kf", ffmpeg_bin="")
            self.assertEqual(frames, [])
            self.assertTrue(any("ffmpeg" in w.lower() for w in warnings))

    def test_graceful_fallback_when_yt_dlp_and_network_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            transcript = tdir / "t.txt"
            transcript.write_text("[00:10] Run python --version\n", encoding="utf-8")

            with mock.patch("v2s.ingestion._http_get_text", side_effect=OSError("offline")):
                ingested = ingest_video(
                    "https://www.youtube.com/watch?v=abcDEF12345",
                    transcript_file=transcript,
                    title="Offline YouTube Fixture",
                    published_at="2026-01-15",
                    yt_dlp_bin="",
                    ffmpeg_bin="",
                )
            self.assertEqual(ingested.metadata.video_id, "abcDEF12345")
            self.assertEqual(ingested.metadata.title, "Offline YouTube Fixture")
            self.assertEqual(len(ingested.transcript), 1)
            self.assertEqual(ingested.keyframes, [])
            self.assertTrue(len(ingested.warnings) >= 1)

    def test_cli_ingest_offline_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            transcript = tdir / "t.txt"
            transcript.write_text("[00:05] Run echo hello\n", encoding="utf-8")
            rc = cli_main(
                [
                    "ingest",
                    "local-fixture",
                    "--category",
                    "backend/docker",
                    "--library",
                    str(tdir / "skills"),
                    "--transcript-file",
                    str(transcript),
                    "--title",
                    "Local CLI Fixture",
                    "--date",
                    "2026-02-01",
                ]
            )
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
