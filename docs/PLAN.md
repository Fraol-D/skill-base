# skill-base — Build Plan

Living build plan for converting educational YouTube videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification. See [PRODUCT_DECISIONS.md](PRODUCT_DECISIONS.md) for product strategy, 6-state decision taxonomy, MVP boundaries, and deferred ideas, and [STATUS.md](../STATUS.md) (mirroring the [Notion Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204)) for live operational tracking.

## Live Status

| Milestone | Scope | Status | Notes |
| --- | --- | --- | --- |
| Cycle 1 | Phase 1: Video Ingestion Pipeline | done | YouTube URL/ID + `yt-dlp` (PATH / `sys.executable -m yt_dlp`) + pure-Python fallback, JSON/VTT/SRT/txt transcripts, `ffmpeg` keyframes, auto-cleanup of downloaded videos (`--keep-video` opt-in, `--local-video` preserved) |
| Cycle 1 | Phase 2: Canonical `SKILL.md` Generation | done | `agentskills.io` frontmatter, `metadata.category`, step tags, timestamp provenance, topic `references/`, local + pluggable LLM extractors |
| Cycle 1 | Phase 3: Blind Sandbox Verification | done | Fresh blind verifier (`skill_base/verifier.py`) reading only `SKILL.md`, isolated temp sandbox, safety guard, badge write-back |
| Cycle 1 | Phase 4: Canonical Skill Merging | done | `skill_base/merger.py` + `skill_base/cli.py` merging & deduplication preserving provenance |
| Cycle 1 | Live YouTube E2E Verification (`yt-dlp` + `ffmpeg` + auto-cleanup) | user-run-later | Not a blocker; Fraol will run the networked YouTube smoke test (`py -3.13 -m skill_base ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify`) directly in a networked shell later. |
| MVP | Lean Web UI (`skill_base serve`) | done | Stdlib HTTP server + responsive SPA: YouTube URL or local video/transcript upload, category picker, structured `SKILL.md` viewer with `[EXECUTE]`/`[HAND OFF]`/`[DECIDE]` badges, clickable YouTube timestamps, verification & `Curator Verified` badges, copy/download/zip export |
| MVP | Minimal Supabase Sharing + GitHub Packaging Fallback (`skill_base package`) | done | `private` / `public` / `group` visibility, unified `supabase/schema.sql` with strict RLS, `.env.example`, browser Supabase Auth/PostgREST client with zero-config Local Mode fallback, and one-command `skill_base package` + UI GitHub zip bundle |
| MVP | Lightweight Stdio MCP Server (`skill_base mcp`) | done | Stdlib JSON-RPC 2.0 MCP server over stdio exposing `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` (with strict path-traversal protection) |
| MVP | 4 Public Quality-Filtering Guardrails (`skill_base/guardrails.py` + Web UI/API + `supabase/schema.sql`) | done | Private-by-default & verification-first public ranking (`curator_verified` > `verified` > `partial` > `unverified`), YMYL public hard-block & private/group warning banner, deterministic pre-publish gate (required metadata, `>= 2` concrete steps, timestamp provenance, same-category duplicate block), and `POST /api/skills/<id>/report` + Report/Flag UI + `public.skill_reports` RLS |
| MVP | Package Rename (`skill_base`) & Docs Consolidation | done | Clean Python package & CLI (`python -m skill_base`), consolidated `docs/PLAN.md`, 6-state taxonomy in `docs/PRODUCT_DECISIONS.md`, synced `STATUS.md` & `README.md` |
| Cycle 2 | Provenance-Based Conflict Resolution | deferred | Demand-driven; do not implement until validated with users |
| Cycle 2 | Cross-Skill Graph & Execution Feedback Loop | deferred | Demand-driven; do not implement until validated with users |

Status values: `not started` | `in progress` | `done` | `user-run-later` | `blocked` | `deferred`

---

## Cycle 1 (Prototype Core — Complete)

### Phase 1: Video Ingestion Pipeline
- [x] CLI entrypoint (`python -m skill_base ingest <youtube-url> --category <cat> [--library <dir>] [--keep-video]`) with `--local-video` and `--transcript-file` offline fallbacks
- [x] Fetch video metadata (ID, title, URL, upload date, channel) and transcript via `yt-dlp` (`PATH` or `sys.executable -m yt_dlp`) with pure-Python fallback
- [x] Download YouTube videos for `ffmpeg` keyframe extraction and auto-delete temporary downloads via `try`/`finally` unless `--keep-video` is passed (never delete `--local-video`)
- [x] Extract screen keyframes with timestamps (`ffmpeg` scene-change/settled frame extraction, degrading gracefully if `ffmpeg`/`yt-dlp` is missing)
- [x] Unit tests for ingestion, `yt-dlp` resolution, fallback handling, auto-cleanup, `--keep-video`, error cleanup, and `--local-video` preservation

### Phase 2: Canonical `SKILL.md` Generation (`agentskills.io` spec)
- [x] Generate valid `agentskills.io` skill folder (`SKILL.md` + topic-based `references/`)
- [x] YAML frontmatter with `name`, `description`, and `metadata` holding category hierarchy (`category`), `sources` (video URLs, titles, dates), `visibility` (`private` default), and `updated_at`
- [x] Thin `SKILL.md` index with structured steps tagged `[EXECUTE]`, `[HAND OFF]`, or `[DECIDE]`
- [x] Exact timestamp provenance on every step (`[source: <video_id>@MM:SS]`)
- [x] Topic-based `references/` files for deeper details, keyframe notes, and transcripts
- [x] Pluggable LLM extractor (env-configured) + deterministic local structured extractor (zero paid API keys required)

### Phase 3: Blind Sandbox Verification
- [x] Fresh verifier module that reads ONLY the generated `SKILL.md` (zero access to video, transcript, or source files)
- [x] Execute safe `[EXECUTE]` steps inside an isolated temporary sandbox directory
- [x] Skip `[HAND OFF]`, `[DECIDE]`, and unsafe/destructive commands (never silently mark unsafe steps green)
- [x] Badge every step `verified`, `partial`, or `unverified`, write verification status back into the skill, and print summary
- [x] Automated tests proving safe steps become `verified` and unsafe/hand-off/decide steps are flagged `unverified`/`partial`

### Phase 4: Canonical Skill Merging & End-to-End Verification
- [x] Merge a second video in the same canonical category into the existing skill folder (no duplicate `SKILL.md` per video)
- [x] Deduplicate identical/overlapping steps while preserving all source timestamps and updating `metadata.sources` + topic `references/`
- [x] End-to-end automated test suite covering Phases 1–4 plus MVP Web UI, MCP, packager, Supabase schema, and guardrails (`pytest -v`)
- [ ] Live YouTube verification (`yt-dlp` + `ffmpeg` + auto-cleanup of downloaded videos with `--keep-video`) — **user-run-later** (not a blocker; Fraol will run `py -3.13 -m skill_base ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify` in a networked shell later to confirm non-empty transcript, keyframes > 0, and cleanup).
- [x] Concise `README.md`, `STATUS.md`, `docs/PLAN.md`, and `docs/PRODUCT_DECISIONS.md`

---

## Active MVP Milestone (Personal & Friends Testing — Complete)
- [x] Lean, intuitive Web UI/UX (`python -m skill_base serve`) on top of `skill_base` (paste YouTube URL or upload local video/transcript, pick category, toggle `--verify`/`--keep-video`, browse/search canonical skills, view `SKILL.md` with `[EXECUTE]`/`[HAND OFF]`/`[DECIDE]` badges, clickable YouTube timestamps, verification + `Curator Verified` badges, one-click copy/download/zip export)
- [x] Minimal skill sharing backed by Supabase (free tier) + One-Command GitHub Packaging Fallback (`python -m skill_base package`): `private` / `public` / `group` visibility, unified `supabase/schema.sql` with strict RLS, `.env.example`, zero-config Local Mode fallback, and ready-to-push GitHub zip/folder bundles
- [x] Lightweight stdio MCP server (`python -m skill_base mcp`): stdlib JSON-RPC 2.0 over stdio exposing `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` (with strict path-traversal protection)
- [x] All 4 public quality-filtering guardrails wired into `skill_base/guardrails.py`, `skill_base/library.py`, `skill_base/server.py`, `skill_base/web/`, and `supabase/schema.sql` (private default, verification-first public ranking, YMYL public block & private/group warning banner, pre-publish gate & same-category duplicate rejection, `POST /api/skills/<id>/report` + Report/Flag UI + `public.skill_reports` + curator-only `curator_verified` RLS/trigger)

---

## Future / Demand-Driven (Cycle 2 — Deferred until validated with users)
- [ ] Provenance-based conflict resolution rules (superseding outdated advice via dates/timestamps, explicit "when to use X vs Y" tradeoff rules)
- [ ] Cross-skill graph & execution feedback loop (linking related canonical skills and refining skills from real agent runs)
