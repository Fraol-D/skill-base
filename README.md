# skill-base (`v2s`)

Convert educational videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification and multi-video merging.

> **Status**: Cycle 1 prototype core complete (Phases 1–4 + `yt-dlp` caption/video ingestion & auto-cleanup implemented; live YouTube E2E verification pending in a networked shell) — see [PLAN.md](PLAN.md) for the roadmap and [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md) for product strategy and MVP boundaries.

## Architecture

Zero third-party Python runtime dependencies; all modules live under `v2s/`:

| Module | Role |
| --- | --- |
| `v2s/__main__.py`, `v2s/cli.py` | CLI entrypoint implementing `ingest`, `verify`, and `list` |
| `v2s/ingestion.py` | **Phase 1**: YouTube URL/ID parsing, `yt-dlp` metadata/captions/video download with automatic temp video cleanup (`--keep-video` opt-in), pure-Python oEmbed/watch-page fallback, JSON/VTT/SRT/txt local transcripts, and `ffmpeg` keyframe extraction |
| `v2s/extractor.py` | **Phase 2**: Deterministic zero-key `LocalStructuredExtractor` plus optional env-configured `LLMExtractor` (OpenAI-compatible & Gemini) |
| `v2s/skill_io.py` | **Phase 2**: `agentskills.io` `SKILL.md` YAML frontmatter serializer/parser and `references/` (`commands.md`, `keyframes.md`, `transcript-notes.md`) writer |
| `v2s/verifier.py` | **Phase 3**: Blind sandbox verifier reading **only** `SKILL.md`, safety guard for shell commands, isolated temp execution, and `verified`/`partial`/`unverified` badge write-back |
| `v2s/merger.py` | **Phase 4**: Canonical category skill merging (`merge_skill_documents`) that deduplicates identical/overlapping steps while preserving all `[source: <video_id>@MM:SS]` provenance |
| `v2s/models.py`, `v2s/utils.py` | Shared dataclasses, category slugification, timestamp helpers, and provenance formatting |

## CLI Usage

```powershell
# Ingest a YouTube video (auto-deletes the temporary downloaded video after keyframe extraction)
python -m v2s ingest <youtube-url-or-id> --category backend/docker [--library skills] [--keep-video] [--verify]

# Ingest with local offline fixtures (user-supplied --local-video files are never deleted)
python -m v2s ingest <source> --category backend/docker [--library skills] [--local-video path.mp4] [--transcript-file notes.txt] [--title "Title"] [--date YYYY-MM-DD] [--verify]

# Run blind sandbox verification on an existing skill folder or SKILL.md
python -m v2s verify skills/backend-docker [--timeout 15]

# List canonical skills in a library
python -m v2s list [--library skills]
```

### Temporary Video Cleanup Behavior

- When ingesting a YouTube URL/ID without `--local-video`, `v2s` uses `yt-dlp` to download the video into a temporary directory for `ffmpeg` keyframe extraction and **automatically deletes the downloaded video afterward** (including if an error occurs, via `try`/`finally`).
- Pass `--keep-video` to preserve the downloaded YouTube video under `skills/<category-slug>/videos/`.
- User-supplied `--local-video` files are **never deleted**, regardless of whether ingestion succeeds or fails.

### Generated Skill Layout

```text
skills/<category-slug>/
├── SKILL.md                      # YAML frontmatter + thin tagged steps ([EXECUTE]/[HAND OFF]/[DECIDE]) + provenance + badges
└── references/
    ├── commands.md               # Command catalog with provenance & verification status
    ├── keyframes.md              # Extracted keyframes with exact timestamps
    ├── keyframes/<video_id>/     # Extracted keyframe JPG images
    └── transcript-notes.md       # Timestamped transcript excerpts per video source
```

## Dependencies & Optional Configuration

- **Python 3.13+** (tested on Python 3.13; `requires-python >= 3.11`, stdlib-only runtime)
- **`yt-dlp`** (recommended): fetches real YouTube metadata, preferred English captions, and downloads the video for `ffmpeg` keyframe extraction. Resolved automatically from `yt-dlp` on `PATH`, else `python -m yt_dlp` (`sys.executable -m yt_dlp`). Falls back cleanly to pure-Python oEmbed/watch-page fetch when absent.
- **`ffmpeg`** (installed on `PATH`): enables scene-change/interval keyframe extraction from downloaded YouTube videos or `--local-video`; degrades gracefully with a warning if absent.
- **Optional LLM extractor env vars** (not required — defaults to deterministic local extraction):
  - `V2S_LLM_API_KEY` + optional `V2S_LLM_PROVIDER` (`openai` or `gemini`), `V2S_LLM_MODEL`, `V2S_LLM_BASE_URL`
  - Or directly `OPENAI_API_KEY` or `GEMINI_API_KEY`

## Product Direction & Roadmap

- [PLAN.md](PLAN.md) — Current build status and milestone roadmap.
- [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md) — MVP discipline, Lean Web UI/UX, Supabase sharing tiers, commercial thesis, and parked future ideas.

## Running Tests

```powershell
pytest -v
```

You can also run the suite using the standard library runner:

```powershell
python -m unittest discover -s tests -v
```
