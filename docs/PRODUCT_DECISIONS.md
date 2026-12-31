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
- **Immediate completion step status (Live YouTube E2E verification — Blocked in sandbox):**
  - `yt-dlp` and `ffmpeg` wiring plus automatic video cleanup are complete and covered by unit tests.
  - Running the real live YouTube ingest (`python -m v2s ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify`) inside the sandboxed environment was **blocked by sandbox network isolation** (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`), resulting in 0 transcript segments and 0 keyframes while degrading gracefully.
  - **Next action outside the sandbox:** Run that exact command in a networked shell to verify non-empty captions, `> 0` extracted keyframes, and automatic deletion of the downloaded video file.

---

## 3. Next Milestone — Lean Web UI/UX

Build a thin, intuitive web interface directly on top of `v2s` for personal and friends testing:

- Paste a YouTube link or drop a local screen recording.
- Pick (or create) a canonical category.
- View the generated canonical `SKILL.md` with clear `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` step tags, clickable video timestamps, and verification badges (`verified` / `partial` / `unverified`).
- One-click local copy or export of the skill folder / `SKILL.md`.

---

## 4. Supabase-Backed Sharing (Integrated into UI)

Keep sharing simple and integrated into the web UI using **Supabase Auth + Row-Level Security** on the free tier, supporting three visibility levels:

1. **Local / private** — visible only to yourself.
2. **Public on signed-in user profiles** — anyone can browse, inspect, and install published skills.
3. **Invite-only groups** — private hubs for friends, study groups, or teams to keep internal knowledge private (doubles as the technical foundation for future paid team libraries).

**Dead-simple fallback:** One-command GitHub packaging so skills can be distributed and installed directly across **Claude Code**, **Cursor**, and **Codex** with zero lock-in.

---

## 5. Commercial Thesis & Market Validation

- **Market context:** Products like **Scribe**, **Guidde**, **Tango**, and **Loom AI** prove companies willingly pay **$16–$59/seat/month** to turn screen recordings into human-facing SOPs. Meanwhile, free open-source projects (**V2S**, **SkillForge**, **SkillLoom**) cover basic single-video conversion—nobody has won the **B2B agent-skill layer** yet.
- **Commercial model:**
  - Keep the local `v2s` CLI **free and open-source** for individual developers and organic distribution.
  - Monetize once validated through **B2B paid private team hubs**, **curated verified niche skill packs**, or **partnering with course creators** to ship AI-ready companion skill bundles alongside their courses.

---

## 6. Parked Future Ideas — **Ideas Only — Do Not Implement Until Tester & Market Feedback**

> **Ideas Only — Do Not Implement Until Tester & Market Feedback**
> The items below are explicitly out of scope for Cycle 1 and the initial personal/friends MVP. Do not build them until real tester usage and market feedback justify the complexity.

- **MCP server on top of the skill library** for native agent access and tool-based skill discovery.
- **Provenance-based conflict resolution** when multiple videos disagree (e.g., superseding outdated advice by publication date vs. surfacing conditional "when to use X vs. Y" tradeoffs).
- **Cross-skill dependency graph & execution feedback loop** that links related skills and refines steps from real agent run outcomes.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding** (evaluate carefully and watch API token costs before adopting).
