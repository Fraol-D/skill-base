"""Phase 2: Structured step extractors (deterministic local + pluggable LLM)."""

from __future__ import annotations

import abc
import json
import os
import re
import urllib.request
from typing import Any

from skill_base.models import IngestedVideo, SkillStep, TranscriptSegment, VALID_STEP_TAGS
from skill_base.utils import format_provenance, format_timestamp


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

    @abc.abstractmethod
    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
        """Return ordered SkillStep items with tags, provenance, and unverified status."""


class LocalStructuredExtractor(BaseExtractor):
    """Deterministic zero-API-key extractor converting transcript + keyframes into tagged steps."""

    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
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
    """Pluggable LLM-backed extractor; activates only when an API key env var is set.

    Falls back cleanly to LocalStructuredExtractor if the remote request fails.
    """

    def __init__(
        self,
        api_key: str,
        provider: str = "openai",
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.provider = provider
        self.model = model or (
            "gemini-2.0-flash" if provider == "gemini" else "gpt-4o-mini"
        )
        self.base_url = base_url or (
            "https://generativelanguage.googleapis.com/v1beta"
            if provider == "gemini"
            else "https://api.openai.com/v1"
        )
        self.timeout = timeout
        self._fallback = LocalStructuredExtractor()

    def extract(self, ingested: IngestedVideo, category: str) -> list[SkillStep]:
        if not ingested.transcript:
            return self._fallback.extract(ingested, category)
        try:
            payload = self._call_llm(ingested, category)
            steps = self._parse_response(payload, ingested.metadata.video_id)
            if steps:
                return steps
        except Exception as exc:
            ingested.warnings.append(
                f"LLM extractor ({self.provider}) failed ({exc}); fell back to local deterministic extractor."
            )
        return self._fallback.extract(ingested, category)

    def _build_prompt(self, ingested: IngestedVideo, category: str) -> str:
        lines = [
            f"Extract concise, actionable skill steps for category '{category}' from this video transcript.",
            "Return ONLY a JSON array of objects with keys:",
            '  "tag": one of "EXECUTE", "HAND OFF", "DECIDE"',
            '  "summary": short imperative summary',
            '  "timestamp_sec": number (exact start seconds from transcript)',
            '  "commands": array of shell command strings (only for EXECUTE steps)',
            "",
            f"Video: {ingested.metadata.title} ({ingested.metadata.video_id})",
            "Transcript:",
        ]
        for seg in ingested.transcript[:120]:
            lines.append(f"[{format_timestamp(seg.start_sec)}] ({seg.start_sec:.1f}s) {seg.text}")
        return "\n".join(lines)

    def _call_llm(self, ingested: IngestedVideo, category: str) -> str:
        prompt = self._build_prompt(ingested, category)
        if self.provider == "gemini":
            url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
            body = json.dumps(
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"]

        url = f"{self.base_url.rstrip('/')}/chat/completions"
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0.1,
                "messages": [
                    {
                        "role": "system",
                        "content": "You convert technical video transcripts into strict JSON skill steps.",
                    },
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")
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


def get_extractor(use_llm: bool = True) -> BaseExtractor:
    """Return LLMExtractor only when an API key env var is set; otherwise LocalStructuredExtractor."""
    if use_llm:
        sb_key = os.environ.get("SKILL_BASE_LLM_API_KEY", "").strip()
        openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        model = os.environ.get("SKILL_BASE_LLM_MODEL", "").strip() or None
        base_url = os.environ.get("SKILL_BASE_LLM_BASE_URL", "").strip() or None

        if sb_key:
            provider = os.environ.get("SKILL_BASE_LLM_PROVIDER", "openai").strip().lower()
            return LLMExtractor(sb_key, provider=provider, model=model, base_url=base_url)
        if openai_key:
            return LLMExtractor(openai_key, provider="openai", model=model, base_url=base_url)
        if gemini_key:
            return LLMExtractor(gemini_key, provider="gemini", model=model, base_url=base_url)

    return LocalStructuredExtractor()
