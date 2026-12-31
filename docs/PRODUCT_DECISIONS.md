# Product Decisions — `skill-base`

This document records the canonical product decisions, research basis, MVP scope, quality-filtering guardrails, operational tracking setup, commercial thesis, and deferred/rejected choices for `skill-base`. See [PLAN.md](PLAN.md) for the milestone roadmap and [STATUS.md](../STATUS.md) (mirroring the [Notion Status Tracker](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204)) for live operational status.

*Last updated: **December 31, 2026***

---

## Decision Status Legend (6-State Taxonomy)

| Status Tag | Meaning |
| --- | --- |
| `[Locked Decision · Dec 31, 2026]` | Final, agreed upon after research and discussion (includes decision, basis, and date). |
| `[In Progress]` | Actively building right now. |
| `[Queued]` | Approved to build or run next. |
| `[Idea]` | Untested hypothesis kept for future market validation. |
| `[Deferred]` | Parked with stated rationale until real usage justifies the complexity. |
| `[Rejected]` | Considered and explicitly declined, with reason. |

---

## 1. MVP Discipline & Cycle 1 Core Architecture

### Lean Personal-First MVP Discipline `[Locked Decision · Dec 31, 2026]`
- **Decision:** Ship lean for personal use and friends first; validate real workflow usefulness before expanding scope or monetization. Zero third-party Python runtime dependencies (Python 3.13 stdlib-first).
- **Basis:** Research and planning discussion confirmed that overbuilding heavy infrastructure, fact-checking models, or multi-video graph engines before real tester pull creates maintenance drag without solving an observed user bottleneck.

### Cycle 1 Core Pipeline Architecture `[Locked Decision · Dec 31, 2026]`
- **Decision:** Build the core `skill_base` engine in 4 clean phases:
  1. **Ingestion (`skill_base/ingestion.py`):** `yt-dlp` resolution (`PATH` or `sys.executable -m yt_dlp`), pure-Python metadata/caption fallback, local JSON/VTT/SRT/txt transcripts, `ffmpeg` keyframe extraction, automatic `try`/`finally` deletion of temporary downloaded YouTube videos (`--keep-video` opt-in), and strict preservation of user-supplied `--local-video` files.
  2. **Canonical `SKILL.md` Generation (`skill_base/skill_io.py`, `skill_base/extractor.py`):** `agentskills.io`-compliant YAML frontmatter, thin tagged steps (`[EXECUTE]` / `[HAND OFF]` / `[DECIDE]`), exact timestamp provenance (`[source: <video_id>@MM:SS]`), topic-based `references/`, and deterministic zero-key extraction (with optional env-configured LLM extractor).
  3. **Blind Sandbox Verification (`skill_base/verifier.py`):** Reads **only** `SKILL.md` (never videos or transcripts), enforces a command safety guard, runs safe `[EXECUTE]` commands in an isolated temp sandbox, and writes back `verified` / `partial` / `unverified` badges.
  4. **Canonical Category Merging (`skill_base/merger.py`):** Merges multiple videos in the same category into one canonical `SKILL.md` while deduplicating overlapping steps and preserving all source timestamps.
- **Basis:** Keeps generated skills compact, verifiable, auditable back to exact video timestamps, and usable offline with zero API cost.

### Package & CLI Rename to `skill_base` `[Locked Decision · Dec 31, 2026]`
- **Decision:** Rename the Python package, module entrypoint (`python -m skill_base`), CLI script (`skill-base`), and project metadata cleanly to `skill_base` / `skill-base`.
- **Basis:** Avoids brand, repository, and CLI command collision with the existing competitor project **`v2s.dev` (`brenoepics/video-to-skill`)**, establishing a distinct identity aligned with the `skill-base` repository name.

### Live YouTube E2E Smoke Test Marked `user-run-later` `[Locked Decision · Dec 31, 2026]`
- **Decision:** Mark live networked YouTube E2E verification as `user-run-later` rather than an MVP blocker; cover `yt-dlp` resolution, subtitle preference, `ffmpeg` keyframes, and automatic temp video cleanup thoroughly with unit tests.
- **Basis:** Sandboxed agent environments block outbound DNS (`Failed to resolve 'www.youtube.com'` / `[Errno 11001] getaddrinfo failed`). Fraol will run the one-command live verification outside the sandbox when ready:
  ```powershell
  py -3.13 -m skill_base ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify
  ```

---

## 2. Active MVP Scope — Web UI, MCP Server, Sharing & GitHub Fallback

### Lean Web UI/UX (`python -m skill_base serve`) `[Locked Decision · Dec 31, 2026]`
- **Decision:** Ship a zero-dependency stdlib HTTP server (`skill_base/server.py`) and responsive single-page Web UI (`skill_base/web/`) for personal and friends testing: YouTube URL or local video/transcript drag-and-drop ingest, category picker, `--verify` / `--keep-video` toggles, searchable/filterable library browser, structured `SKILL.md` viewer with `[EXECUTE]` / `[HAND OFF]` / `[DECIDE]` tags, clickable YouTube timestamp links, verification + `Curator Verified` badges, YMYL non-advice banners, Report/Flag flow, and one-click Copy / Download / Export `.zip` / Package for GitHub `.zip`.
- **Basis:** Lowering friction from CLI commands to paste-link-and-inspect makes friends alpha testing immediate without adding Node/bundler complexity.

### Stdio MCP Server Promoted to Active MVP + GitHub Packaging Fallback `[Locked Decision · Dec 31, 2026]`
- **Decision:** Promote the local stdio MCP server (`python -m skill_base mcp`, JSON-RPC 2.0 over stdio exposing `list_skills`, `search_skills`, `get_skill`, and `get_skill_reference` with path-traversal protection) into the active MVP alongside the one-command GitHub packaging fallback (`python -m skill_base package` & Web UI button).
- **Basis:** The MCP server is tiny and stdlib-only, giving **Claude Code**, **Cursor**, and **Codex** live zero-copy discovery over canonical skills, while GitHub packaging (`SKILL.md`, `references/`, `README.md`, `.gitignore`, `LICENSE`, `skill-package.json`) guarantees portable sharing and zero lock-in when users don't want to run a local MCP server.

### Minimal Supabase-Backed Sharing (`supabase/schema.sql`) `[Locked Decision · Dec 31, 2026]`
- **Decision:** Keep cloud sharing optional (100% offline **Local Mode** by default) and integrated into the Web UI via **Supabase Auth + Row-Level Security** on the free tier (`supabase/schema.sql`) with three database-enforced visibility levels:
  1. **`private` (default)** — visible only to the creator; works 100% offline with zero Supabase setup.
  2. **`public`** — published to signed-in user profiles with shareable links, gated by all 4 MVP quality-filtering guardrails below.
  3. **`group`** — invite-only private hubs for friends, study groups, or teams (doubles as the technical foundation for future paid team hubs).
- **Basis:** Free-tier Supabase Auth + RLS gives secure private/public/group sharing with minimal code and no custom backend infrastructure to host.

### Split Production Deployment Architecture `[Locked Decision · Dec 31, 2026]`
- **Decision:** Deploy the hosted web app using a split Render + Vercel architecture:
  1. **Backend API on Render:** Python API + `yt-dlp` + `ffmpeg` deployed on Render as a free-tier Docker web service (`skill-base-api`, service ID `srv-dcr4pf6gekts738qnik0`, live URL `https://skill-base-api.onrender.com`) with `/healthz` health checks and configurable CORS (`CORS_ALLOWED_ORIGINS`).
  2. **Frontend Static Web UI on Vercel:** `skill_base/web/` deployed on Vercel (project `skill-base`, team `fraol-demisses-projects`, root directory `skill_base/web`) with `skill_base/web/vercel.json` rewriting `/api/:path*` and `/healthz` to `https://skill-base-api.onrender.com`.
- **Basis:** Dec 31, 2026 voice call approval — split setup chosen because Vercel serverless lacks `ffmpeg`/persistent disk and enforces short execution timeouts, whereas Render Docker runs `yt-dlp` + `ffmpeg` cleanly while Vercel serves the static frontend globally with zero CORS friction via same-origin rewrites.

### Multimodal Keyframe LLM Extraction + Web UI BYOK + Agent-Delegated MCP Ingestion `[Locked Decision · Dec 31, 2026]`
- **Decision:** Upgrade skill extraction across all three usage modes while preserving zero server-side LLM API cost:
  1. **Multimodal Keyframe Extraction (`skill_base/extractor.py`):** `LLMExtractor` evenly samples up to `max_keyframes` (default `12`) extracted keyframes (`.jpg`, `.jpeg`, `.png`, `.webp`) and sends them alongside timestamped transcripts as Gemini `inline_data` or OpenAI `image_url` multimodal parts, with narrative/story-format and on-screen command extraction prompts, per-request overrides without mutating `os.environ`, safe `extractor_used` / `keyframes_attached` reporting, and automatic fallback to text-only LLM or deterministic `LocalStructuredExtractor`.
  2. **Web UI & API BYOK (`skill_base/server.py`, `skill_base/web/`):** Users default to free `Local Mode (Free)` and can optionally configure **BYOK** (Gemini free tier recommended, OpenAI, or Custom OpenAI-compatible) in the browser modal. Keys are stored **only** in browser `localStorage`, transmitted per-request via `X-LLM-API-Key`, `X-LLM-Provider`, `X-LLM-Model`, `X-LLM-Base-Url` (explicitly allowed in CORS), and never logged, saved to disk, written to `os.environ`, or echoed back.
  3. **Agent-Delegated MCP Ingestion (`skill_base/mcp_server.py`):** Expose `extract_video_bundle` (returns metadata, cleaned timestamped transcript, sampled keyframe image paths + timestamps, and canonical `SKILL.md` authoring instructions while cleaning up temp videos by default) and `save_canonical_skill` (strict slug/category/keyframe path-traversal protection + optional sandbox verification) so Claude Code / Cursor / Codex users can synthesize high-quality multimodal skills using their existing agent subscription with zero extra API key.
- **Basis:** Narrative/story-format tutorials and screen-heavy coding walkthroughs frequently show critical commands and UI steps visually rather than speaking them verbatim; combining multimodal keyframes, client-side BYOK, and agent-delegated MCP ingestion solves extraction quality without introducing recurring server-side LLM hosting costs.

---

## 3. Public Quality Filtering: Research Findings & Decided Guardrails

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

### All 4 MVP Quality-Filtering Guardrails & YMYL Policy `[Locked Decision · Dec 31, 2026]`
- **Decision:** Implement all 4 deterministic + lightweight human guardrails across `skill_base/guardrails.py`, `skill_base/library.py`, `skill_base/server.py`, `skill_base/web/`, and `supabase/schema.sql`:
  1. **Private-by-Default + Verification-First Public Ranking:** Every newly created skill defaults to `visibility = "private"`. Public discovery/listing/search ranks **`curator_verified = true`** first (with a **Curator Verified** badge), followed by sandbox **`verified`**, then **`partial`**, then **`unverified`** with deterministic tie-breaking.
  2. **High-Stakes YMYL Domain Policy (Medical, Legal, Financial):** Deterministic category and word-boundary detection (`detect_ymyl`) flags medical, legal, and financial skills without false-positiving on ordinary software/DevOps terms (`health check`, `syntax`, `security`, `diagnostic`). Hard-blocked from `public` publishing in MVP (HTTP 400 + clear UI explanation); permitted in `private` and invite-only `group` visibility with an explicit **non-advice warning banner** rendered in the Web UI.
  3. **Deterministic Pre-Publish Quality Gate (`validate_for_public_publish`):** Public publishing requires non-empty `title`, `category`, and `summary`/`description`; passing the YMYL public check; at least `2` concrete structured steps; valid timestamp provenance on every step (`MM:SS`, `HH:MM:SS`, numeric seconds, or `<source>@<timestamp>`); and passing a same-category near-duplicate check (token Jaccard similarity blocking near-duplicates and prompting to merge/update the existing canonical skill instead).
  4. **Lightweight Human Moderation (`POST /api/skills/<id>/report` + `public.skill_reports` + `curator_verified`):** Public skills expose a **Report / Flag** button and API endpoint (working cleanly with Supabase `public.skill_reports` RLS and in local preview/mock mode when Supabase is unconfigured) with normalized reasons (`inaccurate`, `unsafe_or_ymyl`, `spam_or_duplicate`, `broken_steps`, `other`). Manual `curator_verified` badges in `supabase/schema.sql` are protected by `public.is_curator()`, a `BEFORE INSERT/UPDATE` trigger guard (`guard_curator_verified`), and curator-only RLS so regular users cannot self-verify.
- **Basis:** Directly implements the layered deterministic + human gate model validated by the **Quality-Filtering Research Findings** above, with zero external API cost.

---

## 4. Operational Tracking Setup

### Notion Primary Tracker + `STATUS.md` Repo Backup `[Locked Decision · Dec 31, 2026]`
- **Decision:** Use [skill-base — Status Tracker (Notion)](https://app.notion.com/p/447290bc-1959-811e-a1d5-daee49509d65?pvs=204) as the primary live sprint tracker and maintain [STATUS.md](../STATUS.md) in the repository root as a concise, version-controlled mirror/backup using the 6-section layout (`Done`, `In Progress`, `Queued Next`, `Blocked / Waiting`, `Needs Fraol's Approval or Manual Check`, `Deferred / Parked`).
- **Basis:** Gives Fraol fast, mobile-friendly visibility in Notion while keeping an auditable status snapshot directly alongside code and commits.

---

## 5. Active Work, Queued Next, Ideas, Deferrals & Rejections

### Currently Building `[In Progress]`
- *None — MVP integration (Web UI, MCP server, Supabase sharing + GitHub fallback, all 4 quality guardrails, `skill_base` rename, and docs consolidation) is complete.*

### Approved Next `[Queued]`
- **Fraol's manual live YouTube smoke test (`user-run-later`):** Run `py -3.13 -m skill_base ingest https://www.youtube.com/watch?v=hwP7WQkmECE --category devops/git --library .live_smoke --verify` in a networked shell to verify live captions, keyframes, and automatic temp video cleanup.
- **Personal & friends alpha testing feedback:** Use the Web UI (`py -3.13 -m skill_base serve`), MCP server (`py -3.13 -m skill_base mcp`), and GitHub packager on real videos with friends to validate workflow ergonomics and discover real bottlenecks before starting Cycle 2.

### Commercial Thesis & Untested Market Hypotheses `[Idea]`
- **Market context:** Products like **Scribe**, **Guidde**, **Tango**, and **Loom AI** prove companies willingly pay **$16–$59/seat/month** to turn screen recordings into human-facing SOPs. Meanwhile, free open-source tools (**v2s.dev** / `brenoepics/video-to-skill`, **SkillForge**, **SkillLoom**) cover basic single-video conversion—nobody has won the **B2B agent-skill layer** yet.
- **Untested commercial paths `[Idea]` (keep local CLI, Web UI, and stdio MCP server free & open-source):**
  - **Paid B2B private team hubs** (managed group libraries, SSO, billing, team curation) once personal/friends alpha retention proves real pull.
  - **Curated verified niche skill packs** with human-verified workflows.
  - **Course-creator partnerships** shipping AI-ready companion skill bundles alongside paid courses.

### Parked Until Real Tester Pull `[Deferred]`
- **Provenance-based conflict resolution (Cycle 2) `[Deferred]`:** Resolving disagreements across multiple videos (e.g., superseding outdated advice by publication date vs. surfacing conditional "when to use X vs. Y" tradeoffs) requires real multi-video collision data from active users first.
- **Cross-skill dependency graph & execution feedback loop (Cycle 2) `[Deferred]`:** Linking related canonical skills and refining steps from real agent run outcomes only pays off once testers run a sizable library in daily agent sessions.
- **Cloud-native ingestion via Gemini direct YouTube URL understanding `[Deferred]`:** Parked due to recurring API token costs and vendor lock-in while local `yt-dlp` + `ffmpeg` + zero-key extraction already satisfies MVP needs.

### Considered & Declined `[Rejected]`
- **Popularity-based quality scoring via YouTube views/likes `[Rejected]`:** Declined because research consistently shows views and likes have zero or negative correlation with factual accuracy on educational and medical videos—ranking by popularity would amplify engaging misinformation.
- **Pure LLM medical/scientific fact-checking `[Rejected]`:** Declined for MVP because automated LLM fact-checkers create dangerous false confidence via confident hallucinations on high-stakes domains while adding ongoing API token cost and latency; deterministic YMYL gating + sandbox execution verification + human curation/reporting is safer and cheaper.
