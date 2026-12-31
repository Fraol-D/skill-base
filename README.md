# skill-base

Convert educational videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification, multi-video merging, a lean local Web UI, minimal Supabase sharing + GitHub packaging fallback, quality-filtering guardrails, and a lightweight stdio MCP server.

> **Tracking & Docs:**
> - **Primary Live Tracker (Notion):** [skill-base — Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204)
> - **Repo Status Backup:** [STATUS.md](STATUS.md)
> - **Build Plan & Roadmap:** [docs/PLAN.md](docs/PLAN.md)
> - **Product Decisions & Guardrails:** [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md)

## Architecture

Zero third-party Python runtime dependencies (Python 3.13 stdlib-first); all modules live under `skill_base/`:

| Module / File | Role |
| --- | --- |
| `skill_base/__main__.py`, `skill_base/cli.py` | CLI entrypoint implementing `ingest`, `verify`, `list`, `serve`, `package`, and `mcp` |
| `skill_base/ingestion.py` | **Phase 1**: YouTube URL/ID parsing, `yt-dlp` metadata/captions/video download with automatic temp video cleanup (`--keep-video` opt-in), pure-Python oEmbed/watch-page fallback, JSON/VTT/SRT/txt local transcripts, and `ffmpeg` keyframe extraction |
| `skill_base/extractor.py` | **Phase 2**: Deterministic zero-key `LocalStructuredExtractor` plus multimodal `LLMExtractor` (Gemini `inline_data` & OpenAI-compatible `image_url`, evenly sampling up to 12 keyframes, story-format + on-screen command prompt, per-request BYOK overrides, and graceful local fallback) |
| `skill_base/skill_io.py` | **Phase 2**: `agentskills.io` `SKILL.md` YAML frontmatter serializer/parser and `references/` (`commands.md`, `keyframes.md`, `transcript-notes.md`) writer |
| `skill_base/verifier.py` | **Phase 3**: Blind sandbox verifier reading **only** `SKILL.md`, safety guard for shell commands, isolated temp execution, and `verified`/`partial`/`unverified` badge write-back |
| `skill_base/merger.py` | **Phase 4**: Canonical category skill merging (`merge_skill_documents`) that deduplicates identical/overlapping steps while preserving all `[source: <video_id>@MM:SS]` provenance |
| `skill_base/guardrails.py` | All 4 MVP public quality-filtering guardrails: private-by-default & verification-first ranking, deterministic YMYL (medical/legal/financial) guardrail, pre-publish quality & duplicate gate, and moderation report payload validation |
| `skill_base/library.py` | Shared library browser, search, visibility + pre-publish enforcement (`private`/`public`/`group`), local moderation report logging, path-safe reference reader, and ingest orchestration |
| `skill_base/server.py`, `skill_base/web/` | Lean stdlib `ThreadingHTTPServer` + responsive single-page Web UI (`index.html`, `app.css`, `app.js`, `vercel.json`) with `/healthz`, configurable CORS, per-request BYOK headers (`X-LLM-API-Key`, `X-LLM-Provider`, `X-LLM-Model`, `X-LLM-Base-Url`) + browser-only `localStorage` BYOK Settings modal, Public Discovery ranking, `Curator Verified` badges, YMYL non-advice banners, and Report/Flag modal |
| `Dockerfile`, `.dockerignore` | Render-ready Docker image bundling Python 3.13, `yt-dlp`, and `ffmpeg` for hosted API execution |
| `skill_base/packager.py` | One-command GitHub packaging fallback (folder or `.zip` bundle with `SKILL.md`, `references/`, `README.md`, `.gitignore`, `LICENSE`, `skill-package.json`) |
| `skill_base/mcp_server.py` | Lightweight stdlib JSON-RPC 2.0 MCP server over stdio (`list_skills`, `search_skills`, `get_skill`, `get_skill_reference`, `extract_video_bundle`, `save_canonical_skill` with strict path-traversal protection) |
| `supabase/schema.sql`, `.env.example` | Complete idempotent Supabase free-tier schema (`profiles`, `skills` with `curator_verified` & `ymyl_flagged` + curator trigger/RLS guard, `groups`, `group_members`, `group_skills`, `skill_reports`) with strict Row-Level Security (RLS) |
| `skill_base/models.py`, `skill_base/utils.py` | Shared dataclasses, category slugification, timestamp helpers, and provenance formatting |

## Quick Start

### 1. Launch the Lean Web UI

```powershell
python -m skill_base serve --host 127.0.0.1 --port 8765 --library skills
```

Open `http://127.0.0.1:8765` to:
- Paste a YouTube URL or drag-and-drop a local video / transcript file into a canonical category (with `--verify` and `--keep-video` toggles and live progress).
- Optionally open **AI Extractor / BYOK Settings** (`Local Mode (Free)` pill in the header) to bring your own **Gemini (Free Tier — Recommended)**, **OpenAI**, or **Custom OpenAI-Compatible** API key for multimodal transcript + keyframe extraction. Keys are stored **only** in your browser's `localStorage`, sent per-request via `X-LLM-*` headers, and never logged or stored on the server.
- Browse, search, and filter canonical skills (including **Public Discovery**, ranked `Curator Verified` → `verified` → `partial` → `unverified`) with distinct `[EXECUTE]`, `[HAND OFF]`, and `[DECIDE]` badges, clickable YouTube timestamp links (`&t=<seconds>s`), YMYL non-advice warning banners, and a **Report / Flag** button on public skills.
- One-click **Copy SKILL.md**, **Download SKILL.md**, **Export Folder (.zip)**, and **Package for GitHub (.zip)**.

### 2. CLI Commands

```powershell
# Ingest a YouTube video (auto-deletes the temporary downloaded video after keyframe extraction)
python -m skill_base ingest <youtube-url-or-id> --category devops/git [--library skills] [--keep-video] [--verify]

# Ingest with local offline fixtures (user-supplied --local-video files are never deleted)
python -m skill_base ingest <source> --category backend/docker [--library skills] [--local-video path.mp4] [--transcript-file notes.txt] [--title "Title"] [--date YYYY-MM-DD] [--verify]

# Run blind sandbox verification on an existing skill folder or SKILL.md
python -m skill_base verify skills/backend-docker [--timeout 15]

# List canonical skills in a library
python -m skill_base list [--library skills]

# Package a skill for GitHub (directory or .zip bundle)
python -m skill_base package devops/git --out dist/devops-git.zip --library skills
python -m skill_base package devops/git --out dist/devops-git-repo --library skills
```

### 3. Optional Supabase Free-Tier Sharing & Quality Guardrails (Local Mode by Default)

By default, `python -m skill_base serve` runs 100% offline in **Local Mode** (`private` visibility, zero cloud setup). Publishing any skill to `public` enforces all 4 guardrails:
1. **Private-by-default** + verification-first public ranking (`curator_verified` → `verified` → `partial` → `unverified`).
2. **YMYL domain policy** (medical, legal, financial): hard-blocked from `public` publishing in MVP; allowed in `private` and `group` visibility with an explicit non-advice warning banner.
3. **Deterministic pre-publish quality gate**: requires non-empty title/category/summary, `>= 2` concrete steps, valid timestamp provenance on every step, and blocks same-category near-duplicates.
4. **Lightweight human moderation**: `POST /api/skills/<id>/report` + **Report / Flag** button (works with Supabase `public.skill_reports` and in local preview mode) plus curator-protected `curator_verified` badges.

To enable optional cloud sharing on Supabase's free tier:

1. Create a free Supabase project and run the single complete migration [`supabase/schema.sql`](supabase/schema.sql) in the Supabase SQL Editor.
2. Copy [`.env.example`](.env.example) to `.env` and fill in `SUPABASE_URL` and `SUPABASE_ANON_KEY`.
3. Restart `python -m skill_base serve` and click the top-right status pill to sign in, publish `public` share links, or create/join invite-only `group` hubs.

Prefer zero cloud setup? Use the one-click **Package for GitHub** button in the Web UI or `python -m skill_base package <skill-or-category> --out <dir-or-zip>`.

### 4. Lightweight Stdio MCP Server (Claude Code / Cursor)

Start manually:

```powershell
python -m skill_base mcp --library skills
```

Exposed MCP tools:
- `list_skills` — list canonical skills (optionally filtered by category prefix).
- `search_skills` — full-text search across names, categories, steps, commands, and sources.
- `get_skill` — read a canonical `SKILL.md` and metadata by `skill_id`, `slug`, or `category`.
- `get_skill_reference` — read a reference file inside `references/` (strict path-traversal protection).
- `extract_video_bundle` — agent-delegated ingestion: downloads/extracts metadata, cleaned timestamped transcript, and up to `max_keyframes` (default `12`) sampled keyframe images + canonical `SKILL.md` authoring instructions (auto-cleans temp video unless `keep_video=true`) so Claude Code / Cursor / Codex can synthesize `SKILL.md` directly with zero extra LLM API key.
- `save_canonical_skill` — safely writes an agent-authored `SKILL.md` into the library with strict category/slug/keyframe path-traversal protection and optional blind sandbox verification (`verified: true`).

Ready-to-paste config for **Claude Code** (`.mcp.json`) or **Cursor** (`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "skill-base": {
      "command": "python",
      "args": ["-m", "skill_base", "mcp", "--library", "C:/Users/fraol/Desktop/skill-base/skills"],
      "cwd": "C:/Users/fraol/Desktop/skill-base"
    }
  }
}
```

### Temporary Video Cleanup Behavior

- When ingesting a YouTube URL/ID without `--local-video`, `skill_base` downloads the video via `yt-dlp` into a temp directory for `ffmpeg` keyframe extraction and **automatically deletes it afterward** (including on errors, via `try`/`finally`).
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
- **Optional LLM extractor env vars** (defaults to deterministic local extraction): `SKILL_BASE_LLM_API_KEY` (with optional `SKILL_BASE_LLM_PROVIDER`, `SKILL_BASE_LLM_MODEL`, `SKILL_BASE_LLM_BASE_URL`), `OPENAI_API_KEY`, or `GEMINI_API_KEY`.
- **Optional Supabase sharing env vars**: `SUPABASE_URL`, `SUPABASE_ANON_KEY`.
- **Optional hosted deployment env vars**: `PORT` (defaults to `8765`), `SKILL_BASE_LIBRARY` (defaults to `/tmp/skill-base-library` in Docker), `CORS_ALLOWED_ORIGINS` (comma-separated origin allowlist; defaults to `*`).

## Production Deployment (Render Backend + Vercel Frontend)

`skill-base` runs in production using a split architecture (chosen because `yt-dlp` + `ffmpeg` require a Docker container without serverless timeouts):

- **Backend API (Render Docker Web Service):**
  - Service: `skill-base-api` (`srv-dcr4pf6gekts738qnik0`) built from root [`Dockerfile`](Dockerfile)
  - Live URL: `https://skill-base-api.onrender.com`
  - Health check: `GET https://skill-base-api.onrender.com/healthz` (`200 {"status": "ok"}`)
- **Frontend Static Web UI (Vercel):**
  - Project: `skill-base` (team `fraol-demisses-projects`)
  - Root directory: `skill_base/web`
  - Rewrites ([`skill_base/web/vercel.json`](skill_base/web/vercel.json)): proxies `/api/*` (`/api/:path*`) and `/healthz` directly to `https://skill-base-api.onrender.com`.

All local run instructions (`python -m skill_base serve`, `ingest`, `verify`, `list`, `package`, `mcp`) continue to work 100% offline without any cloud deployment.

## Running Tests

```powershell
pytest -v
```
