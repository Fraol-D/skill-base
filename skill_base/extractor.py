"""Phase 2: Structured step extractors (deterministic local + pluggable LLM)."""

from __future__ import annotations

import abc
import base64
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from skill_base.models import IngestedVideo, Keyframe, SkillStep, TranscriptSegment, VALID_STEP_TAGS
from skill_base.utils import format_provenance, format_timestamp

DEFAULT_MAX_KEYFRAMES = 12
_KEYFRAME_MIME_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def sample_keyframes(
    keyframes: Sequence[Keyframe],
    max_keyframes: int = DEFAULT_MAX_KEYFRAMES,
) -> list[Keyframe]:
    """Evenly sample up to `max_keyframes` items from `keyframes` while preserving order."""
    if max_keyframes <= 0 or not keyframes:
        return []
    n = len(keyframes)
    if n <= max_keyframes:
        return list(keyframes)
    if max_keyframes == 1:
        return [keyframes[0]]
    indices = [round(i * (n - 1) / (max_keyframes - 1)) for i in range(max_keyframes)]
    return [keyframes[idx] for idx in indices]


def _load_multimodal_keyframes(
    keyframes: Sequence[Keyframe],
    max_keyframes: int = DEFAULT_MAX_KEYFRAMES,
) -> list[tuple[Keyframe, str, str]]:
    """Filter existing image keyframes, evenly sample up to `max_keyframes`, and base64-encode them.

    Missing or unreadable files are skipped gracefully.
    """
    if max_keyframes <= 0 or not keyframes:
        return []

    valid_candidates: list[tuple[Keyframe, Path, str]] = []
    for kf in keyframes:
        raw_path = (kf.path or "").strip()
        if not raw_path:
            continue
        p = Path(raw_path)
        mime = _KEYFRAME_MIME_TYPES.get(p.suffix.lower())
        if not mime:
            continue
        try:
            if not p.is_file() or p.stat().st_size <= 0:
                continue
        except OSError:
            continue
        valid_candidates.append((kf, p, mime))

    if not valid_candidates:
        return []

    # Evenly sample across valid existing image keyframes
    sampled_kfs = sample_keyframes([item[0] for item in valid_candidates], max_keyframes)
    sampled_ids = {id(kf) for kf in sampled_kfs}
    selected = [item for item in valid_candidates if id(item[0]) in sampled_ids]

    encoded: list[tuple[Keyframe, str, str]] = []
    for kf, path, mime in selected:
        try:
            raw = path.read_bytes()
            if not raw:
                continue
            b64 = base64.b64encode(raw).decode("ascii")
            encoded.append((kf, mime, b64))
        except OSError:
            continue
    return encoded


def _redact_secret(text: str, secret: str) -> str:
    """Ensure an API key never leaks into warnings, logs, or error strings."""
    if not secret:
        return text
    cleaned = text.replace(secret, "[REDACTED]")
    encoded_secret = urllib.parse.quote(secret, safe="")
    if encoded_secret and encoded_secret != secret:
        cleaned = cleaned.replace(encoded_secret, "[REDACTED]")
    return cleaned


_FILLER_RE = re.compile(
    r"^(?:hey\s+everyone|welcome\s+back|in\s+this\s+video|don't\s+forget\s+to\s+(?:like|subscribe)|"
    r"thanks\s+for\s+watching|smash\s+that\s+like|subscribe\s+to|hit\s+the\s+bell)",
    re.IGNORECASE,
)

_BACKTICK_CMD_RE = re.compile(r"`([^`]{2,200})`")
_DOLLAR_CMD_RE = re.compile(r"(?:^|\s)\$\s+([A-Za-z0-9_./\\-][^\n.;!?]{1,180})")
_IMPERATIVE_RUN_RE = re.compile(
    r"\b(?:run|execute|type|enter|invoke|call)\s+(?:the\s+command\s+)?[\"']?([A-Za-z0-9_./\\-][^\n.;!?]{1,180})[\"']?",
    re.IGNORECASE,
)

_CLI_PREFIXES = (
    "python",
    "py ",
    "pytest",
    "git ",
    "docker ",
    "docker-compose",
    "kubectl ",
    "helm ",
    "terraform ",
    "echo ",
    "mkdir ",
    "cd ",
    "ls",
    "dir",
    "cat ",
    "type ",
    "touch ",
    "cp ",
    "mv ",
    "rm ",
    "del ",
    "rmdir ",
    "sudo ",
    "curl ",
    "wget ",
    "npm ",
    "npx ",
    "pnpm ",
    "yarn ",
    "node ",
    "pip ",
    "uv ",
    "cargo ",
    "go ",
    "make ",
    "chmod ",
    "chown ",
    "sh ",
    "bash ",
    "powershell ",
    "ffmpeg ",
    "yt-dlp ",
    "format ",
    "shutdown",
)

_HANDOFF_KEYWORDS = (
    "hand off",
    "handoff",
    "credentials",
    "api key",
    "secret key",
    "access token",
    "admin",
    "administrator",
    "approval",
    "approve",
    "sign in",
    "log in",
    "login",
    "dashboard",
    "web console",
    "browser",
    "portal",
    "billing",
    "manual",
    "manually",
    "ask your team",
    "obtain",
    "request access",
    "paste your",
    "configure in ui",
    "click ",
)

_DECIDE_KEYWORDS = (
    "decide",
    "choose",
    "select between",
    "versus",
    " vs ",
    " vs.",
    "tradeoff",
    "trade-off",
    "depending on",
    "if you need",
    "whether to",
    "compare",
    "option",
    "prefer",
    "consider",
    "when to use",
    "pick between",
    "or use ",
)


def _clean_command(raw: str) -> str:
    cmd = raw.strip().strip("\"'`")
    cmd = re.sub(r"\s+", " ", cmd).strip()
    # Trim trailing punctuation that isn't part of shell syntax
    cmd = re.sub(r"[.,;:!?]+$", "", cmd).strip()
    return cmd


def _looks_like_command(candidate: str) -> bool:
    low = candidate.strip().lower()
    if not low or len(low) < 2:
        return False
    if any(low.startswith(p) for p in _CLI_PREFIXES):
        return True
    # Also detect flags like `foo --bar` or env assignment `FOO=bar cmd` or pipes/redirects
    if re.search(r"\s--?[A-Za-z0-9]", candidate) and len(candidate.split()) <= 16:
        return True
    if any(tok in candidate for tok in (" | ", " > ", " >> ", " && ")):
        return True
    return False


def _extract_command_from_text(text: str) -> str | None:
    # 1. Explicit backtick code span
    for match in _BACKTICK_CMD_RE.finditer(text):
        cand = _clean_command(match.group(1))
        if _looks_like_command(cand) or len(cand.split()) >= 2:
            return cand

    # 2. Shell `$ cmd` prompt
    m_dollar = _DOLLAR_CMD_RE.search(text)
    if m_dollar:
        cand = _clean_command(m_dollar.group(1))
        if cand:
            return cand

    # 3. Direct CLI command prefix at start of sentence
    stripped = text.strip()
    if _looks_like_command(stripped):
        return _clean_command(stripped)

    # 4. Imperative phrase: "Run docker build -t app ."
    m_imp = _IMPERATIVE_RUN_RE.search(text)
    if m_imp:
        cand = _clean_command(m_imp.group(1))
        # Strip conversational tail like "to check the version" if command prefix is clear
        cand = re.split(
            r"\s+(?:to\s+(?:verify|check|see|confirm|ensure|start|create|build|test|run)|so\s+that|which\s+will)\b",
            cand,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if cand and (_looks_like_command(cand) or len(cand.split()) <= 8):
            return cand

    return None


def _summarize_segment(text: str, max_len: int = 140) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3].rstrip() + "..."


class BaseExtractor(abc.ABC):
    """Pluggable interface for extracting structured SkillSteps from an IngestedVideo."""

    last_extractor_used: str = "local"
    last_keyframes_attached: int = 0

    @abc.abstractmethod
    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
        """Return ordered SkillStep items with tags, provenance, and unverified status."""


class LocalStructuredExtractor(BaseExtractor):
    """Deterministic zero-API-key extractor converting transcript + keyframes into tagged steps."""

    def __init__(self) -> None:
        self.last_extractor_used = "local"
        self.last_keyframes_attached = 0

    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
        self.last_extractor_used = "local"
        self.last_keyframes_attached = 0
        video_id = ingested.metadata.video_id
        steps: list[SkillStep] = []

        for seg in ingested.transcript:
            text = re.sub(r"\s+", " ", seg.text).strip()
            if not text or len(text) < 4:
                continue
            if _FILLER_RE.match(text):
                continue

            provenance = format_provenance(video_id, seg.start_sec)
            low = f" {text.lower()} "

            # Check explicit tag prefix in transcript (e.g. "[HAND OFF] ..." or "[DECIDE] ...")
            explicit_tag = self._parse_explicit_tag(text)
            cmd = _extract_command_from_text(text)

            if explicit_tag == "HAND OFF" or (
                explicit_tag is None and any(kw in low for kw in _HANDOFF_KEYWORDS) and cmd is None
            ):
                steps.append(
                    SkillStep(
                        tag="HAND OFF",
                        summary=_summarize_segment(self._strip_explicit_tag(text)),
                        sources=[provenance],
                        status="unverified",
                    )
                )
                continue

            if explicit_tag == "DECIDE" or (
                explicit_tag is None and any(kw in low for kw in _DECIDE_KEYWORDS) and cmd is None
            ):
                steps.append(
                    SkillStep(
                        tag="DECIDE",
                        summary=_summarize_segment(self._strip_explicit_tag(text)),
                        sources=[provenance],
                        status="unverified",
                    )
                )
                continue

            if cmd is not None or explicit_tag == "EXECUTE":
                summary = _summarize_segment(self._strip_explicit_tag(text))
                steps.append(
                    SkillStep(
                        tag="EXECUTE",
                        summary=summary,
                        sources=[provenance],
                        status="unverified",
                        commands=[cmd] if cmd else [],
                    )
                )
                continue

            # Instructional fallback: classify as DECIDE if advisory, else HAND OFF
            if any(w in low for w in (" should ", " best ", " avoid ", " recommended ", " use ")):
                tag = "DECIDE"
            else:
                tag = "HAND OFF"
            steps.append(
                SkillStep(
                    tag=tag,
                    summary=_summarize_segment(text),
                    sources=[provenance],
                    status="unverified",
                )
            )

        if not steps:
            note = (
                f"Review source video '{ingested.metadata.title}' manually or supply --transcript-file "
                f"(no actionable transcript segments were extracted for category '{category}')."
            )
            steps.append(
                SkillStep(
                    tag="HAND OFF",
                    summary=note,
                    sources=[format_provenance(video_id, 0.0)],
                    status="unverified",
                )
            )

        return steps

    @staticmethod
    def _parse_explicit_tag(text: str) -> str | None:
        m = re.match(r"^\s*\[(EXECUTE|HAND OFF|DECIDE)\]\s*", text, flags=re.IGNORECASE)
        if m:
            return m.group(1).upper()
        return None

    @staticmethod
    def _strip_explicit_tag(text: str) -> str:
        return re.sub(r"^\s*\[(EXECUTE|HAND OFF|DECIDE)\]\s*", "", text, flags=re.IGNORECASE).strip()


class LLMExtractor(BaseExtractor):
    """Pluggable multimodal LLM-backed extractor supporting Gemini and OpenAI-compatible APIs.

    Attaches up to `max_keyframes` evenly sampled base64 keyframes alongside the timestamped
    transcript when keyframe image files exist. Falls back cleanly to LocalStructuredExtractor
    if the remote request or response parsing fails.
    """

    def __init__(
        self,
        api_key: str,
        provider: str = "openai",
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_keyframes: int = DEFAULT_MAX_KEYFRAMES,
    ) -> None:
        norm_provider = (provider or "openai").strip().lower()
        if norm_provider == "custom":
            norm_provider = "openai"
        if norm_provider not in {"gemini", "openai"}:
            norm_provider = "openai"

        self.api_key = api_key
        self.provider = norm_provider
        self.model = (model or "").strip() or (
            "gemini-2.0-flash" if self.provider == "gemini" else "gpt-4o-mini"
        )
        raw_base = (base_url or "").strip()
        self.base_url = (
            raw_base
            or (
                "https://generativelanguage.googleapis.com/v1beta"
                if self.provider == "gemini"
                else "https://api.openai.com/v1"
            )
        ).rstrip("/")
        self.timeout = timeout
        self.max_keyframes = max(0, int(max_keyframes))
        self._fallback = LocalStructuredExtractor()
        self.last_extractor_used = f"llm:{self.provider}"
        self.last_keyframes_attached = 0

    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
        encoded_keyframes = _load_multimodal_keyframes(
            ingested.keyframes,
            max_keyframes=self.max_keyframes,
        )
        if not ingested.transcript and not encoded_keyframes:
            self.last_extractor_used = "local"
            self.last_keyframes_attached = 0
            return self._fallback.extract(ingested, category)
        try:
            payload = self._call_llm(
                ingested,
                category,
                encoded_keyframes=encoded_keyframes,
            )
            steps = self._parse_response(payload, ingested.metadata.video_id)
            if steps:
                self.last_extractor_used = f"llm:{self.provider}"
                self.last_keyframes_attached = len(encoded_keyframes)
                return steps
        except Exception as exc:
            safe_exc = _redact_secret(str(exc), self.api_key)
            ingested.warnings.append(
                f"LLM extractor ({self.provider}) failed ({safe_exc}); fell back to local deterministic extractor."
            )
        self.last_extractor_used = "local"
        self.last_keyframes_attached = 0
        return self._fallback.extract(ingested, category)

    def _build_prompt(
        self,
        ingested: IngestedVideo,
        category: str,
        encoded_keyframes: Sequence[tuple[Keyframe, str, str]] = (),
    ) -> str:
        lines = [
            f"Extract concise, actionable skill steps for category '{category}' from this video.",
            "The video may be a direct tutorial OR a story-format / narrative walkthrough.",
            "Strip storytelling fluff, intros, outros, and anecdotes; distill the actual reusable workflow.",
            "Carefully inspect any attached screen keyframes alongside the transcript to capture on-screen",
            "terminal commands, CLI flags, code snippets, configuration edits, and UI steps shown visually",
            "even when the narrator does not read them verbatim.",
            "",
            "Return ONLY a JSON array of objects with keys:",
            '  "tag": one of "EXECUTE" (runnable CLI/code step), "HAND OFF" (manual UI click, login, credential, or human approval), "DECIDE" (architecture tradeoff or option choice)',
            '  "summary": short imperative summary of the action or decision',
            '  "timestamp_sec": number (exact start seconds from transcript or matching keyframe)',
            '  "commands": array of exact shell command strings (only for EXECUTE steps; empty array otherwise)',
            "",
            f"Video: {ingested.metadata.title} ({ingested.metadata.video_id})",
        ]

        if encoded_keyframes:
            lines.append("")
            lines.append(
                f"Attached Keyframes ({len(encoded_keyframes)} frame(s), in exact order of attached images):"
            )
            for idx, (kf, mime_type, _) in enumerate(encoded_keyframes, start=1):
                note = f" — {kf.note}" if kf.note else ""
                lines.append(
                    f"  Frame {idx}: [{format_timestamp(kf.timestamp_sec)}] ({kf.timestamp_sec:.1f}s){note} ({mime_type})"
                )

        lines.append("")
        lines.append("Transcript:")
        if ingested.transcript:
            for seg in ingested.transcript[:160]:
                lines.append(f"[{format_timestamp(seg.start_sec)}] ({seg.start_sec:.1f}s) {seg.text}")
        else:
            lines.append("(No spoken transcript available; extract actionable steps from the attached keyframes.)")
        return "\n".join(lines)

    def _build_gemini_payload(
        self,
        prompt: str,
        encoded_keyframes: Sequence[tuple[Keyframe, str, str]],
    ) -> dict[str, Any]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for _kf, mime_type, b64_data in encoded_keyframes:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime_type,
                        "data": b64_data,
                    }
                }
            )
        return {
            "contents": [{"parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"},
        }

    def _build_openai_payload(
        self,
        prompt: str,
        encoded_keyframes: Sequence[tuple[Keyframe, str, str]],
    ) -> dict[str, Any]:
        if encoded_keyframes:
            user_content: Any = [{"type": "text", "text": prompt}]
            for _kf, mime_type, b64_data in encoded_keyframes:
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime_type};base64,{b64_data}",
                        },
                    }
                )
        else:
            user_content = prompt

        return {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You convert technical and narrative walkthrough videos (timestamped transcripts "
                        "and screen keyframes) into strict JSON arrays of actionable skill steps."
                    ),
                },
                {"role": "user", "content": user_content},
            ],
        }

    def _call_llm(
        self,
        ingested: IngestedVideo,
        category: str,
        *,
        encoded_keyframes: Sequence[tuple[Keyframe, str, str]] | None = None,
    ) -> str:
        if encoded_keyframes is None:
            encoded_keyframes = _load_multimodal_keyframes(
                ingested.keyframes,
                max_keyframes=self.max_keyframes,
            )
        prompt = self._build_prompt(ingested, category, encoded_keyframes=encoded_keyframes)

        if self.provider == "gemini":
            url = f"{self.base_url}/models/{self.model}:generateContent"
            payload = self._build_gemini_payload(prompt, encoded_keyframes)
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"]

        url = f"{self.base_url}/chat/completions"
        payload = self._build_openai_payload(prompt, encoded_keyframes)
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]

    @staticmethod
    def _parse_response(raw_text: str, video_id: str) -> list[SkillStep]:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        items: Any = json.loads(cleaned)
        if isinstance(items, dict) and "steps" in items:
            items = items["steps"]
        if not isinstance(items, list):
            return []
        steps: list[SkillStep] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            tag = str(item.get("tag", "HAND OFF")).upper().strip()
            if tag not in VALID_STEP_TAGS:
                tag = "HAND OFF"
            summary = str(item.get("summary", "")).strip()
            if not summary:
                continue
            ts = float(item.get("timestamp_sec", 0.0))
            cmds = [str(c).strip() for c in (item.get("commands") or []) if str(c).strip()]
            steps.append(
                SkillStep(
                    tag=tag,
                    summary=summary,
                    sources=[format_provenance(video_id, ts)],
                    status="unverified",
                    commands=cmds if tag == "EXECUTE" else [],
                )
            )
        return steps


def get_extractor(
    use_llm: bool = True,
    api_key: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    max_keyframes: int | None = None,
) -> BaseExtractor:
    """Return LLMExtractor when per-request overrides or API key env vars are set; else LocalStructuredExtractor.

    Explicit per-request overrides take precedence over environment variables without mutating `os.environ`.
    """
    if not use_llm:
        return LocalStructuredExtractor()

    resolved_max_kf = DEFAULT_MAX_KEYFRAMES if max_keyframes is None else max(0, int(max_keyframes))
    req_key = (api_key or "").strip()
    req_provider = (provider or "").strip().lower() or None
    req_model = (model or "").strip() or None
    req_base_url = (base_url or "").strip() or None

    # 1. Explicit per-request BYOK override takes top precedence (never mutates os.environ)
    if req_key:
        resolved_provider = req_provider or (
            "openai"
            if req_base_url
            else (os.environ.get("SKILL_BASE_LLM_PROVIDER", "openai").strip().lower() or "openai")
        )
        return LLMExtractor(
            req_key,
            provider=resolved_provider,
            model=req_model,
            base_url=req_base_url,
            max_keyframes=resolved_max_kf,
        )

    # 2. Environment-configured LLM fallback (explicit provider/model/base_url still override env)
    sb_key = os.environ.get("SKILL_BASE_LLM_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    env_model = req_model or (os.environ.get("SKILL_BASE_LLM_MODEL", "").strip() or None)
    env_base_url = req_base_url or (os.environ.get("SKILL_BASE_LLM_BASE_URL", "").strip() or None)

    if sb_key:
        env_provider = req_provider or (
            os.environ.get("SKILL_BASE_LLM_PROVIDER", "openai").strip().lower() or "openai"
        )
        return LLMExtractor(
            sb_key,
            provider=env_provider,
            model=env_model,
            base_url=env_base_url,
            max_keyframes=resolved_max_kf,
        )
    if openai_key:
        return LLMExtractor(
            openai_key,
            provider=req_provider or "openai",
            model=env_model,
            base_url=env_base_url,
            max_keyframes=resolved_max_kf,
        )
    if gemini_key:
        return LLMExtractor(
            gemini_key,
            provider=req_provider or "gemini",
            model=env_model,
            base_url=env_base_url,
            max_keyframes=resolved_max_kf,
        )

    return LocalStructuredExtractor()
