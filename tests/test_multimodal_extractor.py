"""Tests for multimodal keyframe support, sampling, fallbacks, and BYOK overrides in extractor.py."""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skill_base.extractor import (
    DEFAULT_MAX_KEYFRAMES,
    LLMExtractor,
    LocalStructuredExtractor,
    get_extractor,
    sample_keyframes,
)
from skill_base.models import IngestedVideo, Keyframe, TranscriptSegment, VideoMetadata


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _make_ingested(keyframes: list[Keyframe], transcript: list[TranscriptSegment] | None = None) -> IngestedVideo:
    return IngestedVideo(
        metadata=VideoMetadata(
            video_id="vidStory001",
            url="https://www.youtube.com/watch?v=vidStory001",
            title="How I Fixed Our Docker Build",
            published_at="2026-04-01",
            ingested_at="2026-12-31T12:00:00Z",
        ),
        transcript=(
            transcript
            if transcript is not None
            else [
                TranscriptSegment(5.0, 12.0, "So yesterday our CI broke and I tried rebuilding."),
                TranscriptSegment(15.0, 25.0, "Then I ran python --version on screen and fixed the Dockerfile."),
            ]
        ),
        keyframes=keyframes,
    )


class TestMultimodalExtractor(unittest.TestCase):
    def test_gemini_multimodal_payload_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            kf1 = tdir / "frame_001.jpg"
            kf2 = tdir / "frame_002.png"
            kf1_bytes = b"\xff\xd8\xff\xe0FAKE_JPEG_1"
            kf2_bytes = b"\x89PNG\r\n\x1a\nFAKE_PNG_2"
            kf1.write_bytes(kf1_bytes)
            kf2.write_bytes(kf2_bytes)

            ingested = _make_ingested(
                [
                    Keyframe(timestamp_sec=5.0, path=str(kf1), frame_index=1, note="scene-change"),
                    Keyframe(timestamp_sec=18.0, path=str(kf2), frame_index=2, note="scene-change"),
                ]
            )

            captured: dict[str, object] = {}

            def _fake_urlopen(req, timeout=None):
                captured["url"] = req.full_url
                captured["headers"] = {k.lower(): v for k, v in req.header_items()}
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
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
                                                        "summary": "Check Python version",
                                                        "timestamp_sec": 15,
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

            ext = LLMExtractor("gem-secret-key-999", provider="gemini", model="gemini-2.0-flash")
            with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                steps = ext.extract(ingested, "backend/docker")

            self.assertEqual(len(steps), 1)
            self.assertEqual(steps[0].tag, "EXECUTE")
            self.assertEqual(steps[0].commands, ["python --version"])
            self.assertEqual(steps[0].sources, ["vidStory001@00:15"])
            self.assertEqual(ext.last_extractor_used, "llm:gemini")
            self.assertEqual(ext.last_keyframes_attached, 2)

            # API key passed via header, never in URL query string
            self.assertNotIn("gem-secret-key-999", str(captured["url"]))
            self.assertEqual(captured["headers"]["x-goog-api-key"], "gem-secret-key-999")

            body = captured["body"]
            parts = body["contents"][0]["parts"]
            self.assertEqual(len(parts), 3)
            self.assertIn("text", parts[0])
            self.assertIn("story-format", parts[0]["text"].lower())
            self.assertIn("Frame 1: [00:05]", parts[0]["text"])
            self.assertIn("Frame 2: [00:18]", parts[0]["text"])

            self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/jpeg")
            self.assertEqual(
                parts[1]["inline_data"]["data"],
                base64.b64encode(kf1_bytes).decode("ascii"),
            )
            self.assertEqual(parts[2]["inline_data"]["mime_type"], "image/png")
            self.assertEqual(
                parts[2]["inline_data"]["data"],
                base64.b64encode(kf2_bytes).decode("ascii"),
            )

    def test_openai_multimodal_payload_and_custom_base_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            kf1 = tdir / "frame_001.webp"
            kf1_bytes = b"RIFF\x00\x00\x00\x00WEBPFAKE"
            kf1.write_bytes(kf1_bytes)

            ingested = _make_ingested(
                [Keyframe(timestamp_sec=12.0, path=str(kf1), frame_index=1, note="interval")]
            )

            captured: dict[str, object] = {}

            def _fake_urlopen(req, timeout=None):
                captured["url"] = req.full_url
                captured["headers"] = {k.lower(): v for k, v in req.header_items()}
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        [
                                            {
                                                "tag": "DECIDE",
                                                "summary": "Pick slim vs alpine base image",
                                                "timestamp_sec": 12,
                                                "commands": [],
                                            }
                                        ]
                                    )
                                }
                            }
                        ]
                    }
                )

            ext = LLMExtractor(
                "sk-custom-test-key",
                provider="openai",
                model="gpt-4o",
                base_url="https://proxy.example.com/v1/",
            )
            with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                steps = ext.extract(ingested, "backend/docker")

            self.assertEqual(len(steps), 1)
            self.assertEqual(steps[0].tag, "DECIDE")
            self.assertEqual(ext.last_extractor_used, "llm:openai")
            self.assertEqual(ext.last_keyframes_attached, 1)

            self.assertEqual(captured["url"], "https://proxy.example.com/v1/chat/completions")
            self.assertEqual(captured["headers"]["authorization"], "Bearer sk-custom-test-key")

            body = captured["body"]
            self.assertEqual(body["model"], "gpt-4o")
            user_content = body["messages"][1]["content"]
            self.assertIsInstance(user_content, list)
            self.assertEqual(len(user_content), 2)
            self.assertEqual(user_content[0]["type"], "text")
            self.assertIn("Frame 1: [00:12]", user_content[0]["text"])
            self.assertEqual(user_content[1]["type"], "image_url")
            expected_url = f"data:image/webp;base64,{base64.b64encode(kf1_bytes).decode('ascii')}"
            self.assertEqual(user_content[1]["image_url"]["url"], expected_url)

    def test_keyframe_even_sampling_cap_default_12_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            kfs: list[Keyframe] = []
            for idx in range(20):
                p = tdir / f"frame_{idx:03d}.jpg"
                p.write_bytes(f"IMG_{idx:03d}".encode("ascii"))
                kfs.append(Keyframe(timestamp_sec=float(idx * 5), path=str(p), frame_index=idx + 1))

            sampled = sample_keyframes(kfs, DEFAULT_MAX_KEYFRAMES)
            self.assertEqual(len(sampled), 12)
            # Preserves first and last frame across the video timeline
            self.assertEqual(sampled[0].timestamp_sec, 0.0)
            self.assertEqual(sampled[-1].timestamp_sec, 95.0)

            ingested = _make_ingested(kfs)
            captured: dict[str, object] = {}

            def _fake_urlopen(req, timeout=None):
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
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
                                                        "summary": "Run test",
                                                        "timestamp_sec": 5,
                                                        "commands": ["echo ok"],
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

            ext_default = LLMExtractor("k", provider="gemini")
            with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                ext_default.extract(ingested, "ops/test")
            self.assertEqual(ext_default.last_keyframes_attached, 12)
            # 1 text part + 12 inline_data parts
            self.assertEqual(len(captured["body"]["contents"][0]["parts"]), 13)

            ext_small = LLMExtractor("k", provider="openai", max_keyframes=4)
            def _fake_openai(req, timeout=None):
                captured["openai_body"] = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        [
                                            {
                                                "tag": "EXECUTE",
                                                "summary": "Run test",
                                                "timestamp_sec": 5,
                                                "commands": ["echo ok"],
                                            }
                                        ]
                                    )
                                }
                            }
                        ]
                    }
                )

            with mock.patch("urllib.request.urlopen", side_effect=_fake_openai):
                ext_small.extract(ingested, "ops/test")
            self.assertEqual(ext_small.last_keyframes_attached, 4)
            # 1 text part + 4 image_url parts
            self.assertEqual(len(captured["openai_body"]["messages"][1]["content"]), 5)

    def test_missing_or_unreadable_keyframes_fallback_to_text_only_llm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            missing = tdir / "does_not_exist.jpg"
            empty_file = tdir / "empty.png"
            empty_file.write_bytes(b"")
            non_img = tdir / "notes.txt"
            non_img.write_text("not an image", encoding="utf-8")

            ingested = _make_ingested(
                [
                    Keyframe(timestamp_sec=5.0, path=str(missing), frame_index=1),
                    Keyframe(timestamp_sec=10.0, path=str(empty_file), frame_index=2),
                    Keyframe(timestamp_sec=15.0, path=str(non_img), frame_index=3),
                ]
            )

            captured: dict[str, object] = {}

            def _fake_openai(req, timeout=None):
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        [
                                            {
                                                "tag": "EXECUTE",
                                                "summary": "Verify Python",
                                                "timestamp_sec": 15,
                                                "commands": ["python --version"],
                                            }
                                        ]
                                    )
                                }
                            }
                        ]
                    }
                )

            ext = LLMExtractor("sk-text-only", provider="openai")
            with mock.patch("urllib.request.urlopen", side_effect=_fake_openai):
                steps = ext.extract(ingested, "backend/docker")

            self.assertEqual(len(steps), 1)
            self.assertEqual(ext.last_extractor_used, "llm:openai")
            self.assertEqual(ext.last_keyframes_attached, 0)
            # Pure text-only user content string when no keyframes are readable
            self.assertIsInstance(captured["body"]["messages"][1]["content"], str)

    def test_llm_failure_falls_back_to_local_and_redacts_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            kf = tdir / "frame_001.jpg"
            kf.write_bytes(b"\xff\xd8\xffFAKE")
            ingested = _make_ingested([Keyframe(timestamp_sec=5.0, path=str(kf), frame_index=1)])

            secret = "super-secret-byok-key-XYZ"
            ext = LLMExtractor(secret, provider="gemini")
            with mock.patch(
                "urllib.request.urlopen",
                side_effect=RuntimeError(f"upstream rejected key={secret}"),
            ):
                steps = ext.extract(ingested, "backend/docker")

            self.assertGreaterEqual(len(steps), 1)
            self.assertEqual(ext.last_extractor_used, "local")
            self.assertEqual(ext.last_keyframes_attached, 0)
            self.assertTrue(any("fell back" in w.lower() for w in ingested.warnings))
            for w in ingested.warnings:
                self.assertNotIn(secret, w)

    def test_get_extractor_per_request_overrides_do_not_mutate_environ(self) -> None:
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "SKILL_BASE_LLM_API_KEY",
                "SKILL_BASE_LLM_PROVIDER",
                "SKILL_BASE_LLM_MODEL",
                "SKILL_BASE_LLM_BASE_URL",
                "OPENAI_API_KEY",
                "GEMINI_API_KEY",
            }
        }
        with mock.patch.dict(
            os.environ,
            {
                **base_env,
                "OPENAI_API_KEY": "env-openai-key",
                "SKILL_BASE_LLM_MODEL": "env-model",
            },
            clear=True,
        ):
            before_env = dict(os.environ)

            ext = get_extractor(
                api_key="req-gemini-key",
                provider="gemini",
                model="gemini-2.5-flash",
                base_url="https://custom-gemini.example.com/v1beta",
                max_keyframes=6,
            )
            self.assertIsInstance(ext, LLMExtractor)
            assert isinstance(ext, LLMExtractor)
            self.assertEqual(ext.api_key, "req-gemini-key")
            self.assertEqual(ext.provider, "gemini")
            self.assertEqual(ext.model, "gemini-2.5-flash")
            self.assertEqual(ext.base_url, "https://custom-gemini.example.com/v1beta")
            self.assertEqual(ext.max_keyframes, 6)

            # Verify os.environ was not mutated at all
            self.assertEqual(dict(os.environ), before_env)

            # Custom provider normalizes cleanly to openai-compatible
            ext_custom = get_extractor(
                api_key="req-custom-key",
                provider="custom",
                base_url="https://openrouter.ai/api/v1",
            )
            self.assertIsInstance(ext_custom, LLMExtractor)
            assert isinstance(ext_custom, LLMExtractor)
            self.assertEqual(ext_custom.provider, "openai")
            self.assertEqual(ext_custom.base_url, "https://openrouter.ai/api/v1")
            self.assertEqual(dict(os.environ), before_env)


if __name__ == "__main__":
    unittest.main()
