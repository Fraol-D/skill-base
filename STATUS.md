# skill-base — Living Status Tracker

> **Primary Tracker (Notion):** [skill-base — Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204)
> **Build Plan:** [docs/PLAN.md](docs/PLAN.md) · **Product Decisions:** [docs/PRODUCT_DECISIONS.md](docs/PRODUCT_DECISIONS.md)
> This file is the repo-local mirror/backup of the primary Notion tracker. Last updated: **2026-12-31**.

---

## 1. Done

- **2026-12-31 — Living Build Plan (`docs/PLAN.md`):** Established Cycle 1, MVP, and Cycle 2 roadmap and milestone gates (moved from root to `docs/PLAN.md`).
- **2026-12-31 — Phase 1: Video Ingestion Pipeline:** YouTube URL/ID parsing, `yt-dlp` resolution (`PATH` / `sys.executable -m yt_dlp`), pure-Python fallback, local JSON/VTT/SRT/txt transcripts, `ffmpeg` keyframe extraction, automatic `try`/`finally` cleanup of temporary downloaded videos (`--keep-video` opt-in, `--local-video` always preserved), and ingestion unit tests.
- **2026-12-31 — Phase 2: Canonical `SKILL.md` Generation:** `agentskills.io` frontmatter + thin tagged steps (`[EXECUTE]` / `[HAND OFF]` / `[DECIDE]`), timestamp provenance, topic `references/`, and deterministic local + optional LLM extractors.
- **2026-12-31 — Phase 3: Blind Sandbox Verification:** Fresh blind verifier reading only `SKILL.md`, command safety guard, isolated temp sandbox execution, and `verified` / `partial` / `unverified` badge write-back.
- **2026-12-31 — Phase 4: Canonical Skill Merging:** Multi-video category merging/deduplication preserving all source timestamps and updating `references/`.
- **2026-12-31 — Lean Web UI (`skill_base serve`), Minimal Supabase Sharing, GitHub Packaging Fallback (`skill_base package`) & Stdio MCP Server (`skill_base mcp`):** Zero-dependency stdlib HTTP server + responsive SPA, one-command GitHub zip/folder packaging, JSON-RPC 2.0 stdio MCP server (`list_skills`, `search_skills`, `get_skill`, `get_skill_reference` with path-traversal protection), and unified `supabase/schema.sql` with strict RLS.
- **2026-12-31 — All 4 Quality-Filtering Guardrails Wired End-to-End:** Integrated `skill_base/guardrails.py` into `skill_base/library.py`, `skill_base/server.py`, `skill_base/web/`, and unified `supabase/schema.sql` (private-by-default visibility, `curator_verified` -> `verified` -> `partial` -> `unverified` public ranking with **Curator Verified** badge, YMYL public hard-block HTTP 400 + private/group non-advice warning banner, deterministic pre-publish gate & same-category duplicate block, `POST /api/skills/<id>/report` + Report/Flag UI + `public.skill_reports` RLS & curator trigger guard).
- **2026-12-31 — Package Rename (`skill_base`) & Docs Finalization:** Cleanly renamed Python package & CLI to `skill_base`, moved `PLAN.md` -> `docs/PLAN.md`, applied the 6-state decision taxonomy to `docs/PRODUCT_DECISIONS.md`, updated `README.md` & `STATUS.md`, and verified full `pytest -v` pass.
- **2026-12-31 — Split Production Deployment (Render Backend + Vercel Frontend Config):** Deployed Dockerized Python API + `yt-dlp` + `ffmpeg` backend to Render (`skill-base-api`, `srv-dcr4pf6gekts738qnik0`, live at `https://skill-base-api.onrender.com`, verified HTTP 200 on `/healthz` and `/api/skills`), and added `skill_base/web/vercel.json` for Vercel project `skill-base` (root directory `skill_base/web`, rewriting `/api/:path*` and `/healthz` to `https://skill-base-api.onrender.com`).
- **2026-12-31 — Multimodal Keyframe LLM Extraction, Web UI BYOK & Agent-Delegated MCP Ingestion:**
  - Upgraded `LLMExtractor` (`skill_base/extractor.py`) to evenly sample up to `max_keyframes` (default `12`) extracted keyframes and attach them as base64 multimodal parts for Gemini (`inline_data` + `x-goog-api-key`) and OpenAI/OpenAI-compatible (`image_url`) alongside timestamped transcripts, with story-format + on-screen command extraction prompts, per-request overrides without mutating `os.environ`, safe metadata tracking (`extractor_used`, `keyframes_attached`), and clean fallback to text-only LLM / `LocalStructuredExtractor`.
  - Added per-request BYOK header support (`X-LLM-API-Key`, `X-LLM-Provider`, `X-LLM-Model`, `X-LLM-Base-Url`) and CORS allow-headers in `skill_base/server.py` (never logged, stored, echoed, or written to `os.environ`) plus the **AI Extractor / BYOK Settings** modal & status pill (`Local Mode (Free)` / `BYOK: Gemini` / `BYOK: OpenAI` / `BYOK: Custom`) in `skill_base/web/` storing keys exclusively in browser `localStorage`.
  - Added agent-delegated MCP ingestion tools `extract_video_bundle` and `save_canonical_skill` (with strict category/slug/keyframe path-traversal protection) in `skill_base/mcp_server.py` so Claude Code / Cursor / Codex users can synthesize canonical `SKILL.md` skills directly with their existing agent subscription and zero extra API key. Verified 122/122 `pytest -v` tests passing.

---

## 2. In Progress

- *Idle / none — Cycle 1, MVP integration, and split Render/Vercel deployment wiring are complete on `main`.*

---

## 3. Queued Next

1. **Fraol's manual live YouTube smoke test** (see Section 5 below).
2. **Personal & friends alpha testing** of the Web UI (`py -3.13 -m skill_base serve`), stdio MCP server (`py -3.13 -m skill_base mcp`), and GitHub packager (`py -3.13 -m skill_base package`) to gather real workflow feedback.
3. **Optional Supabase free-tier cloud sharing test** by applying the single unified `supabase/schema.sql` migration and testing public/group sharing + moderation reports live.

---

## 4. Blocked / Waiting

- **Live YouTube E2E Smoke Test (`user-run-later` — not blocking MVP):**
  - Blocked inside sandboxed agent environments due to outbound DNS/network isolation (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`).
  - Marked `user-run-later`; waiting on Fraol to run once in a networked shell.

---

## 5. Needs Fraol's Approval or Manual Check

1. **Live YouTube Smoke Test (run outside sandbox in a networked shell):**
   ```powershell
   py -3.13 -m skill_base ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify
   ```
   Confirm non-empty captions, `> 0` extracted keyframes, and automatic deletion of the temporary downloaded video file.
2. **Local Web UI & Guardrails Smoke Test:**
   ```powershell
   py -3.13 -m skill_base serve --host 127.0.0.1 --port 8765 --library skills
   ```
   Open `http://127.0.0.1:8765` to verify ingest, canonical `SKILL.md` preview with clickable YouTube timestamps, verification & `Curator Verified` badges, YMYL non-advice banner / public block, Report/Flag button, and one-click GitHub packaging.
3. **Verify Stdio MCP Server in Claude Code / Cursor:**
   ```powershell
   py -3.13 -m skill_base mcp --library skills
   ```
   Paste the MCP snippet from [README.md](README.md) into `.mcp.json` or `.cursor/mcp.json` and test `list_skills` / `get_skill`.
4. **Optional Supabase Free-Tier Cloud Sharing Setup:**
   - Run the single complete migration [`supabase/schema.sql`](supabase/schema.sql) in the Supabase SQL Editor (includes `profiles`, `skills` with `curator_verified` & `ymyl_flagged` + curator trigger/RLS guard, `groups`, `group_members`, `group_skills`, and `skill_reports` with strict RLS).
   - Copy `.env.example` to `.env` and populate `SUPABASE_URL` and `SUPABASE_ANON_KEY`.

---

## 6. Deferred / Parked

- **Provenance-based conflict resolution (Cycle 2):** Deferred until multi-video tester libraries produce real conflicting advice worth resolving systematically.
- **Cross-skill dependency graph & execution feedback loop (Cycle 2):** Deferred until testers run enough skills in real agent workflows to validate graph/feedback value.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding (Deferred):** Parked to avoid recurring API token costs before validating local/free-tier adoption.
- **Paid B2B private team hubs, curated niche skill packs & course-creator bundles (Idea):** Untested commercial hypotheses; revisit only after personal and friends testing validates retention and willingness to pay.
