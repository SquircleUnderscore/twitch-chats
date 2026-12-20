const ICON_MOON = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>`;
const ICON_SUN = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>`;
const ICON_FLAG = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" x2="4" y1="22" y2="15"/></svg>`;
const ICON_CHECK = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>`;

const state = {
  q: "",
  streamer: "",
  status: "all",
  year: "",
  sort: "newest",
  page: 1,
  perPage: 24,
  view: localStorage.getItem("public_vod_view") || "grid",
  meta: null,
  searchTimer: null,
  activeReqVideoId: null,
};

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtDur(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  if (!s) return "";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function fmtCountdown(daysLeft) {
  if (daysLeft === null || daysLeft === undefined) return "";
  if (daysLeft <= 0) return "expiré ?";
  if (daysLeft >= 1) return `~${Math.ceil(daysLeft)}j`;
  return `~${Math.max(1, Math.ceil(daysLeft * 24))}h`;
}

function showToast(msg, kind = "ok") {
  const area = document.getElementById("toast-area");
  const el = document.createElement("div");
  el.className = `toast ${kind === "error" ? "toast-error" : "toast-ok"}`;
  el.textContent = msg;
  area.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

function applyTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", t);
  const btn = document.getElementById("theme-toggle");
  if (btn) {
    btn.innerHTML = t === "dark" ? ICON_SUN : ICON_MOON;
    btn.title = t === "dark" ? "Passer au thème clair" : "Passer au thème sombre";
  }
  localStorage.setItem("public_theme", t);
}

function applyView(view) {
  state.view = view === "list" ? "list" : "grid";
  localStorage.setItem("public_vod_view", state.view);
  const container = document.getElementById("vods-container");
  container.className = state.view === "list" ? "vod-list" : "vod-grid";
  document.getElementById("view-grid-btn").classList.toggle("active", state.view === "grid");
  document.getElementById("view-list-btn").classList.toggle("active", state.view === "list");
}

function renderMeta(meta) {
  state.meta = meta;

  const gpLink = document.getElementById("general-playlist-link");
  if (meta.general_playlist_url) {
    gpLink.href = meta.general_playlist_url;
    gpLink.classList.remove("hidden");
  }

  const chatLink = document.getElementById("chat-repo-link");
  if (meta.chat_repo_url) {
    chatLink.href = meta.chat_repo_url;
    chatLink.classList.remove("hidden");
  }

  const liveStreamers = (meta.streamers || []).filter(s => s.is_live);
  const livePill = document.getElementById("header-live-pill");
  const liveStrip = document.getElementById("live-strip");
  if (liveStreamers.length > 0) {
    document.getElementById("header-live-count").textContent = `${liveStreamers.length} live`;
    livePill.classList.remove("hidden");
    liveStrip.classList.remove("hidden");
    document.getElementById("live-strip-items").innerHTML = liveStreamers.map(s => `
      <a class="live-chip" href="https://www.twitch.tv/${encodeURIComponent(s.name)}" target="_blank" rel="noopener">
        <span class="color-dot" style="background:${esc(s.text_color)}"></span>
        <strong>${esc(s.name)}</strong>
        ${s.live_title ? `<span class="live-chip-title">${esc(s.live_title)}</span>` : ""}
      </a>
    `).join("");
  } else {
    livePill.classList.add("hidden");
    liveStrip.classList.add("hidden");
  }

  const chipsEl = document.getElementById("streamer-chips");
  const allChip = `<button type="button" class="streamer-chip ${state.streamer === "" ? "active" : ""}" data-streamer="">
    <span>Tous</span>
    <span class="chip-count">${meta.total_vods ?? 0}</span>
  </button>`;
  const sChips = (meta.streamers || []).map(s => `
    <button type="button" class="streamer-chip ${state.streamer === s.name ? "active" : ""}" data-streamer="${esc(s.name)}">
      <span class="color-dot" style="background:${esc(s.text_color)}"></span>
      <span>${esc(s.name)}</span>
      <span class="chip-count">${s.vod_count ?? 0}</span>
    </button>
  `).join("");
  chipsEl.innerHTML = allChip + sChips;
  chipsEl.querySelectorAll(".streamer-chip").forEach(btn => {
    btn.addEventListener("click", () => {
      state.streamer = btn.dataset.streamer || "";
      state.page = 1;
      chipsEl.querySelectorAll(".streamer-chip").forEach(b => b.classList.toggle("active", b === btn));
      loadVods();
    });
  });

  const yearSel = document.getElementById("filter-year");
  const curYear = state.year;
  yearSel.innerHTML = `<option value="">Toutes années</option>` + (meta.available_years || []).map(y =>
    `<option value="${esc(y)}" ${curYear === y ? "selected" : ""}>${esc(y)}</option>`
  ).join("");
}

function renderSkeletons() {
  const container = document.getElementById("vods-container");
  container.innerHTML = Array.from({ length: 8 }).map(() => `<div class="skeleton"></div>`).join("");
}

function renderVods(data) {
  const container = document.getElementById("vods-container");
  const emptyEl = document.getElementById("empty-state");
  const pagEl = document.getElementById("pagination");
  const countEl = document.getElementById("results-count");

  const total = data.total || 0;
  countEl.textContent = total === 1 ? "1 VOD" : `${total.toLocaleString("fr-FR")} VODs`;

  if (!data.items || data.items.length === 0) {
    container.innerHTML = "";
    emptyEl.classList.remove("hidden");
    pagEl.classList.add("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  container.innerHTML = data.items.map(v => {
    const dur = fmtDur(v.duration_seconds);
    const links = [];

    if (v.is_blocked) {
      links.push(`<a class="pill-link pill-yt" href="${esc(v.yt_url)}" target="_blank" rel="noopener" title="${esc(v.block_reason || 'Bloqué par les ayants droit')}">YouTube (bloqué)</a>`);
    } else {
      links.push(`<a class="pill-link pill-yt" href="${esc(v.yt_url)}" target="_blank" rel="noopener">YouTube</a>`);
    }
    if (v.transferit_url) {
      const cd = fmtCountdown(v.transferit_days_left);
      links.push(`<a class="pill-link pill-ti" href="${esc(v.transferit_url)}" target="_blank" rel="noopener" title="Miroir Transfer.it (estimation sans téléchargement)">Transfer.it${cd ? ` (${esc(cd)})` : ""}</a>`);
    }
    if (v.buzzheavier_url) {
      const cd = fmtCountdown(v.buzzheavier_days_left);
      links.push(`<a class="pill-link pill-bh" href="${esc(v.buzzheavier_url)}" target="_blank" rel="noopener" title="Miroir Buzzheavier (estimation sans téléchargement)">Buzzheavier${cd ? ` (${esc(cd)})` : ""}</a>`);
    }
    if (v.gofile_url) {
      const cd = fmtCountdown(v.gofile_days_left);
      links.push(`<a class="pill-link pill-gf" href="${esc(v.gofile_url)}" target="_blank" rel="noopener" title="Miroir Gofile (estimation sans téléchargement)">Gofile${cd ? ` (${esc(cd)})` : ""}</a>`);
    }
    if (v.chat_gh_url) {
      links.push(`<a class="pill-link pill-chat" href="${esc(v.chat_gh_url)}" target="_blank" rel="noopener" title="Télécharger l'archive chat (.json.gz)">Chat</a>`);
    }

    let reqHtml = "";
    const vidAttr = esc(v.yt_video_id);
    const titleAttr = esc(v.title);
    const streamerAttr = esc(v.streamer);
    const reasonDef = v.is_blocked
      ? (v.transferit_url || v.buzzheavier_url || v.gofile_url ? "mirror_expired" : "blocked_no_mirror")
      : "other";

    if (v.has_open_request) {
      reqHtml = `<button type="button" class="req-btn req-btn-done" disabled>${ICON_CHECK} Demandé</button>`;
    } else if (v.is_blocked || v.mirrors_likely_expired) {
      reqHtml = `<button type="button" class="req-btn req-btn-prominent" data-req-id="${vidAttr}" data-req-title="${titleAttr}" data-req-streamer="${streamerAttr}" data-req-reason="${reasonDef}">${ICON_FLAG} Request</button>`;
    } else {
      reqHtml = `<button type="button" class="req-btn" data-req-id="${vidAttr}" data-req-title="${titleAttr}" data-req-streamer="${streamerAttr}" data-req-reason="${reasonDef}" title="Signaler un problème">${ICON_FLAG} Request</button>`;
    }

    return `<article class="vod-card">
      <a class="vod-thumb-link" href="${esc(v.yt_url)}" target="_blank" rel="noopener">
        <img class="vod-thumb" src="${esc(v.thumbnail_url)}" alt="${titleAttr}" loading="lazy" decoding="async" />
        ${v.is_blocked ? `<span class="thumb-blocked">BLOQUÉ</span>` : ""}
        ${dur ? `<span class="thumb-duration">${esc(dur)}</span>` : ""}
      </a>
      <div class="vod-body">
        <div class="vod-meta">
          <span class="vod-streamer">
            <span class="color-dot" style="background:${esc(v.streamer_color)}"></span>
            ${esc(v.streamer)}
          </span>
          <span class="vod-date">${esc(v.date_str || "")}</span>
        </div>
        <h2 class="vod-title"><a href="${esc(v.yt_url)}" target="_blank" rel="noopener">${esc(v.title)}</a></h2>
        <div class="vod-footer">
          <div class="vod-links">${links.join("")}</div>
          ${reqHtml}
        </div>
      </div>
    </article>`;
  }).join("");

  container.querySelectorAll("[data-req-id]").forEach(btn => {
    btn.addEventListener("click", () => {
      openRequestModal(
        btn.dataset.reqId,
        btn.dataset.reqStreamer,
        btn.dataset.reqTitle,
        btn.dataset.reqReason
      );
    });
  });

  if (data.total_pages > 1) {
    pagEl.classList.remove("hidden");
    document.getElementById("page-info").textContent = `Page ${data.page} / ${data.total_pages}`;
    document.getElementById("page-prev").disabled = data.page <= 1;
    document.getElementById("page-next").disabled = data.page >= data.total_pages;
  } else {
    pagEl.classList.add("hidden");
  }
}

async function loadMeta() {
  try {
    const res = await fetch("/api/public/meta");
    if (!res.ok) return;
    const meta = await res.json();
    renderMeta(meta);
  } catch (e) {
    console.error(e);
  }
}

async function loadVods() {
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  if (state.streamer) params.set("streamer", state.streamer);
  if (state.status && state.status !== "all") params.set("status", state.status);
  if (state.year) params.set("year", state.year);
  if (state.sort) params.set("sort", state.sort);
  params.set("page", String(state.page));
  params.set("per_page", String(state.perPage));

  renderSkeletons();
  try {
    const res = await fetch("/api/public/vods?" + params.toString());
    if (!res.ok) throw new Error(`Erreur ${res.status}`);
    const data = await res.json();
    renderVods(data);
  } catch (e) {
    document.getElementById("vods-container").innerHTML = "";
    showToast("Impossible de charger les VODs.", "error");
    console.error(e);
  }
}

function resetFilters() {
  state.q = "";
  state.streamer = "";
  state.status = "all";
  state.year = "";
  state.sort = "newest";
  state.page = 1;
  document.getElementById("search-input").value = "";
  document.getElementById("search-clear").classList.add("hidden");
  document.querySelector(".search-kbd").classList.remove("hidden");
  document.getElementById("filter-status").value = "all";
  document.getElementById("filter-year").value = "";
  document.getElementById("filter-sort").value = "newest";
  document.querySelectorAll(".streamer-chip").forEach(b => {
    b.classList.toggle("active", (b.dataset.streamer || "") === "");
  });
  loadVods();
}

function openRequestModal(videoId, streamer, title, defaultReason) {
  state.activeReqVideoId = videoId;
  document.getElementById("req-video-id").value = videoId;
  document.getElementById("req-vod-meta").textContent = `${streamer} — ${title}`;
  document.getElementById("req-reason").value = defaultReason || "blocked_no_mirror";
  document.getElementById("req-message").value = "";
  const dialog = document.getElementById("request-dialog");
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

function closeRequestModal() {
  const dialog = document.getElementById("request-dialog");
  if (typeof dialog.close === "function") dialog.close();
  else dialog.removeAttribute("open");
}

document.addEventListener("DOMContentLoaded", () => {
  applyTheme(localStorage.getItem("public_theme") || "dark");
  applyView(state.view);

  document.getElementById("theme-toggle").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  document.getElementById("brand-reset").addEventListener("click", e => {
    e.preventDefault();
    resetFilters();
  });

  document.getElementById("view-grid-btn").addEventListener("click", () => applyView("grid"));
  document.getElementById("view-list-btn").addEventListener("click", () => applyView("list"));

  const searchEl = document.getElementById("search-input");
  const clearEl = document.getElementById("search-clear");
  const kbdEl = document.querySelector(".search-kbd");

  searchEl.addEventListener("input", () => {
    const val = searchEl.value.trim();
    clearEl.classList.toggle("hidden", !val);
    kbdEl.classList.toggle("hidden", !!val);
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => {
      state.q = val;
      state.page = 1;
      loadVods();
    }, 240);
  });

  clearEl.addEventListener("click", () => {
    searchEl.value = "";
    state.q = "";
    state.page = 1;
    clearEl.classList.add("hidden");
    kbdEl.classList.remove("hidden");
    loadVods();
    searchEl.focus();
  });

  document.addEventListener("keydown", e => {
    if (e.key === "/" && document.activeElement !== searchEl && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
      e.preventDefault();
      searchEl.focus();
    }
  });

  document.getElementById("filter-status").addEventListener("change", e => {
    state.status = e.target.value;
    state.page = 1;
    loadVods();
  });

  document.getElementById("filter-year").addEventListener("change", e => {
    state.year = e.target.value;
    state.page = 1;
    loadVods();
  });

  document.getElementById("filter-sort").addEventListener("change", e => {
    state.sort = e.target.value;
    state.page = 1;
    loadVods();
  });

  document.getElementById("reset-filters-btn").addEventListener("click", resetFilters);

  document.getElementById("page-prev").addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadVods();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  document.getElementById("page-next").addEventListener("click", () => {
    state.page += 1;
    loadVods();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  document.getElementById("req-close-btn").addEventListener("click", closeRequestModal);
  document.getElementById("req-cancel-btn").addEventListener("click", closeRequestModal);
  document.getElementById("request-dialog").addEventListener("click", e => {
    if (e.target === e.currentTarget) closeRequestModal();
  });

  document.getElementById("request-form").addEventListener("submit", async e => {
    e.preventDefault();
    const submitBtn = document.getElementById("req-submit-btn");
    const vid = document.getElementById("req-video-id").value;
    const reason = document.getElementById("req-reason").value;
    const message = document.getElementById("req-message").value.trim();
    submitBtn.disabled = true;
    submitBtn.textContent = "Envoi...";
    try {
      const res = await fetch("/api/public/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ yt_video_id: vid, reason, message }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Erreur ${res.status}`);
      }
      closeRequestModal();
      showToast(data.message || "Demande envoyée !", "ok");
      loadVods();
    } catch (err) {
      showToast(err.message || "Impossible d'envoyer la demande.", "error");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Envoyer la demande";
    }
  });

  loadMeta();
  loadVods();
  setInterval(loadMeta, 60000);
});
