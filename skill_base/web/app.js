(() => {
  "use strict";

  const API_BASE = (window.SKILL_BASE_API_URL || "").replace(/\/+$/, "");

  function apiUrl(path) {
    return `${API_BASE}${path}`;
  }

  const state = {
    config: { mode: "local", supabase_configured: false, supabase_url: "", supabase_anon_key: "", report_reasons: [] },
    skills: [],
    categories: [],
    activeCategory: "",
    activeVisibility: "",
    searchQuery: "",
    activeSkill: null,
    sharedSkill: null,
    reportTarget: null,
    activeStepFilter: "ALL",
    activeTab: "structured",
    selectedFiles: [],
    sbSession: null,
    sbGroups: [],
    byok: { provider: "gemini", apiKey: "", model: "", baseUrl: "" },
    lastIngestMeta: null,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  async function apiJson(url, options = {}) {
    const resp = await fetch(apiUrl(url), options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.error || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ---------------------------------------------------------------------------
  // BYOK (Bring Your Own Key) Settings — stored ONLY in browser localStorage
  // ---------------------------------------------------------------------------

  const BYOK_STORAGE_KEY = "skill_base_byok_settings";

  function loadByokSettings() {
    try {
      const raw = localStorage.getItem(BYOK_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          const prov = ["gemini", "openai", "custom"].includes(parsed.provider) ? parsed.provider : "gemini";
          state.byok = {
            provider: prov,
            apiKey: String(parsed.apiKey || "").trim(),
            model: String(parsed.model || "").trim(),
            baseUrl: String(parsed.baseUrl || "").trim(),
          };
          return;
        }
      }
    } catch {
      // Ignore corrupted localStorage
    }
    state.byok = { provider: "gemini", apiKey: "", model: "", baseUrl: "" };
  }

  function saveByokSettings(next) {
    const prov = ["gemini", "openai", "custom"].includes(next.provider) ? next.provider : "gemini";
    state.byok = {
      provider: prov,
      apiKey: String(next.apiKey || "").trim(),
      model: String(next.model || "").trim(),
      baseUrl: String(next.baseUrl || "").trim(),
    };
    if (state.byok.apiKey) {
      localStorage.setItem(BYOK_STORAGE_KEY, JSON.stringify(state.byok));
    } else {
      localStorage.removeItem(BYOK_STORAGE_KEY);
    }
    renderByokUI();
  }

  function clearByokSettings() {
    state.byok = { provider: state.byok.provider || "gemini", apiKey: "", model: "", baseUrl: "" };
    localStorage.removeItem(BYOK_STORAGE_KEY);
    syncByokModalFields();
    renderByokUI();
  }

  function getByokHeaders() {
    const apiKey = (state.byok.apiKey || "").trim();
    if (!apiKey) return {};
    const provider = state.byok.provider === "custom" ? "openai" : (state.byok.provider || "gemini");
    const headers = {
      "X-LLM-API-Key": apiKey,
      "X-LLM-Provider": provider,
    };
    if (state.byok.model) headers["X-LLM-Model"] = state.byok.model;
    if (state.byok.baseUrl) headers["X-LLM-Base-Url"] = state.byok.baseUrl;
    return headers;
  }

  function byokStatusLabel() {
    if (!state.byok.apiKey) return "Local Mode (Free)";
    if (state.byok.provider === "openai") return "BYOK: OpenAI";
    if (state.byok.provider === "custom") return "BYOK: Custom";
    return "BYOK: Gemini";
  }

  function updateByokPlaceholders(provider) {
    const modelInput = $("byok-model");
    const baseUrlInput = $("byok-base-url");
    if (provider === "gemini") {
      modelInput.placeholder = "Default: gemini-2.0-flash";
      baseUrlInput.placeholder = "Optional (default: Gemini API)";
    } else if (provider === "openai") {
      modelInput.placeholder = "Default: gpt-4o-mini";
      baseUrlInput.placeholder = "Optional (default: https://api.openai.com/v1)";
    } else {
      modelInput.placeholder = "e.g. llama-3.3-70b-versatile or qwen2.5-vl";
      baseUrlInput.placeholder = "https://your-endpoint.example.com/v1";
    }
  }

  function syncByokModalFields() {
    $("byok-provider").value = state.byok.provider || "gemini";
    $("byok-api-key").value = state.byok.apiKey || "";
    $("byok-api-key").type = "password";
    $("btn-byok-toggle-key").textContent = "Show";
    $("byok-model").value = state.byok.model || "";
    $("byok-base-url").value = state.byok.baseUrl || "";
    updateByokPlaceholders(state.byok.provider || "gemini");
  }

  function renderByokUI() {
    const pill = $("btn-byok-pill");
    const pillLabel = $("byok-pill-label");
    const statusBadge = $("byok-status-badge");
    const label = byokStatusLabel();
    const active = Boolean(state.byok.apiKey);

    pillLabel.textContent = label;
    pill.classList.toggle("mode-byok-active", active);
    pill.classList.toggle("mode-byok-local", !active);

    statusBadge.textContent = label;
    statusBadge.className = `badge ${active ? "badge-public" : "badge-private"}`;
  }

  function openByokModal() {
    syncByokModalFields();
    renderByokUI();
    $("byok-modal-backdrop").classList.remove("hidden");
    $("byok-modal").classList.remove("hidden");
  }

  function closeByokModal() {
    $("byok-modal-backdrop").classList.add("hidden");
    $("byok-modal").classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // Supabase Minimal REST Client (Auth + PostgREST — zero bundler required)
  // ---------------------------------------------------------------------------

  const SB_STORAGE_KEY = "skill_base_supabase_session";

  function loadSbSession() {
    try {
      const raw = localStorage.getItem(SB_STORAGE_KEY);
      if (raw) state.sbSession = JSON.parse(raw);
    } catch {
      state.sbSession = null;
    }
  }

  function saveSbSession(session) {
    state.sbSession = session;
    if (session) localStorage.setItem(SB_STORAGE_KEY, JSON.stringify(session));
    else localStorage.removeItem(SB_STORAGE_KEY);
  }

  async function sbFetch(path, { method = "GET", body = null, headers = {}, auth = true } = {}) {
    const { supabase_url, supabase_anon_key } = state.config;
    const reqHeaders = {
      apikey: supabase_anon_key,
      "Content-Type": "application/json",
      ...headers,
    };
    if (auth && state.sbSession?.access_token) {
      reqHeaders.Authorization = `Bearer ${state.sbSession.access_token}`;
    } else {
      reqHeaders.Authorization = `Bearer ${supabase_anon_key}`;
    }
    const resp = await fetch(`${supabase_url}${path}`, {
      method,
      headers: reqHeaders,
      body: body !== null ? JSON.stringify(body) : undefined,
    });
    const text = await resp.text();
    let parsed = null;
    try { parsed = text ? JSON.parse(text) : null; } catch { parsed = text; }
    if (!resp.ok) {
      const msg = (parsed && (parsed.msg || parsed.error_description || parsed.message || parsed.error)) || `Supabase error (${resp.status})`;
      throw new Error(msg);
    }
    return parsed;
  }

  async function sbSignIn(email, password) {
    const data = await sbFetch("/auth/v1/token?grant_type=password", {
      method: "POST",
      body: { email, password },
      auth: false,
    });
    saveSbSession(data);
    await sbRefreshGroups();
    renderDrawer();
    showToast(`Signed in as ${data.user?.email || email}`);
  }

  async function sbSignUp(email, password) {
    const data = await sbFetch("/auth/v1/signup", {
      method: "POST",
      body: { email, password },
      auth: false,
    });
    if (data?.access_token) {
      saveSbSession(data);
      await sbRefreshGroups();
      showToast("Account created and signed in!");
    } else {
      $("sb-auth-msg").textContent = "Sign-up submitted! Check your email to confirm, then sign in.";
    }
    renderDrawer();
  }

  async function sbRefreshGroups() {
    if (!state.config.supabase_configured || !state.sbSession?.access_token) {
      state.sbGroups = [];
      return;
    }
    try {
      const rows = await sbFetch("/rest/v1/groups?select=id,name,slug,invite_code,owner_id&order=created_at.desc");
      state.sbGroups = Array.isArray(rows) ? rows : [];
    } catch {
      state.sbGroups = [];
    }
    renderGroupSelect();
    renderGroupsList();
  }

  async function sbCreateGroup(name) {
    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48) + "-" + Math.random().toString(36).slice(2, 6);
    await sbFetch("/rest/v1/groups", {
      method: "POST",
      headers: { Prefer: "return=representation" },
      body: { name: name.trim(), slug, owner_id: state.sbSession.user.id },
    });
    await sbRefreshGroups();
    showToast(`Created invite-only group "${name.trim()}"`);
  }

  async function sbJoinGroup(inviteCode) {
    await sbFetch("/rest/v1/rpc/join_group_by_invite", {
      method: "POST",
      body: { code: inviteCode.trim() },
    });
    await sbRefreshGroups();
    showToast("Joined invite-only group!");
  }

  async function sbSyncSkillVisibility(skill, visibility, groupId) {
    if (!state.config.supabase_configured || !state.sbSession?.access_token) {
      return { share_url: "", remote_id: skill.remote_id || "" };
    }
    const userId = state.sbSession.user.id;
    const payload = {
      owner_id: userId,
      slug: skill.slug,
      category: skill.category,
      title: skill.name,
      description: skill.description || "",
      skill_markdown: skill.skill_markdown,
      metadata: skill.metadata || {},
      visibility,
      ymyl_flagged: Boolean(skill.ymyl_flagged),
    };
    const rows = await sbFetch("/rest/v1/skills?on_conflict=owner_id,slug", {
      method: "POST",
      headers: { Prefer: "resolution=merge-duplicates,return=representation" },
      body: payload,
    });
    const remote = Array.isArray(rows) ? rows[0] : rows;
    const remoteId = remote?.id || "";

    if (visibility === "group" && groupId && remoteId) {
      await sbFetch("/rest/v1/group_skills?on_conflict=group_id,skill_id", {
        method: "POST",
        headers: { Prefer: "resolution=merge-duplicates,return=minimal" },
        body: { group_id: groupId, skill_id: remoteId, shared_by: userId },
      });
    }

    const shareUrl = visibility === "public" && remoteId
      ? `${window.location.origin}/?share=${encodeURIComponent(remoteId)}`
      : "";
    return { share_url: shareUrl, remote_id: remoteId };
  }

  async function sbSubmitReport(remoteSkillId, reason, details) {
    if (!state.config.supabase_configured || !state.sbSession?.access_token || !remoteSkillId) {
      return false;
    }
    await sbFetch("/rest/v1/skill_reports", {
      method: "POST",
      headers: { Prefer: "return=representation" },
      body: {
        skill_id: remoteSkillId,
        reporter_id: state.sbSession.user.id,
        reason,
        details: (details || "").trim(),
        status: "open",
      },
    });
    return true;
  }

  async function maybeLoadSharedPublicSkill() {
    const params = new URLSearchParams(window.location.search);
    const shareId = params.get("share");
    if (!shareId || !state.config.supabase_configured) return;
    try {
      const rows = await sbFetch(
        `/rest/v1/skills?id=eq.${encodeURIComponent(shareId)}&visibility=eq.public&select=id,slug,category,title,description,skill_markdown,curator_verified,ymyl_flagged,updated_at`,
        { auth: false }
      );
      if (Array.isArray(rows) && rows.length > 0) {
        const s = rows[0];
        state.sharedSkill = s;
        $("shared-title").textContent = s.title || s.slug;
        $("shared-meta").textContent = `Category: ${s.category} · Updated: ${s.updated_at || ""}`;
        $("shared-curator-badge").classList.toggle("hidden", !s.curator_verified);
        const ymylBanner = $("shared-ymyl-banner");
        if (s.ymyl_flagged) {
          ymylBanner.textContent = "High-Stakes (YMYL) Non-Advice Notice: This skill touches regulated medical, legal, or financial topics and is NOT professional advice.";
          ymylBanner.classList.remove("hidden");
        } else {
          ymylBanner.classList.add("hidden");
        }
        $("shared-markdown").textContent = s.skill_markdown;
        $("shared-view-panel").classList.remove("hidden");
        $("ingest-panel").classList.add("hidden");
      }
    } catch (err) {
      showToast(`Could not load shared skill: ${err.message}`);
    }
  }

  // ---------------------------------------------------------------------------
  // Rendering
  // ---------------------------------------------------------------------------

  function renderModeUI() {
    const pill = $("btn-mode-pill");
    const label = $("mode-label");
    if (state.config.supabase_configured) {
      pill.classList.remove("mode-local");
      pill.classList.add("mode-supabase");
      label.textContent = state.sbSession?.user?.email ? `Supabase · ${state.sbSession.user.email.split("@")[0]}` : "Supabase Ready";
      $("local-banner").classList.add("hidden");
    } else {
      pill.classList.add("mode-local");
      pill.classList.remove("mode-supabase");
      label.textContent = "Local Mode";
      if (!sessionStorage.getItem("skill_base_banner_dismissed")) {
        $("local-banner").classList.remove("hidden");
      }
    }
    renderDrawer();
  }

  function renderDrawer() {
    if (state.config.supabase_configured) {
      $("drawer-local-mode").classList.add("hidden");
      $("drawer-supabase-mode").classList.remove("hidden");
      $("sb-url-display").textContent = state.config.supabase_url;
      if (state.sbSession?.user) {
        $("sb-auth-form").classList.add("hidden");
        $("sb-account-panel").classList.remove("hidden");
        $("sb-user-email").textContent = state.sbSession.user.email || state.sbSession.user.id;
      } else {
        $("sb-auth-form").classList.remove("hidden");
        $("sb-account-panel").classList.add("hidden");
      }
      renderGroupsList();
    } else {
      $("drawer-local-mode").classList.remove("hidden");
      $("drawer-supabase-mode").classList.add("hidden");
    }
  }

  function renderGroupsList() {
    const el = $("sb-groups-list");
    if (!state.sbGroups.length) {
      el.innerHTML = `<p class="muted small">No groups yet. Create one to invite friends.</p>`;
      return;
    }
    el.innerHTML = state.sbGroups.map((g) => `
      <div class="group-card">
        <div class="group-card-head">
          <strong>${escapeHtml(g.name)}</strong>
          <button class="btn btn-ghost btn-xs" data-copy-invite="${escapeHtml(g.invite_code)}" type="button">Copy Invite Code</button>
        </div>
        <div class="small muted">Code: <code>${escapeHtml(g.invite_code)}</code></div>
      </div>
    `).join("");
    el.querySelectorAll("[data-copy-invite]").forEach((btn) => {
      btn.addEventListener("click", () => {
        navigator.clipboard.writeText(btn.dataset.copyInvite);
        showToast("Invite code copied!");
      });
    });
  }

  function renderGroupSelect() {
    const sel = $("group-select");
    const vis = $("visibility-select").value;
    if (vis !== "group") {
      sel.classList.add("hidden");
      return;
    }
    sel.classList.remove("hidden");
    if (!state.sbGroups.length) {
      sel.innerHTML = `<option value="">Local group label (configure Supabase for invites)</option>`;
      return;
    }
    const current = state.activeSkill?.group_id || "";
    sel.innerHTML = state.sbGroups
      .map((g) => `<option value="${escapeHtml(g.id)}" ${g.id === current ? "selected" : ""}>${escapeHtml(g.name)}</option>`)
      .join("");
  }

  function renderCategoryFilters() {
    const wrap = $("category-filters");
    const datalist = $("category-datalist");
    const allCats = ["", ...state.categories];
    wrap.innerHTML = allCats
      .map((cat) => {
        const label = cat || "All";
        const active = state.activeCategory === cat ? "active" : "";
        return `<button class="chip ${active}" data-cat="${escapeHtml(cat)}" type="button">${escapeHtml(label)}</button>`;
      })
      .join("");
    wrap.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeCategory = btn.dataset.cat;
        refreshSkillList();
      });
    });
    datalist.innerHTML = state.categories.map((c) => `<option value="${escapeHtml(c)}"></option>`).join("");
  }

  function visibilityBadgeClass(vis) {
    if (vis === "public") return "badge-public";
    if (vis === "group") return "badge-group";
    return "badge-private";
  }

  function visibilityLabel(vis) {
    if (vis === "public") return "Public";
    if (vis === "group") return "Group";
    return "Private";
  }

  function renderSkillList() {
    const listEl = $("skill-list");
    if (!state.skills.length) {
      listEl.innerHTML = `<div class="muted small" style="padding: 12px;">No matching skills found.</div>`;
      if (!state.activeSkill) $("empty-state").classList.remove("hidden");
      return;
    }
    $("empty-state").classList.add("hidden");
    listEl.innerHTML = state.skills
      .map((s) => {
        const active = state.activeSkill?.slug === s.slug ? "active" : "";
        const vc = s.verification_counts || { verified: 0, partial: 0, unverified: 0 };
        const overall = s.verification_status || "unverified";
        const curatorBadge = s.curator_verified
          ? `<span class="badge badge-curator-verified">★ Curator Verified</span>`
          : "";
        const ymylBadge = s.ymyl_flagged
          ? `<span class="badge badge-ymyl">YMYL</span>`
          : "";
        return `
          <button class="skill-item ${active}" data-slug="${escapeHtml(s.slug)}" type="button" role="option" aria-selected="${!!active}">
            <div class="skill-item-top">
              <span class="skill-item-name">${escapeHtml(s.name)}</span>
              <span class="badge ${visibilityBadgeClass(s.visibility)}">${visibilityLabel(s.visibility)}</span>
            </div>
            <div class="skill-item-cat">${escapeHtml(s.category)}</div>
            <div class="skill-item-meta">
              ${curatorBadge}
              <span class="badge ${statusBadgeClass(overall)}">${escapeHtml(overall)}</span>
              ${ymylBadge}
              <span>${s.step_count} steps</span>
              <span>${s.source_count} src</span>
              <span style="color: var(--verified-fg)">✓${vc.verified}</span>
              ${vc.partial ? `<span style="color: var(--partial-fg)">◐${vc.partial}</span>` : ""}
            </div>
          </button>
        `;
      })
      .join("");

    listEl.querySelectorAll(".skill-item").forEach((btn) => {
      btn.addEventListener("click", () => selectSkill(btn.dataset.slug));
    });
  }

  function tagBadgeClass(tag) {
    if (tag === "EXECUTE") return "badge-execute";
    if (tag === "DECIDE") return "badge-decide";
    return "badge-handoff";
  }

  function statusBadgeClass(status) {
    if (status === "verified") return "badge-verified";
    if (status === "partial") return "badge-partial";
    return "badge-unverified";
  }

  function renderSteps() {
    const skill = state.activeSkill;
    if (!skill) return;
    const steps = (skill.steps || []).filter(
      (s) => state.activeStepFilter === "ALL" || s.tag === state.activeStepFilter
    );
    const container = $("steps-container");
    if (!steps.length) {
      container.innerHTML = `<div class="card muted small">No steps match this filter.</div>`;
      return;
    }

    container.innerHTML = steps
      .map((step) => {
        const provHtml = (step.provenance || [])
          .map((p) => {
            if (p.youtube_url) {
              return `<a class="ts-link" href="${escapeHtml(p.youtube_url)}" target="_blank" rel="noopener" title="Open YouTube at ${escapeHtml(p.timestamp)}">▶ ${escapeHtml(p.video_id)}@${escapeHtml(p.timestamp)}</a>`;
            }
            return `<span class="ts-plain">${escapeHtml(p.raw)}</span>`;
          })
          .join("");

        const cmdText = (step.commands || []).join("\n");
        const cmdHtml = cmdText
          ? `<div class="cmd-wrap"><code>${escapeHtml(cmdText)}</code><button class="btn btn-ghost btn-xs cmd-copy-btn" data-copy-cmd="${escapeHtml(cmdText)}" type="button">Copy</button></div>`
          : "";
        const detailsHtml = step.details ? `<div class="small muted">${escapeHtml(step.details)}</div>` : "";
        const noteHtml = step.verification_note
          ? `<div class="step-note">Verification: ${escapeHtml(step.verification_note)}</div>`
          : "";

        return `
          <article class="step-card">
            <div class="step-head">
              <div class="step-badges">
                <span class="step-num">#${step.index}</span>
                <span class="badge ${tagBadgeClass(step.tag)}">[${escapeHtml(step.tag)}]</span>
                <span class="badge ${statusBadgeClass(step.status)}">${escapeHtml(step.status)}</span>
              </div>
              <div class="step-prov">${provHtml}</div>
            </div>
            <div class="step-summary">${escapeHtml(step.summary)}</div>
            ${cmdHtml}
            ${detailsHtml}
            ${noteHtml}
          </article>
        `;
      })
      .join("");

    container.querySelectorAll("[data-copy-cmd]").forEach((btn) => {
      btn.addEventListener("click", () => {
        navigator.clipboard.writeText(btn.dataset.copyCmd);
        showToast("Command copied!");
      });
    });
  }

  function renderReferences() {
    const skill = state.activeSkill;
    if (!skill) return;
    const refs = skill.references || [];
    $("ref-count-pill").textContent = String(refs.length);
    const listEl = $("refs-list");
    if (!refs.length) {
      listEl.innerHTML = `<p class="muted small">No reference files.</p>`;
      return;
    }
    listEl.innerHTML = refs
      .map((r) => `<button class="ref-btn" data-ref="${escapeHtml(r)}" type="button">${escapeHtml(r)}</button>`)
      .join("");
    listEl.querySelectorAll(".ref-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        listEl.querySelectorAll(".ref-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const refPath = btn.dataset.ref;
        const url = apiUrl(`/api/skills/${encodeURIComponent(skill.slug)}/references/${refPath.split("/").map(encodeURIComponent).join("/")}`);
        const viewer = $("ref-viewer");
        if (/\.(png|jpe?g|webp|gif)$/i.test(refPath)) {
          viewer.innerHTML = `<div class="small muted" style="margin-bottom:8px;">references/${escapeHtml(refPath)}</div><img src="${escapeHtml(url)}" alt="${escapeHtml(refPath)}" />`;
        } else {
          try {
            const resp = await fetch(url);
            const text = await resp.text();
            viewer.innerHTML = `<div class="small muted" style="margin-bottom:8px;">references/${escapeHtml(refPath)}</div><pre class="code-block">${escapeHtml(text)}</pre>`;
          } catch (err) {
            viewer.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
          }
        }
      });
    });
  }

  function renderSkillDetail() {
    const skill = state.activeSkill;
    if (!skill) {
      $("skill-detail").classList.add("hidden");
      return;
    }
    $("skill-detail").classList.remove("hidden");
    $("btn-close-ingest").classList.remove("hidden");

    $("detail-category").textContent = skill.category;
    const visPill = $("detail-visibility-pill");
    visPill.className = `badge ${visibilityBadgeClass(skill.visibility)}`;
    visPill.textContent = visibilityLabel(skill.visibility);

    $("detail-curator-badge").classList.toggle("hidden", !skill.curator_verified);

    const overallStatus = skill.verification_status || "unverified";
    const overallPill = $("detail-overall-verif");
    overallPill.className = `badge ${statusBadgeClass(overallStatus)}`;
    overallPill.textContent = overallStatus;

    const extBadge = $("detail-extractor-badge");
    if (state.lastIngestMeta && state.lastIngestMeta.slug === skill.slug) {
      const kfCount = Number(state.lastIngestMeta.keyframes_attached || 0);
      extBadge.textContent = `Extractor: ${state.lastIngestMeta.extractor_used} · ${kfCount} keyframes`;
      extBadge.classList.remove("hidden");
    } else {
      extBadge.textContent = "";
      extBadge.classList.add("hidden");
    }

    $("detail-ymyl-badge").classList.toggle("hidden", !skill.ymyl_flagged);
    const ymylBanner = $("ymyl-warning-banner");
    if (skill.ymyl_flagged && skill.ymyl_warning_banner) {
      ymylBanner.textContent = skill.ymyl_warning_banner;
      ymylBanner.classList.remove("hidden");
    } else {
      ymylBanner.textContent = "";
      ymylBanner.classList.add("hidden");
    }

    $("btn-report-skill").classList.toggle("hidden", skill.visibility !== "public");
    $("visibility-error").classList.add("hidden");
    $("visibility-error").textContent = "";

    $("detail-updated").textContent = skill.updated_at ? `Updated ${skill.updated_at}` : "";
    $("detail-name").textContent = skill.name;
    $("detail-description").textContent = skill.description || "";

    const enc = encodeURIComponent(skill.slug);
    $("btn-download-md").href = apiUrl(`/api/skills/${enc}/raw?download=1`);
    $("btn-download-md").setAttribute("download", `${skill.slug}-SKILL.md`);
    $("btn-export-zip").href = apiUrl(`/api/skills/${enc}/export.zip`);
    $("btn-package-gh").href = apiUrl(`/api/skills/${enc}/package.zip`);

    $("visibility-select").value = skill.visibility || "private";
    renderGroupSelect();

    if (skill.share_url) {
      $("share-link-wrap").classList.remove("hidden");
      $("share-link-anchor").href = skill.share_url;
    } else {
      $("share-link-wrap").classList.add("hidden");
    }

    $("detail-sources").innerHTML = (skill.sources || [])
      .map((src) => {
        const label = src.title || src.video_id || "Source";
        if (src.is_youtube && src.canonical_url) {
          return `<a class="source-pill" href="${escapeHtml(src.canonical_url)}" target="_blank" rel="noopener">▶ ${escapeHtml(label)}</a>`;
        }
        return `<span class="source-pill">📄 ${escapeHtml(label)}</span>`;
      })
      .join("");

    const vc = skill.verification_counts || { verified: 0, partial: 0, unverified: 0 };
    $("detail-verif-badges").innerHTML = `
      <span class="badge badge-verified">${vc.verified} verified</span>
      <span class="badge badge-partial">${vc.partial} partial</span>
      <span class="badge badge-unverified">${vc.unverified} unverified</span>
    `;

    $("raw-markdown").textContent = skill.skill_markdown || "";
    renderSteps();
    renderReferences();
    renderSkillList();
  }

  // ---------------------------------------------------------------------------
  // Data Loading & Actions
  // ---------------------------------------------------------------------------

  async function refreshSkillList(selectSlug = null) {
    const params = new URLSearchParams();
    if (state.activeCategory) params.set("category", state.activeCategory);
    if (state.activeVisibility) params.set("visibility", state.activeVisibility);
    if (state.searchQuery) params.set("q", state.searchQuery);
    const data = await apiJson(`/api/skills?${params.toString()}`);
    state.skills = data.skills || [];
    state.categories = data.categories || [];
    renderCategoryFilters();
    renderSkillList();

    if (selectSlug) {
      await selectSkill(selectSlug);
    } else if (!state.activeSkill && state.skills.length > 0) {
      await selectSkill(state.skills[0].slug);
    }
  }

  async function selectSkill(slug) {
    try {
      state.activeSkill = await apiJson(`/api/skills/${encodeURIComponent(slug)}`);
      $("ingest-panel").classList.add("hidden");
      renderSkillDetail();
    } catch (err) {
      showToast(err.message);
    }
  }

  async function handleIngestSubmit(ev) {
    ev.preventDefault();
    const errEl = $("ingest-error");
    const warnEl = $("ingest-warnings");
    const metaEl = $("ingest-result-meta");
    errEl.classList.add("hidden");
    warnEl.classList.add("hidden");
    metaEl.classList.add("hidden");
    metaEl.textContent = "";

    const category = $("ingest-category").value.trim();
    const ytUrl = $("ingest-url").value.trim();
    if (!category) {
      errEl.textContent = "Please enter or pick a canonical category (e.g. devops/git).";
      errEl.classList.remove("hidden");
      return;
    }
    if (!ytUrl && state.selectedFiles.length === 0) {
      errEl.textContent = "Paste a YouTube URL or attach a local video / transcript file.";
      errEl.classList.remove("hidden");
      return;
    }

    const form = new FormData();
    form.append("category", category);
    if (ytUrl) form.append("youtube_url", ytUrl);
    const titleVal = $("ingest-title").value.trim();
    if (titleVal) form.append("title", titleVal);
    form.append("verify", $("ingest-verify").checked ? "true" : "false");
    form.append("keep_video", $("ingest-keep-video").checked ? "true" : "false");

    const videoExts = /\.(mp4|webm|mkv|mov|m4v|avi)$/i;
    for (const file of state.selectedFiles) {
      if (videoExts.test(file.name)) form.append("video_file", file, file.name);
      else form.append("transcript_file", file, file.name);
    }

    const btn = $("btn-submit-ingest");
    const progWrap = $("ingest-progress");
    const progFill = $("ingest-progress-fill");
    const progText = $("ingest-progress-text");
    btn.disabled = true;
    progWrap.classList.remove("hidden");
    progFill.style.width = "10%";
    progText.textContent = "Submitting job...";

    try {
      const byokHeaders = getByokHeaders();
      const job = await apiJson("/api/ingest?async=1", {
        method: "POST",
        headers: byokHeaders,
        body: form,
      });
      const jobId = job.job_id;

      let finalJob = job;
      while (finalJob.status === "queued" || finalJob.status === "running") {
        progFill.style.width = `${finalJob.progress || 25}%`;
        progText.textContent = finalJob.message || "Processing...";
        await new Promise((r) => setTimeout(r, 350));
        finalJob = await apiJson(`/api/jobs/${encodeURIComponent(jobId)}`);
      }

      if (finalJob.status === "error") {
        throw new Error(finalJob.error || "Ingestion failed.");
      }

      progFill.style.width = "100%";
      progText.textContent = finalJob.message || "Done!";

      const res = finalJob.result;
      const extractorUsed = res?.extractor_used || "local";
      const keyframesAttached = Number(res?.keyframes_attached || 0);
      state.lastIngestMeta = {
        slug: res?.skill?.slug || "",
        extractor_used: extractorUsed,
        keyframes_attached: keyframesAttached,
      };
      metaEl.textContent = `Extractor used: ${extractorUsed} · Keyframes attached: ${keyframesAttached}`;
      metaEl.classList.remove("hidden");

      if (res?.warnings?.length) {
        warnEl.textContent = res.warnings.join(" | ");
        warnEl.classList.remove("hidden");
      }

      state.selectedFiles = [];
      renderSelectedFiles();
      $("ingest-url").value = "";
      $("ingest-title").value = "";

      await refreshSkillList(res.skill.slug);
      showToast(
        `${res.merged ? "Merged into" : "Created"} ${res.skill.name} (${extractorUsed}, ${keyframesAttached} keyframes)`
      );
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
    }
  }

  function renderSelectedFiles() {
    const el = $("selected-files");
    if (!state.selectedFiles.length) {
      el.innerHTML = "";
      return;
    }
    el.innerHTML = state.selectedFiles
      .map((f, idx) => `<span class="badge badge-cat">${escapeHtml(f.name)} <button type="button" data-rm-file="${idx}" style="background:none;border:0;color:inherit;cursor:pointer;">✕</button></span>`)
      .join("");
    el.querySelectorAll("[data-rm-file]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        state.selectedFiles.splice(Number(btn.dataset.rmFile), 1);
        renderSelectedFiles();
      });
    });
  }

  function openDrawer() {
    $("drawer-backdrop").classList.remove("hidden");
    $("sharing-drawer").classList.remove("hidden");
  }

  function closeDrawer() {
    $("drawer-backdrop").classList.add("hidden");
    $("sharing-drawer").classList.add("hidden");
  }

  function openReportModal(target) {
    state.reportTarget = target;
    $("report-target-label").textContent = `Flagging "${target.title || target.slug}" (${target.category || "public skill"})`;
    $("report-reason").value = "inaccurate";
    $("report-details").value = "";
    $("report-error").classList.add("hidden");
    $("report-error").textContent = "";
    $("report-modal-backdrop").classList.remove("hidden");
    $("report-modal").classList.remove("hidden");
  }

  function closeReportModal() {
    state.reportTarget = null;
    $("report-modal-backdrop").classList.add("hidden");
    $("report-modal").classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // Event Wiring
  // ---------------------------------------------------------------------------

  function bindEvents() {
    $("btn-open-ingest").addEventListener("click", () => {
      $("ingest-panel").classList.remove("hidden");
      $("ingest-url").focus();
    });
    $("btn-close-ingest").addEventListener("click", () => $("ingest-panel").classList.add("hidden"));
    $("btn-mode-pill").addEventListener("click", openDrawer);
    $("btn-byok-pill").addEventListener("click", openByokModal);
    $("btn-close-byok").addEventListener("click", closeByokModal);
    $("btn-cancel-byok").addEventListener("click", closeByokModal);
    $("byok-modal-backdrop").addEventListener("click", closeByokModal);
    $("byok-provider").addEventListener("change", (ev) => {
      updateByokPlaceholders(ev.target.value);
    });
    $("btn-byok-toggle-key").addEventListener("click", () => {
      const input = $("byok-api-key");
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      $("btn-byok-toggle-key").textContent = show ? "Hide" : "Show";
    });
    $("byok-form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      saveByokSettings({
        provider: $("byok-provider").value,
        apiKey: $("byok-api-key").value,
        model: $("byok-model").value,
        baseUrl: $("byok-base-url").value,
      });
      closeByokModal();
      showToast(state.byok.apiKey ? `Saved ${byokStatusLabel()} settings locally` : "Switched to Local Mode (Free)");
    });
    $("btn-byok-clear").addEventListener("click", () => {
      clearByokSettings();
      showToast("API key cleared — using Local Mode (Free)");
    });
    $("btn-banner-setup").addEventListener("click", openDrawer);
    $("btn-banner-dismiss").addEventListener("click", () => {
      sessionStorage.setItem("skill_base_banner_dismissed", "1");
      $("local-banner").classList.add("hidden");
    });
    $("btn-close-drawer").addEventListener("click", closeDrawer);
    $("drawer-backdrop").addEventListener("click", closeDrawer);

    $("search-input").addEventListener("input", (ev) => {
      state.searchQuery = ev.target.value;
      clearTimeout(bindEvents._st);
      bindEvents._st = setTimeout(() => refreshSkillList(), 180);
    });

    document.querySelectorAll("#visibility-filters [data-vis]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#visibility-filters [data-vis]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.activeVisibility = btn.dataset.vis || "";
        refreshSkillList();
      });
    });

    // Dropzone
    const dz = $("dropzone");
    const fileInput = $("ingest-file");
    dz.addEventListener("click", () => fileInput.click());
    dz.addEventListener("dragover", (ev) => { ev.preventDefault(); dz.classList.add("dragover"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (ev) => {
      ev.preventDefault();
      dz.classList.remove("dragover");
      if (ev.dataTransfer?.files?.length) {
        state.selectedFiles.push(...Array.from(ev.dataTransfer.files));
        renderSelectedFiles();
      }
    });
    fileInput.addEventListener("change", () => {
      if (fileInput.files?.length) {
        state.selectedFiles.push(...Array.from(fileInput.files));
        renderSelectedFiles();
        fileInput.value = "";
      }
    });

    $("ingest-form").addEventListener("submit", handleIngestSubmit);

    // Skill actions
    $("btn-copy-md").addEventListener("click", () => {
      if (!state.activeSkill) return;
      navigator.clipboard.writeText(state.activeSkill.skill_markdown || "");
      showToast("SKILL.md copied to clipboard!");
    });

    $("btn-copy-shared").addEventListener("click", () => {
      navigator.clipboard.writeText($("shared-markdown").textContent || "");
      showToast("Shared SKILL.md copied!");
    });
    $("btn-close-shared").addEventListener("click", () => {
      $("shared-view-panel").classList.add("hidden");
      history.replaceState({}, "", "/");
    });

    $("btn-verify-skill").addEventListener("click", async () => {
      if (!state.activeSkill) return;
      const btn = $("btn-verify-skill");
      btn.disabled = true;
      btn.textContent = "Verifying...";
      try {
        const res = await apiJson(`/api/skills/${encodeURIComponent(state.activeSkill.slug)}/verify`, { method: "POST" });
        state.activeSkill = res.skill;
        renderSkillDetail();
        showToast(`Verified: ${res.verification.verified_count} ✓ · ${res.verification.partial_count} partial · ${res.verification.unverified_count} unverified`);
      } catch (err) {
        showToast(`Verification failed: ${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "Verify";
      }
    });

    // Visibility & Guardrails Pre-Publish Gate + Supabase Sync
    $("visibility-select").addEventListener("change", renderGroupSelect);
    $("btn-save-visibility").addEventListener("click", async () => {
      if (!state.activeSkill) return;
      const visibility = $("visibility-select").value;
      const groupId = visibility === "group" ? $("group-select").value : "";
      const errEl = $("visibility-error");
      errEl.classList.add("hidden");
      errEl.textContent = "";
      try {
        // Run local pre-publish quality gate & YMYL checks FIRST before any remote sync
        let res = await apiJson(`/api/skills/${encodeURIComponent(state.activeSkill.slug)}/visibility`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            visibility,
            group_id: groupId,
            share_url: state.activeSkill.share_url || "",
            remote_id: state.activeSkill.remote_id || "",
          }),
        });

        // After passing guardrails, sync to Supabase if configured & authenticated
        if (state.config.supabase_configured && state.sbSession?.access_token) {
          const syncInfo = await sbSyncSkillVisibility(res.skill, visibility, groupId);
          if (syncInfo.share_url || syncInfo.remote_id) {
            res = await apiJson(`/api/skills/${encodeURIComponent(res.skill.slug)}/visibility`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                visibility,
                group_id: groupId,
                share_url: syncInfo.share_url,
                remote_id: syncInfo.remote_id,
              }),
            });
          }
        } else if (visibility !== "private" && state.config.supabase_configured) {
          showToast("Saved locally. Sign in via Sharing drawer to publish to Supabase.");
        }

        state.activeSkill = res.skill;
        renderSkillDetail();
        await refreshSkillList(res.skill.slug);
        showToast(`Visibility updated to ${visibilityLabel(visibility)}`);
      } catch (err) {
        // Revert selector back to saved visibility on guardrail block (HTTP 400)
        $("visibility-select").value = state.activeSkill.visibility || "private";
        renderGroupSelect();
        const details = Array.isArray(err.data?.errors) && err.data.errors.length
          ? err.data.errors.join(" ")
          : err.message;
        errEl.textContent = details;
        errEl.classList.remove("hidden");
        showToast(`Blocked: ${details}`);
      }
    });

    // Report / Flag modal & submission (Supabase or local preview/mock fallback)
    $("btn-report-skill").addEventListener("click", () => {
      if (!state.activeSkill) return;
      openReportModal({
        slug: state.activeSkill.slug,
        title: state.activeSkill.name,
        category: state.activeSkill.category,
        remote_id: state.activeSkill.remote_id || "",
        isLocal: true,
      });
    });
    $("btn-report-shared").addEventListener("click", () => {
      if (!state.sharedSkill) return;
      openReportModal({
        slug: state.sharedSkill.slug,
        title: state.sharedSkill.title || state.sharedSkill.slug,
        category: state.sharedSkill.category,
        remote_id: state.sharedSkill.id || "",
        isLocal: false,
      });
    });
    $("btn-close-report").addEventListener("click", closeReportModal);
    $("btn-cancel-report").addEventListener("click", closeReportModal);
    $("report-modal-backdrop").addEventListener("click", closeReportModal);

    $("report-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const target = state.reportTarget;
      if (!target) return;
      const reason = $("report-reason").value;
      const details = $("report-details").value.trim();
      const errEl = $("report-error");
      errEl.classList.add("hidden");
      errEl.textContent = "";

      try {
        let submittedRemote = false;
        if (state.config.supabase_configured && state.sbSession?.access_token && target.remote_id) {
          submittedRemote = await sbSubmitReport(target.remote_id, reason, details);
        }

        if (target.isLocal) {
          const res = await apiJson(`/api/skills/${encodeURIComponent(target.slug)}/report`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              reason,
              details,
              reporter: state.sbSession?.user?.email || "local-user",
            }),
          });
          showToast(submittedRemote ? "Report submitted to Supabase moderation queue." : (res.message || "Report recorded."));
        } else if (submittedRemote) {
          showToast("Report submitted to Supabase moderation queue.");
        } else {
          throw new Error("Sign in via the Sharing drawer to report a remote Supabase skill.");
        }
        closeReportModal();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    $("btn-copy-share-link").addEventListener("click", () => {
      if (!state.activeSkill?.share_url) return;
      navigator.clipboard.writeText(state.activeSkill.share_url);
      showToast("Share link copied!");
    });

    // Tabs
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        const name = tab.dataset.tab;
        state.activeTab = name;
        ["structured", "raw", "references"].forEach((k) => {
          $(`tab-${k}`).classList.toggle("hidden", k !== name);
        });
      });
    });

    // Step tag filters
    document.querySelectorAll("[data-step-tag]").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll("[data-step-tag]").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        state.activeStepFilter = chip.dataset.stepTag;
        renderSteps();
      });
    });

    // Supabase drawer forms
    $("sb-auth-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      $("sb-auth-msg").textContent = "";
      try {
        await sbSignIn($("sb-email").value.trim(), $("sb-password").value);
        renderModeUI();
      } catch (err) {
        $("sb-auth-msg").textContent = err.message;
      }
    });
    $("btn-sb-signup").addEventListener("click", async () => {
      $("sb-auth-msg").textContent = "";
      try {
        await sbSignUp($("sb-email").value.trim(), $("sb-password").value);
        renderModeUI();
      } catch (err) {
        $("sb-auth-msg").textContent = err.message;
      }
    });
    $("btn-sb-signout").addEventListener("click", () => {
      saveSbSession(null);
      state.sbGroups = [];
      renderModeUI();
      renderGroupSelect();
      showToast("Signed out");
    });
    $("sb-create-group-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await sbCreateGroup($("sb-group-name").value);
        $("sb-group-name").value = "";
      } catch (err) {
        showToast(err.message);
      }
    });
    $("sb-join-group-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await sbJoinGroup($("sb-invite-code").value);
        $("sb-invite-code").value = "";
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  async function init() {
    bindEvents();
    loadByokSettings();
    renderByokUI();
    loadSbSession();
    try {
      state.config = await apiJson("/api/config");
    } catch {
      state.config = { mode: "local", supabase_configured: false };
    }
    renderModeUI();
    if (state.config.supabase_configured && state.sbSession?.access_token) {
      await sbRefreshGroups();
    }
    await maybeLoadSharedPublicSkill();
    await refreshSkillList();
  }

  init();
})();
