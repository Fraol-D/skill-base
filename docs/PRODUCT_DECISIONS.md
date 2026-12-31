# Product Decisions — `skill-base` (`v2s`)

This document captures the current product direction, MVP scope, quality-filtering guardrails, operational tracking, commercial thesis, and deferred/parked ideas for `skill-base`.

*Last updated: **December 31, 2026***

---

## 1. MVP Discipline Principle

- **Ship lean for personal use and friends first.** Every milestone must solve a concrete workflow problem for Fraol and a small circle of early testers before expanding scope.
- **Validate in order:** prove real usefulness with testers first, then validate market willingness to pay.
- **No overbuilding before real user demand.** Avoid premature heavy infrastructure, fact-checking models, or complex graph/conflict engines until real users hit those limits in practice.

---

## 2. Cycle 1 Status & Live YouTube E2E Policy

- **Built & tested (Phases 1–4):** The core Python `v2s` engine is implemented with zero third-party runtime dependencies:
  - Video ingestion (`yt-dlp` resolution via `PATH` or `sys.executable -m yt_dlp`, pure-Python metadata/caption fallback, local transcript parsing, and `ffmpeg` keyframe extraction).
  - Automatic cleanup of temporary downloaded YouTube videos via `try`/`finally` (including on errors), opt-in `--keep-video` preservation, and strict protection so user-supplied `--local-video` files are never deleted.
  - Canonical `agentskills.io` `SKILL.md` generation with `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` tags, timestamp provenance, blind sandbox verification (`verified` / `partial` / `unverified`), and multi-video category merging.
  - Automated test suite passing cleanly via `pytest -v`.
- **Live YouTube E2E test — marked `user-run-later` (not blocking MVP):**
  - `yt-dlp` and `ffmpeg` wiring plus automatic video cleanup are complete and verified by unit tests.
  - Running the live YouTube command inside sandboxed agent shells fails solely due to sandbox network isolation (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`).
  - **Decision (Dec 31, 2026):** Mark the live YouTube E2E smoke test as **`user-run-later`** so it does **not** block MVP Web UI, MCP server, sharing, or guardrail milestones. Fraol will run the verification command once outside the sandbox to confirm non-empty captions, `> 0` extracted keyframes, and automatic deletion of the downloaded video file:
    ```powershell
    python -m v2s ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify
    ```

---

## 3. Active MVP Scope — Lean Web UI/UX, Minimal Sharing, GitHub Fallback & Stdio MCP Server

Build a lean, zero-bloat personal and friends MVP directly on top of `v2s` (Python 3.13 stdlib-first):

### 3.1 Lean Web UI/UX (`python -m v2s serve`)
- Paste a YouTube link or upload/drag-drop a local screen recording or transcript file.
- Pick (or type) a canonical category, with optional `--verify` and `--keep-video` toggles.
- Browse/search/filter the skill library and view canonical `SKILL.md` with distinct `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` step badges, clickable YouTube timestamp links, and verification badges (`verified` / `partial` / `unverified`, plus `curator_verified` when applicable).
- One-click Copy `SKILL.md`, Download `SKILL.md`, Export Skill Folder (`.zip`), and Package for GitHub (`.zip`).

### 3.2 MCP Server Promoted to Active MVP (`python -m v2s mcp`) + GitHub Packaging Fallback
- **Decision (Dec 31, 2026):** Promote the local **MCP server (`python -m v2s mcp`)** from Parked to **active MVP**, shipping alongside the **one-command GitHub packaging fallback** (`python -m v2s package` & Web UI button).
- **How they complement each other:**
  - **MCP Server (`python -m v2s mcp`):** Standard MCP JSON-RPC 2.0 over stdio (zero third-party runtime dependencies) exposing `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` (with strict path-traversal protection). Gives local coding agents (**Claude Code**, **Cursor**, **Codex**, and other MCP clients) live, zero-copy tool-based discovery, search, and retrieval directly over a user's canonical skill library—new or updated skills are immediately usable without re-exporting files.
  - **One-Command GitHub Packaging Fallback (`python -m v2s package` & Web UI button):** Produces standard, portable `agentskills.io` skill folders or `.zip` archives (`SKILL.md`, `references/`, `README.md`, `.gitignore`, `LICENSE`, and `skill-package.json`) that can be shared via Git, versioned alongside project code, and installed directly across **Claude Code**, **Cursor**, and **Codex** with zero lock-in.

### 3.3 Minimal Supabase-Backed Sharing (Integrated into UI)
Keep sharing simple and integrated into the web UI using **Supabase Auth + Row-Level Security** on the free tier (`supabase/schema.sql`), supporting three visibility levels:
1. **Local / private (`private`)** — default; 100% offline/local with zero Supabase setup, visible only to the creator.
2. **Public on signed-in user profiles (`public`)** — anyone can browse, inspect, and install published skills (subject to the MVP quality-filtering guardrails below).
3. **Invite-only groups (`group`)** — private hubs for friends, study groups, or teams to keep internal knowledge private (doubles as the technical foundation for future paid team libraries).

---

## 4. Public Quality Filtering: Research Findings & Decided Guardrails

*(Decided December 31, 2026)*

### Quality-Filtering Research Findings
Before designing public sharing, we evaluated how accuracy and trust work across video platforms and agent skill registries:
- **YouTube popularity is not a proxy for accuracy:** Systematic studies of medical and educational YouTube content consistently show that views and likes have **zero or negative correlation** with factual accuracy—ranking public skills by YouTube engagement metrics would actively amplify misinformation.
- **Pure LLM fact-checking is a trap for MVP:** Relying on an LLM fact-checker creates **false confidence** on medical, legal, financial, and scientific claims (confident hallucinations) while introducing ongoing API token cost and latency.
- **Industry best practice is layered deterministic + human gates:** Existing skill hubs (**Skillful.sh**, **ClawHub**, **Port**) and high-stakes platforms (**YouTube Health** / **Google YMYL**) solve quality through **layered gates** rather than a single automated truth oracle:
  1. Automated execution checks (our blind sandbox verifier).
  2. High-stakes YMYL domain rules.
  3. Transparent source provenance (exact timestamps back to the underlying video).
  4. Duplicate detection to preserve canonical category skills.
  5. Lightweight human curation and reporting.

### Our 4 Decided MVP Guardrails
Implemented as standalone, zero-dependency Python helpers (`v2s/guardrails.py`) plus a Supabase RLS/trigger patch (`supabase/guardrails_patch.sql`):

1. **Private-by-Default + Verification-First Public Ranking:**
   - Every newly created skill defaults to `visibility = "private"`.
   - Public search/listings rank **`curator_verified = true`** skills first, followed by sandbox **`verified`**, then **`partial`**, then **`unverified`** (with deterministic tie-breaking).
2. **High-Stakes YMYL Domain Policy (Medical, Legal, Financial):**
   - Deterministic category and word-boundary keyword detection (`detect_ymyl`) flags medical, legal, and financial skills without false-positiving on ordinary software/DevOps topics.
   - **Hard-blocked from `public` publishing in MVP** with a clear explanation.
   - **Permitted for `private` local use and invite-only `group` hubs** with an explicit **non-advice warning banner**.
3. **Deterministic Pre-Publish Quality Gate:**
   - Before a skill can be published publicly (`validate_for_public_publish`), it must pass:
     - Non-empty `title`, `category`, and `summary` (or `description`).
     - YMYL public-publish check.
     - Minimum concrete actionable structure (`>= 2` structured steps).
     - Valid timestamp provenance on every step (`MM:SS`, `HH:MM:SS`, numeric seconds, or `<source>@<timestamp>`).
     - Same-category near-duplicate check (token Jaccard similarity on title/steps) blocking duplicates and prompting the author to merge/update the existing canonical skill instead.
4. **Lightweight Human Moderation (No Heavy Auto Fact-Checker):**
   - Public skills include a **Report / Flag** flow (`public.skill_reports` with strict RLS and normalized reasons: `inaccurate`, `unsafe_or_ymyl`, `spam_or_duplicate`, `broken_steps`, `other`).
   - Curators/service role can grant a manual **`curator_verified`** badge in Supabase, protected by a database trigger and curator-only RLS so regular users cannot self-verify.

---

## 5. Operational Tracking Setup

- **Primary live tracker (Notion):** [skill-base — Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204) is the single source of truth for live sprint status, blockers, and manual check items.
- **Repo backup (`STATUS.md`):** [STATUS.md](../STATUS.md) in the repository root mirrors the Notion tracker in concise, scannable markdown (Done, In Progress, Queued Next, Blocked / Waiting, Needs Fraol's Approval or Manual Check, Deferred / Parked) so status stays version-controlled alongside code.

---

## 6. Commercial Thesis & Market Validation

- **Market context:** Products like **Scribe**, **Guidde**, **Tango**, and **Loom AI** prove companies willingly pay **$16–$59/seat/month** to turn screen recordings into human-facing SOPs. Meanwhile, free open-source projects (**V2S**, **SkillForge**, **SkillLoom**) cover basic single-video conversion—nobody has won the **B2B agent-skill layer** yet.
- **Commercial model:**
  - Keep the local `v2s` CLI, Web UI, and stdio MCP server **free and open-source** for individual developers and organic distribution.
  - Monetize once validated through **B2B paid private team hubs**, **curated verified niche skill packs**, or **partnering with course creators** to ship AI-ready companion skill bundles alongside their courses.

---

## 7. Cycle 2 Deferrals & Parked Future Ideas

> **Deferral Rationale — Do Not Implement Until Tester & Market Feedback**
> Every item below adds real architectural, maintenance, or API cost without solving a proven MVP bottleneck yet. We will revisit these only after personal and friends alpha usage (and commercial discovery) demonstrate concrete pull.

- **Provenance-based conflict resolution (Cycle 2):** Resolving disagreements across multiple videos (e.g., superseding outdated advice by publication date vs. surfacing conditional "when to use X vs. Y" tradeoffs) requires real multi-video collision data from active users first.
- **Cross-skill dependency graph & execution feedback loop (Cycle 2):** Linking related canonical skills and auto-refining steps from real agent run outcomes only pays off once testers run a large enough library in daily agent sessions.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding (Parked):** Deferred due to recurring API token costs and vendor lock-in while local `yt-dlp` + `ffmpeg` + zero-key extraction already meets MVP needs.
- **Paid B2B private team hubs, billing & monetization surfaces (Parked):** Deferred until free-tier personal and invite-only group usage confirms retention and real buyer willingness to pay.
