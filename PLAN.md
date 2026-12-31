# skill-base — Build Plan

Living build plan for converting educational YouTube videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification. See [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md) for product strategy, MVP boundaries, and parked future ideas.

## Live Status

| Milestone | Scope | Status | Notes |
| --- | --- | --- | --- |
| Cycle 1 | Phase 1: Video Ingestion Pipeline | done | YouTube URL/ID + `yt-dlp` (PATH / `sys.executable -m yt_dlp`) + pure-Python fallback, JSON/VTT/SRT/txt transcripts, `ffmpeg` keyframes, auto-cleanup of downloaded videos (`--keep-video` opt-in, `--local-video` preserved) |
| Cycle 1 | Phase 2: Canonical `SKILL.md` Generation | done | `agentskills.io` frontmatter, `metadata.category`, step tags, timestamp provenance, topic `references/`, local + pluggable LLM extractors |
| Cycle 1 | Phase 3: Blind Sandbox Verification | done | Fresh blind verifier (`v2s/verifier.py`) reading only `SKILL.md`, isolated temp sandbox, safety guard, badge write-back |
| Cycle 1 | Phase 4: Canonical Skill Merging | done | `v2s/merger.py` + `v2s/cli.py` merging & deduplication preserving provenance; 22/22 `pytest -v` passing |
| Cycle 1 | Live YouTube E2E Verification (`yt-dlp` + `ffmpeg` + auto-cleanup) | blocked | Blocked in sandboxed execution environment due to no outbound network/DNS (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`); 0 transcript segments & 0 keyframes fetched in sandbox. Re-run in a networked shell to close. |
| Next Milestone | Lean Web UI/UX + Minimal Supabase Sharing | not started | MVP for personal & friends testing (paste URL / upload local video, view canonical `SKILL.md`, copy/export, Supabase free-tier sharing) |
| Cycle 2 | Provenance-Based Conflict Resolution | deferred | Demand-driven; do not implement until validated with users |
| Cycle 2 | Cross-Skill Graph & Execution Feedback Loop | deferred | Demand-driven; do not implement until validated with users |

Status values: `not started` | `in progress` | `done` | `blocked` | `deferred`

---

## Cycle 1 (Current — Prototype Core)

### Phase 1: Video Ingestion Pipeline
- [x] CLI entrypoint (`python -m v2s ingest <youtube-url> --category <cat> [--library <dir>] [--keep-video]`) with `--local-video` and `--transcript-file` offline fallbacks
- [x] Fetch video metadata (ID, title, URL, upload date, channel) and transcript via `yt-dlp` (`PATH` or `sys.executable -m yt_dlp`) with pure-Python fallback
- [x] Download YouTube videos for `ffmpeg` keyframe extraction and auto-delete temporary downloads via `try`/`finally` unless `--keep-video` is passed (never delete `--local-video`)
- [x] Extract screen keyframes with timestamps (`ffmpeg` scene-change/settled frame extraction, degrading gracefully if `ffmpeg`/`yt-dlp` is missing)
- [x] Unit tests for ingestion, `yt-dlp` resolution, fallback handling, auto-cleanup, `--keep-video`, error cleanup, and `--local-video` preservation

### Phase 2: Canonical `SKILL.md` Generation (`agentskills.io` spec)
- [x] Generate valid `agentskills.io` skill folder (`SKILL.md` + topic-based `references/`)
- [x] YAML frontmatter with `name`, `description`, and `metadata` holding category hierarchy (`category`), `sources` (video URLs, titles, dates), and `updated_at`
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
- [x] End-to-end automated test suite covering Phases 1–4 (`pytest -v`: 22/22 passing)
- [ ] Live YouTube verification (`yt-dlp` + `ffmpeg` + auto-cleanup of downloaded videos with `--keep-video`) — **BLOCKED** in sandboxed environment (no outbound DNS/network: `Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`). Run `python -m v2s ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify` in a networked shell to confirm non-empty transcript, keyframes > 0, and cleanup.
- [x] Concise `README.md` and `docs/PRODUCT_DECISIONS.md`

---

## Next Milestone (MVP for Personal & Friends Testing)
- [ ] Lean, intuitive Web UI/UX on top of `v2s` (paste YouTube URL or upload local video, pick category, view canonical `SKILL.md` with `[EXECUTE]`/`[HAND OFF]`/`[DECIDE]` step tags, clickable timestamps, and verification badges, one-click copy/export)
- [ ] Minimal skill sharing backed by Supabase (free tier) so Fraol and friends can publish and share skill links cleanly (local/private, public profiles, invite-only groups + one-command GitHub packaging fallback)

---

## Future / Demand-Driven (Cycle 2 — Deferred until validated with users)
- [ ] Provenance-based conflict resolution rules (superseding outdated advice via dates/timestamps, explicit "when to use X vs Y" tradeoff rules)
- [ ] Cross-skill graph & execution feedback loop (linking related canonical skills and refining skills from real agent runs)
