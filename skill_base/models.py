"""Core data models for the skill_base pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


VALID_STEP_TAGS = ("EXECUTE", "HAND OFF", "DECIDE")
VALID_STATUSES = ("verified", "partial", "unverified")


@dataclass
class VideoMetadata:
    video_id: str
    url: str
    title: str
    published_at: str = ""
    channel: str = ""
    duration_sec: float | None = None
    ingested_at: str = ""

    def to_source_dict(self) -> dict[str, str]:
        return {
            "video_id": self.video_id,
            "url": self.url,
            "title": self.title,
            "published_at": self.published_at,
            "ingested_at": self.ingested_at,
        }


@dataclass
class TranscriptSegment:
    start_sec: float
    end_sec: float
    text: str


@dataclass
class Keyframe:
    timestamp_sec: float
    path: str
    frame_index: int = 0
    note: str = ""


@dataclass
class IngestedVideo:
    metadata: VideoMetadata
    transcript: list[TranscriptSegment] = field(default_factory=list)
    keyframes: list[Keyframe] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    video_path: str | None = None
    kept_video_path: str | None = None
    temp_video_deleted: bool = False


@dataclass
class SkillStep:
    tag: str  # EXECUTE | HAND OFF | DECIDE
    summary: str
    sources: list[str] = field(default_factory=list)  # e.g. ["vid1@00:15"]
    status: str = "unverified"  # verified | partial | unverified
    commands: list[str] = field(default_factory=list)
    details: str = ""
    verification_note: str = ""


@dataclass
class SkillDocument:
    name: str
    description: str
    category: str
    sources: list[dict[str, str]] = field(default_factory=list)
    updated_at: str = ""
    steps: list[SkillStep] = field(default_factory=list)
    overview: str = ""
    references: list[str] = field(default_factory=list)
    verification_summary: list[str] = field(default_factory=list)
    extra_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class StepVerificationResult:
    step_index: int
    tag: str
    summary: str
    status: str  # verified | partial | unverified
    reason: str
    commands_run: list[str] = field(default_factory=list)
    exit_codes: list[int] = field(default_factory=list)


@dataclass
class VerificationReport:
    skill_path: str
    verified_at: str
    results: list[StepVerificationResult] = field(default_factory=list)

    @property
    def verified_count(self) -> int:
        return sum(1 for r in self.results if r.status == "verified")

    @property
    def partial_count(self) -> int:
        return sum(1 for r in self.results if r.status == "partial")

    @property
    def unverified_count(self) -> int:
        return sum(1 for r in self.results if r.status == "unverified")
