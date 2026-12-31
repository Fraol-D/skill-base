"""Phase 1 tests: Video ingestion, transcript parsing, ffmpeg keyframe extraction, and graceful fallbacks."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from skill_base.cli import main as cli_main
from skill_base.ingestion import (
    _select_yt_dlp_subtitle_target,
    extract_keyframes,
    extract_video_id,
    ingest_video,
    parse_transcript_file,
    resolve_yt_dlp_command,
)
from skill_base.utils import format_timestamp, parse_timestamp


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

            with mock.patch("skill_base.ingestion._http_get_text", side_effect=OSError("offline")):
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


class TestYtDlpResolutionAndVideoCleanup(unittest.TestCase):
    def test_resolve_yt_dlp_command_fallback_order(self) -> None:
        # Explicit empty string disables yt-dlp
        self.assertIsNone(resolve_yt_dlp_command(""))
        self.assertEqual(resolve_yt_dlp_command("custom-yt-dlp"), ["custom-yt-dlp"])

        # 1. Prefers yt-dlp on PATH
        with mock.patch("skill_base.ingestion.shutil.which", return_value="yt-dlp"):
            self.assertEqual(resolve_yt_dlp_command(), ["yt-dlp"])

        # 2. Falls back to [sys.executable, "-m", "yt_dlp"] when not on PATH
        with (
            mock.patch("skill_base.ingestion.shutil.which", return_value=None),
            mock.patch("skill_base.ingestion.importlib.util.find_spec", return_value=object()),
        ):
            self.assertEqual(resolve_yt_dlp_command(), [sys.executable, "-m", "yt_dlp"])

        # 3. Falls back to ["py", "-3.13", "-m", "yt_dlp"] when module absent from current interpreter
        def fake_which(name: str) -> str | None:
            return "py" if name == "py" else None

        fake_proc = subprocess.CompletedProcess(["py", "-3.13", "-m", "yt_dlp", "--version"], 0, "2026.12.12\n", "")
        with (
            mock.patch("skill_base.ingestion.shutil.which", side_effect=fake_which),
            mock.patch("skill_base.ingestion.importlib.util.find_spec", return_value=None),
            mock.patch("skill_base.ingestion.subprocess.run", return_value=fake_proc),
        ):
            self.assertEqual(resolve_yt_dlp_command(), ["py", "-3.13", "-m", "yt_dlp"])

        # 4. Returns None cleanly when none are available
        with (
            mock.patch("skill_base.ingestion.shutil.which", return_value=None),
            mock.patch("skill_base.ingestion.importlib.util.find_spec", return_value=None),
        ):
            self.assertIsNone(resolve_yt_dlp_command())

    def test_subtitle_target_prefers_english_manual_then_auto_then_fallback(self) -> None:
        info_manual_en = {
            "subtitles": {"es": [], "en-US": []},
            "automatic_captions": {"en": []},
        }
        self.assertEqual(_select_yt_dlp_subtitle_target(info_manual_en), (False, "en-US", True))

        info_auto_en = {
            "subtitles": {"fr": []},
            "automatic_captions": {"en-orig": [], "fr": []},
        }
        self.assertEqual(_select_yt_dlp_subtitle_target(info_auto_en), (True, "en-orig", True))

        info_non_en = {
            "subtitles": {"de": []},
            "automatic_captions": {"es": []},
        }
        self.assertEqual(_select_yt_dlp_subtitle_target(info_non_en), (False, "de", False))

    def test_downloaded_youtube_video_auto_deleted_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr = tdir / "t.txt"
            tr.write_text("[00:05] Run echo ok\n", encoding="utf-8")
            kf_dir = tdir / "kf"
            created_files: list[Path] = []

            def fake_download(video_id: str, out_dir: Path, **kwargs: object) -> tuple[Path, list[str]]:
                out_dir.mkdir(parents=True, exist_ok=True)
                vp = out_dir / f"{video_id}.mp4"
                vp.write_bytes(b"fake-mp4-data")
                created_files.append(vp)
                return vp, []

            with (
                mock.patch("skill_base.ingestion.resolve_yt_dlp_command", return_value=["yt-dlp"]),
                mock.patch("skill_base.ingestion.download_youtube_video", side_effect=fake_download),
            ):
                ingested = ingest_video(
                    "https://www.youtube.com/watch?v=abcDEF12345",
                    transcript_file=tr,
                    title="Auto Cleanup Demo",
                    published_at="2026-03-01",
                    keyframes_dir=kf_dir,
                    ffmpeg_bin="",
                )

            self.assertEqual(len(created_files), 1)
            dl_file = created_files[0]
            self.assertFalse(dl_file.exists(), "Downloaded temp video must be auto-deleted by default")
            self.assertFalse(dl_file.parent.exists(), "Temp download directory must be removed")
            self.assertTrue(ingested.temp_video_deleted)
            self.assertIsNone(ingested.kept_video_path)
            self.assertIsNone(ingested.video_path)

    def test_downloaded_youtube_video_preserved_with_keep_video_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr = tdir / "t.txt"
            tr.write_text("[00:05] Run echo ok\n", encoding="utf-8")
            lib = tdir / "skills"

            def fake_download(video_id: str, out_dir: Path, **kwargs: object) -> tuple[Path, list[str]]:
                out_dir.mkdir(parents=True, exist_ok=True)
                vp = out_dir / f"{video_id}.mp4"
                vp.write_bytes(b"fake-mp4-kept")
                return vp, []

            buf = io.StringIO()
            with (
                mock.patch("skill_base.ingestion.resolve_yt_dlp_command", return_value=["yt-dlp"]),
                mock.patch("skill_base.ingestion.download_youtube_video", side_effect=fake_download),
                mock.patch("skill_base.ingestion.extract_keyframes", return_value=([], [])),
                redirect_stdout(buf),
            ):
                rc = cli_main(
                    [
                        "ingest",
                        "https://www.youtube.com/watch?v=abcDEF12345",
                        "--category",
                        "python/cli",
                        "--library",
                        str(lib),
                        "--transcript-file",
                        str(tr),
                        "--title",
                        "Keep Video Demo",
                        "--date",
                        "2026-03-01",
                        "--keep-video",
                    ]
                )

            self.assertEqual(rc, 0)
            kept_path = lib / "python-cli" / "videos" / "abcDEF12345.mp4"
            self.assertTrue(kept_path.exists(), "--keep-video must preserve the downloaded video")
            self.assertIn("Kept downloaded video:", buf.getvalue())
            self.assertIn("abcDEF12345.mp4", buf.getvalue())

    def test_temp_video_cleaned_up_on_error_unless_keep_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr = tdir / "t.txt"
            tr.write_text("[00:05] Run echo ok\n", encoding="utf-8")

            # Case 1: default (keep_video=False) -> deleted even when extract_keyframes raises
            created_default: list[Path] = []

            def fake_download_1(video_id: str, out_dir: Path, **kwargs: object) -> tuple[Path, list[str]]:
                out_dir.mkdir(parents=True, exist_ok=True)
                vp = out_dir / f"{video_id}.mp4"
                vp.write_bytes(b"temp-video-on-error")
                created_default.append(vp)
                return vp, []

            with (
                mock.patch("skill_base.ingestion.resolve_yt_dlp_command", return_value=["yt-dlp"]),
                mock.patch("skill_base.ingestion.download_youtube_video", side_effect=fake_download_1),
                mock.patch("skill_base.ingestion.extract_keyframes", side_effect=RuntimeError("boom")),
            ):
                with self.assertRaises(RuntimeError):
                    ingest_video(
                        "https://www.youtube.com/watch?v=abcDEF12345",
                        transcript_file=tr,
                        title="Error Cleanup Demo",
                        published_at="2026-03-01",
                        keep_video=False,
                    )

            self.assertEqual(len(created_default), 1)
            self.assertFalse(created_default[0].exists(), "Temp video must be cleaned up on error")
            self.assertFalse(created_default[0].parent.exists())

            # Case 2: keep_video=True -> preserved even when extract_keyframes raises
            keep_dir = tdir / "kept_on_err"
            created_kept: list[Path] = []

            def fake_download_2(video_id: str, out_dir: Path, **kwargs: object) -> tuple[Path, list[str]]:
                out_dir.mkdir(parents=True, exist_ok=True)
                vp = out_dir / f"{video_id}.mp4"
                vp.write_bytes(b"kept-video-on-error")
                created_kept.append(vp)
                return vp, []

            with (
                mock.patch("skill_base.ingestion.resolve_yt_dlp_command", return_value=["yt-dlp"]),
                mock.patch("skill_base.ingestion.download_youtube_video", side_effect=fake_download_2),
                mock.patch("skill_base.ingestion.extract_keyframes", side_effect=RuntimeError("boom")),
            ):
                with self.assertRaises(RuntimeError):
                    ingest_video(
                        "https://www.youtube.com/watch?v=abcDEF12345",
                        transcript_file=tr,
                        title="Error Keep Demo",
                        published_at="2026-03-01",
                        keep_video=True,
                        video_download_dir=keep_dir,
                    )

            self.assertEqual(len(created_kept), 1)
            self.assertTrue(created_kept[0].exists(), "Video must be preserved on error when keep_video=True")

    def test_user_supplied_local_video_never_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            tr = tdir / "t.txt"
            tr.write_text("[00:05] Run echo ok\n", encoding="utf-8")
            user_video = tdir / "my_tutorial.mp4"
            user_video.write_bytes(b"precious-user-video")

            # Normal run with default keep_video=False
            ingested = ingest_video(
                "https://www.youtube.com/watch?v=abcDEF12345",
                local_video=user_video,
                transcript_file=tr,
                title="Local Video Never Deleted",
                published_at="2026-03-01",
                ffmpeg_bin="",
                yt_dlp_bin="",
            )
            self.assertTrue(user_video.exists(), "User-supplied --local-video must never be deleted")
            self.assertFalse(ingested.temp_video_deleted)
            self.assertEqual(ingested.video_path, str(user_video))

            # Error run with default keep_video=False
            with mock.patch("skill_base.ingestion.extract_keyframes", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    ingest_video(
                        "https://www.youtube.com/watch?v=abcDEF12345",
                        local_video=user_video,
                        transcript_file=tr,
                        title="Local Video Never Deleted On Error",
                        published_at="2026-03-01",
                        yt_dlp_bin="",
                    )
            self.assertTrue(user_video.exists(), "User-supplied --local-video must never be deleted on error")


if __name__ == "__main__":
    unittest.main()
