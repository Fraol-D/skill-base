# skill-base — Build Plan

Living build plan for converting educational YouTube videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification.

## Live Status

| Cycle | Phase | Status | Notes |
| --- | --- | --- | --- |
| Cycle 1 | Phase 1: Video Ingestion Pipeline | done | YouTube URL/ID + oEmbed/watch-page/yt-dlp fallback, JSON/VTT/SRT/txt transcripts, ffmpeg keyframes, 7 tests passing |
| Cycle 1 | Phase 2: Canonical `SKILL.md` Generation | done | `agentskills.io` frontmatter, `metadata.category`, step tags, timestamp provenance, topic `references/`, local + pluggable LLM extractors |
| Cycle 1 | Phase 3: Blind Sandbox Verification | done | Fresh blind verifier (`v2s/verifier.py`) reading only `SKILL.md`, isolated temp sandbox, safety guard, badge write-back, 4 tests passing |
| Cycle 1 | Phase 4: Canonical Skill Merging | done | `v2s/merger.py` + `v2s/cli.py` merging & deduplication preserving provenance; 16/16 pytest passing; live YouTube smoke test fetched metadata via pure-Python fallback (captions blocked without `yt-dlp`, valid `SKILL.md` written) |
| Cycle 2 | Provenance-Based Conflict Resolution | deferred | Out of scope for Cycle 1 |
| Cycle 2 | Cross-Skill Graph & Execution Feedback Loop | deferred | Out of scope for Cycle 1 |

Status values: `not started` | `in progress` | `done` | `blocked`

---

## Cycle 1 — Prototype Core (Current Scope)

### Phase 1: Video Ingestion Pipeline
- [x] CLI entrypoint (`py -3.13 -m v2s ingest <youtube-url> --category <cat> [--library <dir>]`) with `--local-video` and `--transcript-file` offline fallbacks
- [x] Fetch video metadata (ID, title, URL, upload date, channel) and transcript (`yt-dlp` / captions / clean fallback)
- [x] Extract screen keyframes with timestamps (`ffmpeg` scene-change/settled frame extraction, degrading gracefully if `ffmpeg`/`yt-dlp` is missing)
- [x] Unit tests for ingestion and fallback handling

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
- [x] End-to-end automated test suite covering Phases 1–4
- [x] Live YouTube smoke test (if `yt-dlp`/`ffmpeg` and network are available) or clearly documented local fixture verification
- [x] Concise `README.md` with architecture, CLI usage, dependencies, and test instructions

---

## Cycle 2 — Deferred (Next Cycle)
- [ ] Provenance-based conflict resolution rules (superseding outdated advice via dates/timestamps, explicit "when to use X vs Y" tradeoff rules)
- [ ] Cross-skill graph linking related canonical skills
- [ ] Execution feedback loop refining skills from real agent runs (passes, failures, user corrections)
