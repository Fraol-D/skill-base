"""Phase 1: Video Ingestion Pipeline.

Supports:
- YouTube URLs / video IDs (metadata via yt-dlp or pure-Python oEmbed/watch-page fallback,
  transcripts via yt-dlp or pure-Python timedtext captions fallback)
- Local offline fixtures (--local-video, --transcript-file supporting JSON/VTT/SRT/timestamped txt)
- Keyframe extraction using ffmpeg scene-change + interval fallback with exact timestamps
- Graceful degradation with clear diagnostics when tools or network are unavailable
"""

from __future__ import annotations

import html
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Sequence

from skill_base.models import IngestedVideo, Keyframe, TranscriptSegment, VideoMetadata
from skill_base.utils import parse_timestamp, slugify, utc_now_iso

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_SHOWINFO_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
_VTT_TIME_RE = re.compile(
    r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})"
)
_TS_LINE_RE = re.compile(
    r"^\s*[\[\(]?(?P<ts>(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?)[\]\)]?\s*(?:[-–—:]\s*)?(?P<text>.+)$"
)


def extract_video_id(source: str) -> tuple[str, bool]:
    """Extract a YouTube video ID if source is a YouTube URL/ID, else return a local slug ID.

    Returns (video_id, is_youtube).
    """
    src = source.strip()
    if _YT_ID_RE.match(src) and not Path(src).exists():
        return src, True

    parsed = urllib.parse.urlparse(src)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"}:
        qs = urllib.parse.parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            vid = qs["v"][0].strip()
            if _YT_ID_RE.match(vid):
                return vid, True
        path_parts = [p for p in parsed.path.split("/") if p]
        if len(path_parts) >= 2 and path_parts[0] in {"shorts", "embed", "live", "v"}:
            vid = path_parts[1].strip()
            if _YT_ID_RE.match(vid):
                return vid, True
    elif host == "youtu.be":
        path_parts = [p for p in parsed.path.split("/") if p]
        if path_parts and _YT_ID_RE.match(path_parts[0]):
            return path_parts[0], True

    # Non-YouTube source (local path or identifier)
    p = Path(src)
    stem = p.stem if p.suffix else src
    return slugify(stem, max_length=32), False


def canonical_youtube_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _http_get_text(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def _extract_balanced_json(text: str, marker: str) -> dict[str, Any] | None:
    """Extract a JSON object starting after `marker` by brace balancing."""
    idx = text.find(marker)
    if idx < 0:
        return None
    start = text.find("{", idx + len(marker))
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        return None
    return None


_VIDEO_EXTENSIONS = (".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi")
_SUBTITLE_EXTENSIONS = (".json3", ".vtt", ".srt", ".srv3", ".xml", ".json")


def resolve_yt_dlp_command(
    yt_dlp_bin: str | Sequence[str] | None = None,
) -> list[str] | None:
    """Resolve a runnable yt-dlp command prefix.

    Resolution order when `yt_dlp_bin` is None:
    1. `yt-dlp` executable on PATH
    2. `[sys.executable, "-m", "yt_dlp"]` if the `yt_dlp` module is importable
    3. `["py", "-3.13", "-m", "yt_dlp"]` if the Windows Python launcher can run it

    Passing an explicit empty string `""` (or empty sequence) disables yt-dlp.
    """
    if yt_dlp_bin is not None:
        if isinstance(yt_dlp_bin, str):
            cleaned = yt_dlp_bin.strip()
            return [cleaned] if cleaned else None
        cmd = [str(part).strip() for part in yt_dlp_bin if str(part).strip()]
        return cmd or None

    on_path = shutil.which("yt-dlp")
    if on_path:
        return [on_path]

    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]

    if shutil.which("py"):
        try:
            probe = subprocess.run(
                ["py", "-3.13", "-m", "yt_dlp", "--version"],
                capture_output=True,
                text=True,
                timeout=5.0,
            )
            if probe.returncode == 0:
                return ["py", "-3.13", "-m", "yt_dlp"]
        except Exception:
            pass

    return None


def _pick_english_lang(tracks_map: dict[str, Any]) -> str | None:
    """Pick the best English language key from a yt-dlp subtitles/automatic_captions dict."""
    keys = [str(k) for k in tracks_map.keys() if str(k).lower() != "live_chat"]
    if not keys:
        return None
    lower_to_orig = {k.lower(): k for k in keys}
    for preferred in ("en", "en-orig", "en-us", "en-gb"):
        if preferred in lower_to_orig:
            return lower_to_orig[preferred]
    for k in sorted(keys):
        low = k.lower()
        if low.startswith("en-") or low.startswith("en_"):
            return k
    return None


def _select_yt_dlp_subtitle_target(info: dict[str, Any]) -> tuple[bool, str, bool] | None:
    """Select (is_auto, lang_code, is_english) from yt-dlp info JSON.

    Prefers manual English captions, then automatic English captions, then any
    available manual/automatic track.
    """
    manual = info.get("subtitles") if isinstance(info.get("subtitles"), dict) else {}
    auto = (
        info.get("automatic_captions")
        if isinstance(info.get("automatic_captions"), dict)
        else {}
    )

    en_manual = _pick_english_lang(manual)
    if en_manual:
        return False, en_manual, True

    en_auto = _pick_english_lang(auto)
    if en_auto:
        return True, en_auto, True

    for is_auto, mapping in ((False, manual), (True, auto)):
        for k in sorted(str(key) for key in mapping.keys()):
            if k.lower() != "live_chat":
                return is_auto, k, False

    return None


def _find_downloaded_subtitle(sub_dir: Path, video_id: str) -> Path | None:
    candidates = [
        p
        for p in sorted(sub_dir.glob(f"{video_id}*"))
        if p.is_file() and p.suffix.lower() in _SUBTITLE_EXTENSIONS
    ]
    if not candidates:
        candidates = [
            p
            for p in sorted(sub_dir.iterdir())
            if p.is_file() and p.suffix.lower() in _SUBTITLE_EXTENSIONS
        ]
    if not candidates:
        return None
    rank = {ext: idx for idx, ext in enumerate(_SUBTITLE_EXTENSIONS)}
    candidates.sort(key=lambda p: (rank.get(p.suffix.lower(), 99), p.name))
    return candidates[0]


def fetch_youtube_metadata_and_captions(
    video_id: str,
    timeout: float = 30.0,
    yt_dlp_bin: str | Sequence[str] | None = None,
) -> tuple[dict[str, Any], list[TranscriptSegment], list[str]]:
    """Fetch metadata and transcript for a YouTube video ID.

    Strategy:
    1. If `yt-dlp` is available (on PATH, `sys.executable -m yt_dlp`, or `py -3.13 -m yt_dlp`),
       fetch metadata via `--dump-single-json --skip-download` and download preferred English
       captions (manual first, then auto, then clean fallback).
    2. Pure-Python fallback: YouTube oEmbed + watch page `ytInitialPlayerResponse` + timedtext captions.
    3. Degrade gracefully with diagnostic warnings if offline or captions unavailable.
    """
    warnings: list[str] = []
    meta: dict[str, Any] = {}
    segments: list[TranscriptSegment] = []
    url = canonical_youtube_url(video_id)

    yt_dlp_cmd = resolve_yt_dlp_command(yt_dlp_bin)

    # 1. Try yt-dlp if available
    if yt_dlp_cmd:
        try:
            proc = subprocess.run(
                [
                    *yt_dlp_cmd,
                    "--dump-single-json",
                    "--skip-download",
                    "--no-playlist",
                    "--no-warnings",
                    url,
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            info: dict[str, Any] = {}
            if proc.returncode == 0 and proc.stdout.strip():
                info = json.loads(proc.stdout)
                upload_date = str(info.get("upload_date") or "")
                if len(upload_date) == 8 and upload_date.isdigit():
                    upload_date = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
                meta = {
                    "title": info.get("title") or "",
                    "channel": info.get("channel") or info.get("uploader") or "",
                    "published_at": upload_date,
                    "duration_sec": info.get("duration"),
                }
            else:
                err_tail = (proc.stderr or "").strip().splitlines()
                detail = err_tail[-1][:160] if err_tail else f"exit {proc.returncode}"
                warnings.append(
                    f"yt-dlp metadata fetch failed ({detail}); trying pure-Python fallback."
                )

            # Download captions via yt-dlp into an isolated temp directory
            sub_target = _select_yt_dlp_subtitle_target(info) if info else None
            with tempfile.TemporaryDirectory(prefix="skill-base-subs-") as sub_dir:
                sub_dir_path = Path(sub_dir)
                sub_cmd = [
                    *yt_dlp_cmd,
                    "--skip-download",
                    "--no-playlist",
                    "--no-warnings",
                    "--sub-format",
                    "json3/vtt/srt/srv3/best",
                    "-o",
                    str(sub_dir_path / "%(id)s.%(ext)s"),
                ]
                if sub_target is not None:
                    is_auto, lang_code, is_english = sub_target
                    if not is_english:
                        warnings.append(
                            f"English captions unavailable; falling back to '{lang_code}' captions."
                        )
                    sub_cmd.append("--write-auto-subs" if is_auto else "--write-subs")
                    sub_cmd.extend(["--sub-langs", lang_code])
                else:
                    sub_cmd.extend(
                        [
                            "--write-subs",
                            "--write-auto-subs",
                            "--sub-langs",
                            "en,en-orig,en-US,en-GB,-live_chat",
                        ]
                    )
                sub_cmd.append(url)

                sub_proc = subprocess.run(
                    sub_cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                sub_file = _find_downloaded_subtitle(sub_dir_path, video_id)
                if sub_file is not None:
                    segments = parse_transcript_file(sub_file)
                elif sub_proc.returncode != 0:
                    err_tail = (sub_proc.stderr or "").strip().splitlines()
                    detail = err_tail[-1][:160] if err_tail else f"exit {sub_proc.returncode}"
                    warnings.append(f"yt-dlp subtitle fetch failed ({detail}).")
                else:
                    warnings.append("No YouTube captions downloaded via yt-dlp.")
        except Exception as exc:
            warnings.append(
                f"yt-dlp metadata/subtitle fetch failed ({exc}); trying pure-Python fallback."
            )
    else:
        warnings.append(
            "yt-dlp not available (checked PATH, sys.executable -m yt_dlp, py -3.13 -m yt_dlp); "
            "using pure-Python YouTube metadata/caption fallback."
        )

    # 2. Pure-Python fallback: oEmbed + watch page
    if not meta.get("title"):
        try:
            oembed_url = (
                "https://www.youtube.com/oembed?"
                + urllib.parse.urlencode({"url": url, "format": "json"})
            )
            oembed_data = json.loads(_http_get_text(oembed_url, timeout=timeout))
            meta.setdefault("title", oembed_data.get("title") or "")
            meta.setdefault("channel", oembed_data.get("author_name") or "")
        except Exception as exc:
            warnings.append(f"YouTube oEmbed fetch unavailable ({exc}).")

    if not meta.get("published_at") or not segments:
        try:
            watch_html = _http_get_text(url, timeout=timeout)
            player = _extract_balanced_json(watch_html, "var ytInitialPlayerResponse =")
            if player is None:
                player = _extract_balanced_json(watch_html, "ytInitialPlayerResponse =")

            if player:
                video_details = player.get("videoDetails") or {}
                micro = (
                    player.get("microformat", {}).get("playerMicroformatRenderer") or {}
                )
                if not meta.get("title") and video_details.get("title"):
                    meta["title"] = str(video_details["title"])
                if not meta.get("channel") and video_details.get("author"):
                    meta["channel"] = str(video_details["author"])
                if not meta.get("published_at"):
                    pub = micro.get("publishDate") or micro.get("uploadDate") or ""
                    if pub:
                        meta["published_at"] = str(pub)[:10]
                if meta.get("duration_sec") is None and video_details.get("lengthSeconds"):
                    try:
                        meta["duration_sec"] = float(video_details["lengthSeconds"])
                    except (TypeError, ValueError):
                        pass

                # Captions via captionTracks
                if not segments:
                    tracks = (
                        player.get("captions", {})
                        .get("playerCaptionsTracklistRenderer", {})
                        .get("captionTracks")
                        or []
                    )
                    chosen_track = _select_caption_track(tracks)
                    if chosen_track and chosen_track.get("baseUrl"):
                        cap_url = str(chosen_track["baseUrl"])
                        segments = _fetch_timedtext_captions(cap_url, timeout=timeout)
                        if not segments:
                            warnings.append(
                                "YouTube caption track found, but caption payload was empty or blocked."
                            )
                    else:
                        warnings.append("No caption tracks exposed on YouTube watch page.")
            else:
                # Fallback meta tag scraping
                title_m = re.search(r'<meta\s+name="title"\s+content="([^"]+)"', watch_html)
                if title_m and not meta.get("title"):
                    meta["title"] = html.unescape(title_m.group(1))
                date_m = re.search(r'itemprop="datePublished"\s+content="([^"]+)"', watch_html)
                if date_m and not meta.get("published_at"):
                    meta["published_at"] = date_m.group(1)[:10]
                warnings.append("Could not parse ytInitialPlayerResponse from watch page.")
        except Exception as exc:
            warnings.append(f"YouTube watch page / caption fetch unavailable ({exc}).")

    return meta, segments, warnings


def _select_caption_track(tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not tracks:
        return None
    # Prefer English manual captions, then English auto captions, then first available
    for track in tracks:
        lang = str(track.get("languageCode", "")).lower()
        if lang.startswith("en") and track.get("kind") != "asr":
            return track
    for track in tracks:
        lang = str(track.get("languageCode", "")).lower()
        if lang.startswith("en"):
            return track
    return tracks[0]


def _fetch_timedtext_captions(base_url: str, timeout: float = 15.0) -> list[TranscriptSegment]:
    # Try json3 first for structured timestamps
    sep = "&" if "?" in base_url else "?"
    try:
        json3_text = _http_get_text(f"{base_url}{sep}fmt=json3", timeout=timeout)
        if json3_text.strip().startswith("{"):
            segs = parse_transcript_json(json3_text)
            if segs:
                return segs
    except Exception:
        pass

    # Fallback to XML timedtext
    try:
        xml_text = _http_get_text(base_url, timeout=timeout)
        return parse_transcript_xml(xml_text)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Transcript Parsers (JSON / json3 / VTT / SRT / XML / timestamped text)
# ---------------------------------------------------------------------------


def parse_transcript_file(path: str | Path) -> list[TranscriptSegment]:
    """Parse a local transcript file (JSON, VTT, SRT, XML, or timestamped plain text)."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8-sig")
    suffix = file_path.suffix.lower()

    if suffix in {".json", ".json3"}:
        return parse_transcript_json(content)
    if suffix == ".vtt":
        return parse_transcript_vtt_or_srt(content)
    if suffix == ".srt":
        return parse_transcript_vtt_or_srt(content)
    if suffix in {".xml", ".srv3"}:
        return parse_transcript_xml(content)

    # Auto-detect by content
    stripped = content.lstrip()
    if stripped.startswith("{") or (stripped.startswith("[") and not _TS_LINE_RE.match(stripped.splitlines()[0])):
        try:
            return parse_transcript_json(content)
        except json.JSONDecodeError:
            pass
    if stripped.startswith("WEBVTT") or "-->" in content:
        return parse_transcript_vtt_or_srt(content)
    if stripped.startswith("<"):
        return parse_transcript_xml(content)
    return parse_transcript_text(content)


def parse_transcript_json(content: str) -> list[TranscriptSegment]:
    data = json.loads(content)
    segments: list[TranscriptSegment] = []

    # YouTube json3 format: {"events": [{"tStartMs": ..., "dDurationMs": ..., "segs": [{"utf8": ...}]}]}
    if isinstance(data, dict) and "events" in data:
        for ev in data.get("events", []):
            segs = ev.get("segs")
            if not segs:
                continue
            text = "".join(str(s.get("utf8", "")) for s in segs).replace("\n", " ").strip()
            text = re.sub(r"\s+", " ", text)
            if not text:
                continue
            start_sec = float(ev.get("tStartMs", 0)) / 1000.0
            dur_sec = float(ev.get("dDurationMs", 0)) / 1000.0
            segments.append(TranscriptSegment(start_sec, start_sec + max(dur_sec, 0.0), text))
        return segments

    items: list[Any]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("segments") or data.get("transcript") or data.get("entries") or []
    else:
        items = []

    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text:
            continue
        raw_start = item.get("start", item.get("start_sec", item.get("timestamp", 0)))
        start_sec = parse_timestamp(str(raw_start)) if isinstance(raw_start, str) else float(raw_start)
        if "end" in item or "end_sec" in item:
            raw_end = item.get("end", item.get("end_sec", start_sec))
            end_sec = parse_timestamp(str(raw_end)) if isinstance(raw_end, str) else float(raw_end)
        else:
            dur = float(item.get("duration", item.get("dur", 5.0)))
            end_sec = start_sec + max(dur, 0.0)
        segments.append(TranscriptSegment(start_sec, max(end_sec, start_sec), text))

    return segments


def parse_transcript_xml(content: str) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return segments
    for elem in root.iter():
        if elem.tag.endswith("text") or elem.tag.endswith("p"):
            raw_text = "".join(elem.itertext())
            text = re.sub(r"\s+", " ", html.unescape(raw_text)).strip()
            if not text:
                continue
            if "start" in elem.attrib:
                start_sec = float(elem.attrib.get("start", "0"))
                dur_sec = float(elem.attrib.get("dur", "3"))
            elif "t" in elem.attrib:
                start_sec = float(elem.attrib.get("t", "0")) / 1000.0
                dur_sec = float(elem.attrib.get("d", "3000")) / 1000.0
            else:
                continue
            segments.append(TranscriptSegment(start_sec, start_sec + max(dur_sec, 0.0), text))
    return segments


def parse_transcript_vtt_or_srt(content: str) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    lines = content.splitlines()
    prev_last_line = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        m = _VTT_TIME_RE.search(line)
        if not m:
            i += 1
            continue
        start_sec = parse_timestamp(m.group("start"))
        end_sec = parse_timestamp(m.group("end"))
        i += 1
        text_lines: list[str] = []
        while i < len(lines) and lines[i].strip() != "":
            # Strip HTML/VTT tags like <c> or <00:01:02.000>
            cleaned = re.sub(r"<[^>]+>", "", lines[i]).strip()
            if cleaned:
                text_lines.append(html.unescape(cleaned))
            i += 1
        # Deduplicate rolling YouTube auto-caption lines where line 0 repeats the previous cue's tail
        if len(text_lines) >= 2 and prev_last_line and text_lines[0] == prev_last_line:
            effective_lines = text_lines[1:]
        else:
            effective_lines = text_lines
        if text_lines:
            prev_last_line = text_lines[-1]
        text = re.sub(r"\s+", " ", " ".join(effective_lines)).strip()
        if text:
            # Avoid duplicate consecutive auto-caption lines
            if not segments or segments[-1].text != text:
                segments.append(TranscriptSegment(start_sec, max(end_sec, start_sec), text))
        i += 1
    return segments


def parse_transcript_text(content: str) -> list[TranscriptSegment]:
    """Parse timestamped text lines like '[00:15] Run docker build' or plain lines."""
    segments: list[TranscriptSegment] = []
    fallback_time = 0.0
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _TS_LINE_RE.match(line)
        if m:
            start_sec = parse_timestamp(m.group("ts"))
            text = m.group("text").strip()
            if text:
                segments.append(TranscriptSegment(start_sec, start_sec + 5.0, text))
                fallback_time = start_sec + 5.0
        else:
            segments.append(TranscriptSegment(fallback_time, fallback_time + 5.0, line))
            fallback_time += 5.0
    return segments


# ---------------------------------------------------------------------------
# Keyframe Extraction via ffmpeg
# ---------------------------------------------------------------------------


def extract_keyframes(
    video_path: str | Path,
    output_dir: str | Path,
    scene_threshold: float = 0.3,
    fallback_interval_sec: float = 5.0,
    max_frames: int = 20,
    ffmpeg_bin: str | None = None,
    timeout: float = 60.0,
) -> tuple[list[Keyframe], list[str]]:
    """Extract keyframes with exact timestamps using ffmpeg.

    First attempts scene-change detection (`gt(scene, threshold)+eq(n,0)`).
    If fewer than 2 frames are detected, falls back to fixed-interval sampling.
    Degrades gracefully if ffmpeg is not installed or video_path does not exist.
    """
    warnings: list[str] = []
    vpath = Path(video_path)
    if not vpath.exists():
        warnings.append(f"Video file not found for keyframe extraction: {vpath}")
        return [], warnings

    resolved_ffmpeg = ffmpeg_bin if ffmpeg_bin is not None else shutil.which("ffmpeg")
    if not resolved_ffmpeg:
        warnings.append("ffmpeg not found on PATH; skipping keyframe extraction.")
        return [], warnings

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    def _run_extract(vf_expr: str, prefix: str) -> tuple[list[Keyframe], str]:
        pattern = str(out_dir / f"{prefix}_%03d.jpg")
        cmd = [
            resolved_ffmpeg,
            "-hide_banner",
            "-loglevel",
            "info",
            "-y",
            "-i",
            str(vpath),
            "-vf",
            f"{vf_expr},showinfo",
            "-vsync",
            "vfr",
            "-frames:v",
            str(max_frames),
            pattern,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        pts_list = [float(m.group(1)) for m in _SHOWINFO_PTS_RE.finditer(proc.stderr)]
        files = sorted(out_dir.glob(f"{prefix}_*.jpg"))
        frames: list[Keyframe] = []
        for idx, fpath in enumerate(files):
            ts = pts_list[idx] if idx < len(pts_list) else float(idx) * fallback_interval_sec
            frames.append(
                Keyframe(
                    timestamp_sec=round(ts, 2),
                    path=str(fpath),
                    frame_index=idx + 1,
                    note="scene-change" if prefix == "scene" else "interval",
                )
            )
        return frames, proc.stderr

    try:
        scene_filter = f"select='gt(scene,{scene_threshold})+eq(n,0)'"
        frames, _ = _run_extract(scene_filter, "scene")
        if len(frames) >= 2:
            return frames, warnings

        # Fallback to interval extraction for short/static videos
        for old in out_dir.glob("scene_*.jpg"):
            old.unlink(missing_ok=True)
        fps_expr = f"fps=1/{max(0.5, fallback_interval_sec)}"
        interval_frames, err = _run_extract(fps_expr, "interval")
        if interval_frames:
            warnings.append(
                f"Scene-change detection found {len(frames)} frame(s); used interval sampling ({len(interval_frames)} frame(s))."
            )
            return interval_frames, warnings
        if frames:
            return frames, warnings
        warnings.append(f"ffmpeg extracted 0 keyframes (stderr tail: {err[-200:].strip()}).")
        return [], warnings
    except Exception as exc:
        warnings.append(f"ffmpeg keyframe extraction failed ({exc}); continuing without keyframes.")
        return [], warnings


# ---------------------------------------------------------------------------
# YouTube Video Download via yt-dlp (for ffmpeg keyframe extraction)
# ---------------------------------------------------------------------------


def _find_downloaded_video(output_dir: Path, video_id: str) -> Path | None:
    if not output_dir.exists():
        return None
    candidates = [
        p
        for p in sorted(output_dir.glob(f"{video_id}.*"))
        if p.is_file() and p.suffix.lower() in _VIDEO_EXTENSIONS
    ]
    if not candidates:
        candidates = [
            p
            for p in sorted(output_dir.iterdir())
            if p.is_file() and p.suffix.lower() in _VIDEO_EXTENSIONS
        ]
    if not candidates:
        return None
    rank = {ext: idx for idx, ext in enumerate(_VIDEO_EXTENSIONS)}
    candidates.sort(key=lambda p: (rank.get(p.suffix.lower(), 99), p.name))
    return candidates[0]


def download_youtube_video(
    video_id: str,
    output_dir: str | Path,
    *,
    yt_dlp_bin: str | Sequence[str] | None = None,
    timeout: float = 180.0,
) -> tuple[Path | None, list[str]]:
    """Download a YouTube video using yt-dlp into `output_dir` for keyframe extraction."""
    warnings: list[str] = []
    yt_dlp_cmd = resolve_yt_dlp_command(yt_dlp_bin)
    if not yt_dlp_cmd:
        warnings.append(
            "yt-dlp not available; skipping YouTube video download and keyframe extraction."
        )
        return None, warnings

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    url = canonical_youtube_url(video_id)
    cmd = [
        *yt_dlp_cmd,
        "--no-playlist",
        "--no-warnings",
        "-f",
        "b[height<=480][ext=mp4]/b[height<=720][ext=mp4]/bv*[height<=480][ext=mp4]/b[height<=720]/bv*[height<=720]/b/best",
        "-o",
        str(out_dir / "%(id)s.%(ext)s"),
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        warnings.append(
            f"yt-dlp video download failed ({exc}); continuing without keyframes."
        )
        return None, warnings

    downloaded = _find_downloaded_video(out_dir, video_id)
    if proc.returncode != 0 or downloaded is None:
        err_tail = (proc.stderr or "").strip().splitlines()
        detail = err_tail[-1][:160] if err_tail else f"exit {proc.returncode}"
        warnings.append(
            f"yt-dlp video download failed ({detail}); continuing without keyframes."
        )
        return None, warnings

    return downloaded, warnings


# ---------------------------------------------------------------------------
# Main Ingestion Orchestrator
# ---------------------------------------------------------------------------


def ingest_video(
    source: str,
    *,
    local_video: str | Path | None = None,
    transcript_file: str | Path | None = None,
    title: str | None = None,
    published_at: str | None = None,
    keyframes_dir: str | Path | None = None,
    ffmpeg_bin: str | None = None,
    yt_dlp_bin: str | Sequence[str] | None = None,
    network_timeout: float = 30.0,
    download_timeout: float = 180.0,
    keep_video: bool = False,
    video_download_dir: str | Path | None = None,
) -> IngestedVideo:
    """Ingest a YouTube URL/ID or local video/transcript fixture into an IngestedVideo.

    When `source` is a YouTube URL/ID and no `--local-video` is supplied, downloads the video
    via `yt-dlp` for `ffmpeg` keyframe extraction and deletes the temporary downloaded video
    automatically in a `try`/`finally` block unless `keep_video=True`. User-supplied local
    videos are never deleted.
    """
    warnings: list[str] = []
    video_id, is_yt = extract_video_id(source)
    url = canonical_youtube_url(video_id) if is_yt else str(source)

    fetched_meta: dict[str, Any] = {}
    transcript: list[TranscriptSegment] = []

    # 1. Local transcript takes precedence if explicitly supplied
    if transcript_file is not None:
        tpath = Path(transcript_file)
        if tpath.exists():
            transcript = parse_transcript_file(tpath)
            if not transcript:
                warnings.append(f"Transcript file parsed 0 segments: {tpath}")
        else:
            warnings.append(f"Transcript file not found: {tpath}")

    # 2. Fetch remote metadata / captions when source is YouTube and we still need them
    need_remote_meta = is_yt and (not title or not published_at)
    need_remote_transcript = is_yt and not transcript
    if need_remote_meta or need_remote_transcript:
        rmeta, rsegs, rwarns = fetch_youtube_metadata_and_captions(
            video_id,
            timeout=network_timeout,
            yt_dlp_bin=yt_dlp_bin,
        )
        fetched_meta = rmeta
        warnings.extend(rwarns)
        if need_remote_transcript and rsegs:
            transcript = rsegs

    # 3. Resolve video file (user-supplied local file OR downloaded via yt-dlp) & extract keyframes
    resolved_video: Path | None = None
    downloaded_video_path: Path | None = None
    downloaded_temp_dir: Path | None = None
    temp_video_deleted = False
    keyframes: list[Keyframe] = []

    try:
        if local_video is not None:
            candidate = Path(local_video)
            if candidate.exists():
                resolved_video = candidate
            else:
                warnings.append(f"Local video file not found: {candidate}")
        elif not is_yt and Path(source).is_file():
            resolved_video = Path(source)
        elif is_yt:
            if resolve_yt_dlp_command(yt_dlp_bin) is None:
                warnings.append(
                    "yt-dlp not available; skipping YouTube video download and keyframe extraction."
                )
            else:
                if keep_video:
                    dl_dir = (
                        Path(video_download_dir)
                        if video_download_dir is not None
                        else Path(tempfile.mkdtemp(prefix=f"skill-base-video-{video_id}-"))
                    )
                else:
                    downloaded_temp_dir = Path(tempfile.mkdtemp(prefix=f"skill-base-dl-{video_id}-"))
                    dl_dir = downloaded_temp_dir

                dl_path, dl_warns = download_youtube_video(
                    video_id,
                    dl_dir,
                    yt_dlp_bin=yt_dlp_bin,
                    timeout=download_timeout,
                )
                warnings.extend(dl_warns)
                if dl_path is not None:
                    downloaded_video_path = dl_path
                    resolved_video = dl_path

        # 4. Extract keyframes if video file is available
        if resolved_video is not None:
            kf_out = (
                Path(keyframes_dir)
                if keyframes_dir is not None
                else Path(tempfile.mkdtemp(prefix=f"skill-base-kf-{video_id}-"))
            )
            keyframes, kf_warns = extract_keyframes(
                resolved_video,
                kf_out,
                ffmpeg_bin=ffmpeg_bin,
            )
            warnings.extend(kf_warns)
    finally:
        # Automatically clean up ONLY videos downloaded by this tool, unless keep_video=True
        if not keep_video:
            if downloaded_video_path is not None:
                try:
                    downloaded_video_path.unlink(missing_ok=True)
                    temp_video_deleted = True
                except OSError:
                    pass
            if downloaded_temp_dir is not None and downloaded_temp_dir.exists():
                shutil.rmtree(downloaded_temp_dir, ignore_errors=True)
                if downloaded_video_path is not None:
                    temp_video_deleted = True

    kept_video_path: str | None = None
    final_video_path: str | None = None
    if downloaded_video_path is not None:
        if keep_video:
            kept_video_path = str(downloaded_video_path)
            final_video_path = str(downloaded_video_path)
    elif resolved_video is not None:
        final_video_path = str(resolved_video)

    final_title = (
        title
        or fetched_meta.get("title")
        or (
            resolved_video.stem.replace("_", " ").replace("-", " ").title()
            if resolved_video and downloaded_video_path is None
            else ""
        )
        or f"Video {video_id}"
    )
    final_date = published_at or fetched_meta.get("published_at") or ""

    metadata = VideoMetadata(
        video_id=video_id,
        url=url,
        title=str(final_title).strip(),
        published_at=str(final_date).strip(),
        channel=str(fetched_meta.get("channel") or "").strip(),
        duration_sec=fetched_meta.get("duration_sec"),
        ingested_at=utc_now_iso(),
    )

    return IngestedVideo(
        metadata=metadata,
        transcript=transcript,
        keyframes=keyframes,
        warnings=warnings,
        video_path=final_video_path,
        kept_video_path=kept_video_path,
        temp_video_deleted=temp_video_deleted,
    )
