# Product Decisions — `skill-base` (`v2s`)

This document captures the current product direction, MVP scope, commercial thesis, and parked future ideas for `skill-base`.

---

## 1. MVP Discipline Principle

- **Ship lean for personal use and friends first.** Every milestone must solve a concrete workflow problem for Fraol and a small circle of early testers before expanding scope.
- **Validate in order:** prove real usefulness with testers first, then validate market willingness to pay.
- **No overbuilding before real user demand.** Avoid premature infrastructure, agent protocols, or complex graph/conflict engines until real users ask for them and hit those limits in practice.

---

## 2. Cycle 1 Status & Immediate Step

- **Built & tested (Phases 1–4):** The core Python `v2s` engine is implemented with zero third-party runtime dependencies:
  - Video ingestion (`yt-dlp` resolution via `PATH` or `sys.executable -m yt_dlp`, pure-Python metadata/caption fallback, local transcript parsing, and `ffmpeg` keyframe extraction).
  - Automatic cleanup of temporary downloaded YouTube videos via `try`/`finally` (including on errors), opt-in `--keep-video` preservation, and strict protection so user-supplied `--local-video` files are never deleted.
  - Canonical `agentskills.io` `SKILL.md` generation with `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` tags, timestamp provenance, blind sandbox verification (`verified` / `partial` / `unverified`), and multi-video category merging.
  - Automated test suite: **22/22 `pytest -v` tests passing**.
- **Live YouTube E2E smoke test (`user-run-later`):**
  - `yt-dlp` and `ffmpeg` wiring plus automatic video cleanup are complete and covered by unit tests.
  - This is **not a blocker** for Next Milestone delivery; Fraol will run `python -m v2s ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify` directly in a networked shell later to confirm non-empty captions, `> 0` extracted keyframes, and automatic deletion of the downloaded video file.

---

## 3. Next Milestone — Lean Web UI, Minimal Sharing, GitHub Fallback & Stdio MCP Server

Build a lean, zero-bloat personal and friends MVP directly on top of `v2s` (Python 3.13 stdlib-first):

### 3.1 Lean Web UI/UX (`python -m v2s serve`)
- Paste a YouTube link or upload/drag-drop a local screen recording or transcript file.
- Pick (or type) a canonical category, with optional `--verify` and `--keep-video` toggles.
- Browse/search/filter the skill library and view canonical `SKILL.md` with distinct `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` step badges, clickable YouTube timestamp links, and verification badges (`verified` / `partial` / `unverified`).
- One-click Copy `SKILL.md`, Download `SKILL.md`, Export Skill Folder (`.zip`), and Package for GitHub (`.zip`).

### 3.2 Minimal Supabase-Backed Sharing & GitHub Packaging Fallback
Keep sharing simple and integrated into the web UI using **Supabase Auth + Row-Level Security** on the free tier (`supabase/schema.sql`), supporting three visibility levels:

1. **Local / private (`private`)** — default; 100% offline/local with zero Supabase setup.
2. **Public on signed-in user profiles (`public`)** — publish canonical skills to a public profile with shareable links.
3. **Invite-only groups (`group`)** — private hubs for friends, study groups, or teams to share skills visible only to group members (doubles as the technical foundation for future paid team libraries).

**Dead-simple fallback (`python -m v2s package` & Web UI button):** One-command GitHub packaging (folder or `.zip` containing `SKILL.md`, `references/`, `README.md`, `.gitignore`, `LICENSE`, and `skill-package.json`) so skills can be distributed and installed directly across **Claude Code**, **Cursor**, and **Codex** with zero lock-in.

### 3.3 Lightweight Stdio MCP Server (`python -m v2s mcp`)
Promoted into the active Next Milestone because it is tiny, stdlib-only, and immediately unlocks native skill discovery inside Claude Code, Cursor, and other MCP-compatible agents:

- Standard MCP JSON-RPC 2.0 over stdio (zero third-party runtime dependencies).
- Exposes `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` (with strict path-traversal protection).

---

## 4. Commercial Thesis & Market Validation

- **Market context:** Products like **Scribe**, **Guidde**, **Tango**, and **Loom AI** prove companies willingly pay **$16–$59/seat/month** to turn screen recordings into human-facing SOPs. Meanwhile, free open-source projects (**V2S**, **SkillForge**, **SkillLoom**) cover basic single-video conversion—nobody has won the **B2B agent-skill layer** yet.
- **Commercial model:**
  - Keep the local `v2s` CLI, Web UI, and stdio MCP server **free and open-source** for individual developers and organic distribution.
  - Monetize once validated through **B2B paid private team hubs**, **curated verified niche skill packs**, or **partnering with course creators** to ship AI-ready companion skill bundles alongside their courses.

---

## 5. Parked Future Ideas — **Ideas Only — Do Not Implement Until Tester & Market Feedback**

> **Ideas Only — Do Not Implement Until Tester & Market Feedback**
> The items below are explicitly out of scope for Cycle 1 and the Next Milestone MVP. Do not build them until real tester usage and market feedback justify the complexity.

- **Provenance-based conflict resolution** when multiple videos disagree (e.g., superseding outdated advice by publication date vs. surfacing conditional "when to use X vs. Y" tradeoffs) *(Cycle 2 — Deferred)*.
- **Cross-skill dependency graph & execution feedback loop** that links related skills and refines steps from real agent run outcomes *(Cycle 2 — Deferred)*.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding** (evaluate carefully and watch API token costs before adopting).
- **Paid B2B team hubs & enterprise billing/SSO** (build only after validating tester retention and willingness to pay).
