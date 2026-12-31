# skill-base (`v2s`)

Convert educational videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification, multi-video merging, a lean local Web UI, minimal Supabase sharing + GitHub packaging fallback, and a lightweight stdio MCP server.

> **Status**: Cycle 1 core + Next Milestone (Lean Web UI, Minimal Supabase Sharing + GitHub Packaging Fallback, Stdio MCP Server) complete — see [PLAN.md](PLAN.md) for the roadmap and [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md) for product strategy and MVP boundaries.

## Architecture

Zero third-party Python runtime dependencies (Python 3.13 stdlib-first); all modules live under `v2s/`:

| Module / File | Role |
| --- | --- |
| `v2s/__main__.py`, `v2s/cli.py` | CLI entrypoint implementing `ingest`, `verify`, `list`, `serve`, `package`, and `mcp` |
| `v2s/ingestion.py` | **Phase 1**: YouTube URL/ID parsing, `yt-dlp` metadata/captions/video download with automatic temp video cleanup (`--keep-video` opt-in), pure-Python oEmbed/watch-page fallback, JSON/VTT/SRT/txt local transcripts, and `ffmpeg` keyframe extraction |
| `v2s/extractor.py` | **Phase 2**: Deterministic zero-key `LocalStructuredExtractor` plus optional env-configured `LLMExtractor` (OpenAI-compatible & Gemini) |
| `v2s/skill_io.py` | **Phase 2**: `agentskills.io` `SKILL.md` YAML frontmatter serializer/parser and `references/` (`commands.md`, `keyframes.md`, `transcript-notes.md`) writer |
| `v2s/verifier.py` | **Phase 3**: Blind sandbox verifier reading **only** `SKILL.md`, safety guard for shell commands, isolated temp execution, and `verified`/`partial`/`unverified` badge write-back |
| `v2s/merger.py` | **Phase 4**: Canonical category skill merging (`merge_skill_documents`) that deduplicates identical/overlapping steps while preserving all `[source: <video_id>@MM:SS]` provenance |
| `v2s/library.py` | Shared library browser, search, visibility metadata (`private`/`public`/`group`), path-safe reference reader, and ingest orchestration |
| `v2s/server.py`, `v2s/web/` | Lean stdlib `ThreadingHTTPServer` + responsive single-page Web UI (`index.html`, `app.css`, `app.js`) |
| `v2s/packager.py` | One-command GitHub packaging fallback (folder or `.zip` bundle with `SKILL.md`, `references/`, `README.md`, `.gitignore`, `LICENSE`, `skill-package.json`) |
| `v2s/mcp_server.py` | Lightweight stdlib JSON-RPC 2.0 MCP server over stdio (`list_skills`, `search_skills`, `get_skill`, `get_skill_reference`) |
| `supabase/schema.sql`, `.env.example` | Optional Supabase free-tier schema (`profiles`, `skills`, `groups`, `group_members`, `group_skills`) with strict Row-Level Security (RLS) |
| `v2s/models.py`, `v2s/utils.py` | Shared dataclasses, category slugification, timestamp helpers, and provenance formatting |

## Quick Start

### 1. Launch the Lean Web UI

```powershell
python -m v2s serve --host 127.0.0.1 --port 8765 --library skills
```

Open `http://127.0.0.1:8765` to:
- Paste a YouTube URL or drag-and-drop a local video / transcript file into a canonical category (with `--verify` and `--keep-video` toggles and live progress).
- Browse, search, and filter canonical skills with distinct `[EXECUTE]`, `[HAND OFF]`, and `[DECIDE]` badges, clickable YouTube timestamp links (`&t=<seconds>s`), and `verified` / `partial` / `unverified` badges.
- One-click **Copy SKILL.md**, **Download SKILL.md**, **Export Folder (.zip)**, and **Package for GitHub (.zip)**.

### 2. CLI Commands

```powershell
# Ingest a YouTube video (auto-deletes the temporary downloaded video after keyframe extraction)
python -m v2s ingest <youtube-url-or-id> --category devops/git [--library skills] [--keep-video] [--verify]

# Ingest with local offline fixtures (user-supplied --local-video files are never deleted)
python -m v2s ingest <source> --category backend/docker [--library skills] [--local-video path.mp4] [--transcript-file notes.txt] [--title "Title"] [--date YYYY-MM-DD] [--verify]

# Run blind sandbox verification on an existing skill folder or SKILL.md
python -m v2s verify skills/backend-docker [--timeout 15]

# List canonical skills in a library
python -m v2s list [--library skills]

# Package a skill for GitHub (directory or .zip bundle)
python -m v2s package devops/git --out dist/devops-git.zip --library skills
python -m v2s package devops/git --out dist/devops-git-repo --library skills
```

### 3. Optional Supabase Free-Tier Sharing (Local Mode by Default)

By default, `v2s serve` runs 100% offline in **Local Mode** (`private` visibility, zero cloud setup). To enable public profiles and invite-only friend groups:

1. Create a free Supabase project and run [`supabase/schema.sql`](supabase/schema.sql) in the Supabase SQL Editor (sets up `profiles`, `skills`, `groups`, `group_members`, `group_skills` with strict `auth.uid()` RLS policies).
2. Copy [`.env.example`](.env.example) to `.env` and fill in `SUPABASE_URL` and `SUPABASE_ANON_KEY`.
3. Restart `python -m v2s serve` and click the top-right status pill to sign in, publish `public` share links, or create/join invite-only `group` hubs.

Prefer zero cloud setup? Use the one-click **Package for GitHub** button in the Web UI or `python -m v2s package <skill-or-category> --out <dir-or-zip>`.

### 4. Lightweight Stdio MCP Server (Claude Code / Cursor)

Start manually:

```powershell
python -m v2s mcp --library skills
```

Exposed MCP tools: `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` (strict path-traversal protection).

Ready-to-paste config for **Claude Code** (`.mcp.json`) or **Cursor** (`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "skill-base": {
      "command": "python",
      "args": ["-m", "v2s", "mcp", "--library", "C:/Users/fraol/Desktop/skill-base/skills"],
      "cwd": "C:/Users/fraol/Desktop/skill-base"
    }
  }
}
```

### Temporary Video Cleanup Behavior

- When ingesting a YouTube URL/ID without `--local-video`, `v2s` downloads the video via `yt-dlp` into a temp directory for `ffmpeg` keyframe extraction and **automatically deletes it afterward** (including on errors, via `try`/`finally`).
- Pass `--keep-video` to preserve the downloaded YouTube video under `skills/<category-slug>/videos/`.
- User-supplied `--local-video` files are **never deleted**.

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

- **Python 3.13+** (tested on Python 3.13.1; `requires-python >= 3.11`, stdlib-only runtime)
- **`yt-dlp`** (recommended): fetches real YouTube metadata, preferred English captions, and downloads video for `ffmpeg` keyframe extraction. Falls back cleanly to pure-Python oEmbed/watch-page fetch when absent.
- **`ffmpeg`** (on `PATH`): enables scene-change/interval keyframe extraction; degrades gracefully if absent.
- **Optional LLM extractor env vars** (defaults to deterministic local extraction): `V2S_LLM_API_KEY` (with optional `V2S_LLM_PROVIDER`, `V2S_LLM_MODEL`, `V2S_LLM_BASE_URL`), `OPENAI_API_KEY`, or `GEMINI_API_KEY`.
- **Optional Supabase sharing env vars**: `SUPABASE_URL`, `SUPABASE_ANON_KEY`.

## Running Tests

```powershell
pytest -v
```
