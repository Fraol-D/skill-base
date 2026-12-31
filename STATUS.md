# skill-base (`v2s`) — Living Status Tracker

> **Primary Tracker (Notion):** [skill-base — Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204)
> This file is the repo-local mirror/backup of the primary Notion tracker. Last updated: **2026-12-31**.

---

## 1. Done

- **2026-12-31 — Living Build Plan (`PLAN.md`)** (`bd9588d`): Established Cycle 1 & Cycle 2 roadmap and milestone gates.
- **2026-12-31 — Phase 1: Video Ingestion Pipeline** (`f038b50`): YouTube URL/ID parsing, `yt-dlp` resolution (`PATH` / `sys.executable -m yt_dlp`), pure-Python fallback, local JSON/VTT/SRT/txt transcripts, `ffmpeg` keyframe extraction, and ingestion unit tests.
- **2026-12-31 — Phase 2: Canonical `SKILL.md` Generation** (`18feea7`): `agentskills.io` frontmatter + thin tagged steps (`[EXECUTE]` / `[HAND OFF]` / `[DECIDE]`), timestamp provenance, topic `references/`, and deterministic local + optional LLM extractors.
- **2026-12-31 — Phase 3: Blind Sandbox Verification** (`a8c5152`): Fresh blind verifier reading only `SKILL.md`, command safety guard, isolated temp sandbox execution, and `verified` / `partial` / `unverified` badge write-back.
- **2026-12-31 — Phase 4: Canonical Skill Merging & Docs** (`4c79682`): Multi-video category merging/deduplication preserving all source timestamps, E2E test suite (`22/22` passing), and `README.md`.
- **2026-12-31 — Live `yt-dlp` Wiring, Temp Video Cleanup & Product Decisions** (`ee45ded`): Automatic `try`/`finally` cleanup of temporary downloaded videos (`--keep-video` opt-in, `--local-video` always preserved) and initial `docs/PRODUCT_DECISIONS.md`.
- **2026-12-31 — Public Quality-Filtering Guardrails, SQL Patch & Decision Docs** (`feat/guardrails-and-docs`): Standalone `v2s/guardrails.py` (private-by-default & verification-first ranking, deterministic YMYL domain guardrail, pre-publish quality gate, report payload validator), `tests/test_guardrails.py`, `supabase/guardrails_patch.sql`, `STATUS.md`, and updated `docs/PRODUCT_DECISIONS.md`.

---

## 2. In Progress

- **Parallel MVP Build (Web UI + MCP Server + Supabase Sharing):** Active parallel branch building the lean local Web UI, `python -m v2s mcp` server, one-command GitHub packaging fallback, and Supabase sharing layer.
- **Guardrails Integration:** Wiring `v2s/guardrails.py` and `supabase/guardrails_patch.sql` into the Web UI publish flow, public search ranking, YMYL non-advice banners, and moderation Report/Flag button once branches merge.

---

## 3. Queued Next

1. **Merge parallel MVP branches** (Web UI/MCP + `feat/guardrails-and-docs`) and run full end-to-end `pytest -v` regression suite.
2. **Integrate pre-publish gate & YMYL banner into Web UI / Supabase publish path** (enforce private-by-default, block public YMYL publish, display warning banner on private/group YMYL skills, and expose Report/Flag flow).
3. **Verify `python -m v2s mcp` with Claude Code / Cursor / Codex** alongside one-command GitHub packaging export.
4. **Apply `supabase/guardrails_patch.sql`** to the Supabase project after the base `public.skills` schema is applied.
5. **Personal & friends alpha rollout** to gather real workflow feedback before any Cycle 2 work.

---

## 4. Blocked / Waiting

- **Live YouTube E2E Smoke Test (`user-run-later` — not blocking MVP):**
  - Blocked inside sandboxed agent environments due to outbound DNS/network isolation (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`).
  - Marked `user-run-later` so it does **not** block MVP UI, MCP, or guardrails development; waiting on Fraol to run once in a networked shell.

---

## 5. Needs Fraol's Approval or Manual Check

1. **Live YouTube Smoke Test (run outside sandbox in a networked shell):**
   ```powershell
   python -m v2s ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify
   ```
   Confirm non-empty captions, `> 0` extracted keyframes, and automatic deletion of the temporary downloaded video file.
2. **Optional Supabase Cloud Sharing Credentials & SQL Patch:**
   - Provide/configure Supabase project URL and anon/service keys as local environment variables when ready to test cloud sharing (private / public / invite-only groups).
   - Apply the base schema and then run `supabase/guardrails_patch.sql` in the Supabase SQL Editor to add `curator_verified`, `ymyl_flagged`, curator trigger/RLS guard, and `public.skill_reports`.
3. **Local Web UI Smoke Test:**
   - Once the Web UI branch lands, launch locally in your browser to verify YouTube/local video ingest, canonical `SKILL.md` preview with clickable timestamps & badges, YMYL warning banner, and one-click export/copy.

---

## 6. Deferred / Parked

- **Provenance-based conflict resolution (Cycle 2):** Deferred until multi-video tester libraries produce real conflicting advice worth resolving systematically.
- **Cross-skill dependency graph & execution feedback loop (Cycle 2):** Deferred until testers run enough skills in real agent workflows to validate graph/feedback value.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding (Parked):** Parked to avoid recurring API token costs before validating local/free-tier adoption.
- **Paid B2B private team hubs, curated niche skill packs & course-creator bundles (Parked):** Commercialization deferred until personal and friends testing validates retention and willingness to pay.
