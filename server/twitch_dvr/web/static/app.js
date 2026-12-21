let currentTab = "overview";
let cachedStreamers = [];
let cachedOrphans = [];
let cachedRequests = [];
let previewStreamerName = null;
let streamerModalObj = null;
let previewModalObj = null;
let mirrorModalObj = null;
let catalogPollTimer = null;

const ICON_MOON = `<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>`;
const ICON_SUN = `<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>`;

function applyTheme(theme) {
  const html = document.documentElement;
  const btn = document.getElementById("theme-toggle");
  if (theme === "dark") {
    html.setAttribute("data-bs-theme", "dark");
    if (btn) {
      btn.innerHTML = ICON_SUN;
      btn.title = "Passer au thème clair";
    }
  } else {
    html.removeAttribute("data-bs-theme");
    if (btn) {
      btn.innerHTML = ICON_MOON;
      btn.title = "Passer au thème sombre";
    }
  }
  localStorage.setItem("dvr_theme", theme);
}

function toggleTheme() {
  const isDark = document.documentElement.getAttribute("data-bs-theme") === "dark";
  applyTheme(isDark ? "light" : "dark");
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeHttpUrl(url) {
  const s = String(url ?? "").trim();
  return /^https?:\/\//i.test(s) ? s : "";
}

function fmtBytes(b) {
  if (!b || b <= 0) return "0 Mo";
  const gb = b / (1024 ** 3);
  if (gb >= 1) return gb.toFixed(2) + " Go";
  return (b / (1024 ** 2)).toFixed(1) + " Mo";
}

function fmtDur(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  return `${m}m ${String(r).padStart(2, "0")}s`;
}

function fmtDate(ts) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("fr-FR", {
    day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"
  });
}

function showToast(msg, kind = "success") {
  const area = document.getElementById("toast-area");
  const el = document.createElement("div");
  const cls = kind === "error" ? "alert-danger" : "alert-success";
  el.className = `alert ${cls} alert-dismissible shadow mb-0`;
  el.innerHTML = `<div>${esc(msg)}</div><a class="btn-close" onclick="this.parentElement.remove()"></a>`;
  area.appendChild(el);
  setTimeout(() => el.remove(), 5000);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data.detail) detail = data.detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res;
}

function switchTab(tab) {
  currentTab = tab;
  document.querySelectorAll("#mainTabs .nav-link").forEach(a => {
    a.classList.toggle("active", a.dataset.tab === tab);
  });
  ["overview", "jobs", "streamers", "rattrapage", "requests", "settings", "logs"].forEach(name => {
    document.getElementById(`tab-${name}`).classList.toggle("d-none", name !== tab);
  });
  if (tab === "overview") loadOverview();
  if (tab === "jobs") loadJobs();
  if (tab === "streamers") loadStreamers();
  if (tab === "rattrapage") { loadStreamersForSelect(); loadOrphans(); }
  if (tab === "requests") loadRequests();
  if (tab === "settings") { loadSettings(); refreshCatalogImportStatus(); }
  if (tab === "logs") loadLogs();
}

function renderOAuthBadge(oauth) {
  const el = document.getElementById("kpi-oauth-badge");
  if (!el) return;
  if (!oauth) {
    el.className = "badge bg-secondary-lt";
    el.textContent = "OAuth ?";
    return;
  }
  if (oauth.valid) {
    el.className = "badge bg-green-lt";
    el.textContent = "OAuth OK";
    el.title = oauth.detail || "Token OAuth valide";
  } else {
    el.className = "badge bg-red-lt";
    el.textContent = "OAuth EXPIRÉ";
    el.title = oauth.detail || "Token invalide";
  }
}

async function recheckYoutubeOAuth(withToast = false) {
  try {
    const res = await (await api("/api/health/youtube", { method: "POST" })).json();
    renderOAuthBadge(res);
    if (withToast || !res.valid) {
      showToast(res.valid ? "Token OAuth YouTube valide." : `Token invalide : ${res.detail}`, res.valid ? "success" : "error");
    }
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function testDiscord() {
  try {
    await api("/api/test-discord", { method: "POST" });
    showToast("Message de test envoyé sur Discord !");
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function loadOverview() {
  try {
    const data = await (await api("/api/overview")).json();
    const dvr = data.dvr;
    const dvrStatusEl = document.getElementById("kpi-dvr-status");
    const dvrModeEl = document.getElementById("kpi-dvr-mode");
    if (dvr && dvr.alive) {
      dvrStatusEl.innerHTML = `<span class="text-green">En ligne</span>`;
      dvrModeEl.textContent = `${dvr.mode || "DVR"} • PID ${dvr.pid}`;
    } else {
      dvrStatusEl.innerHTML = `<span class="text-red">Hors ligne</span>`;
      dvrModeEl.textContent = "Aucun heartbeat récent";
    }

    document.getElementById("kpi-live-queue").textContent =
      `${data.recording_count} rec / ${data.counts.active} file`;
    document.getElementById("kpi-queue-detail").textContent =
      `${data.counts.failed} échec(s) • ${data.counts.done} terminée(s)`;

    const disk = data.disk;
    const th = data.disk_thresholds;
    document.getElementById("kpi-disk").textContent = `${disk.free_gb.toFixed(1)} Go libres`;
    const diskBar = document.getElementById("kpi-disk-bar");
    diskBar.style.width = `${disk.used_percent}%`;
    diskBar.className = "progress-bar " + (
      disk.free_gb < th.critical_free_gb ? "bg-red" :
      disk.free_gb < th.min_free_gb ? "bg-yellow" : "bg-green"
    );
    const diskDetail = document.getElementById("kpi-disk-detail");
    if (diskDetail) {
      diskDetail.textContent = `${disk.used_gb.toFixed(1)} / ${disk.total_gb.toFixed(1)} Go utilisés (${disk.used_percent.toFixed(0)} %)`;
    }

    const q = data.quota;
    document.getElementById("kpi-quota").textContent =
      `${q.used_units.toLocaleString("fr-FR")} / ${q.daily_limit.toLocaleString("fr-FR")}`;
    document.getElementById("kpi-quota-bar").style.width = `${q.used_percent}%`;
    const resetDate = q.next_reset_iso ? new Date(q.next_reset_iso).toLocaleTimeString("fr-FR", {hour:"2-digit", minute:"2-digit"}) : "09:00";
    document.getElementById("kpi-quota-reset").textContent =
      `${q.uploads_today} upload(s) • reset ~${resetDate}`;
    renderOAuthBadge(data.youtube_oauth);

    document.getElementById("last-refresh").textContent =
      "Maj " + new Date().toLocaleTimeString("fr-FR");

    const tbody = document.getElementById("overview-streamers-body");
    tbody.innerHTML = data.streamers.map(s => {
      let badge = `<span class="badge bg-secondary-lt">Hors ligne</span>`;
      if (!s.enabled) {
        badge = `<span class="badge bg-dark-lt">En pause</span>`;
      } else if (s.phase === "recording") {
        badge = `<span class="badge bg-red text-white">REC (seg ${s.segment_index})</span>`;
      } else if (s.phase === "grace_wait") {
        const left = Math.max(0, Math.floor((s.grace_until || 0) - data.now));
        badge = `<span class="badge bg-yellow text-dark">Grâce ${fmtDur(left)}</span>`;
      } else if (s.phase === "paused_disk") {
        badge = `<span class="badge bg-orange text-white">Disque plein</span>`;
      } else if (s.is_live) {
        badge = `<span class="badge bg-green text-white">LIVE</span>`;
      }

      const titleCell = s.title
        ? `<div>${esc(s.title)}</div><div class="text-secondary small">${esc(s.game_name)}</div>`
        : `<span class="text-secondary">—</span>`;
      const recCell = (s.phase === "recording" || s.phase === "grace_wait")
        ? `${fmtDur(s.recording_seconds)} • ${fmtBytes(s.recording_bytes)}`
        : `<span class="text-secondary">—</span>`;
      const adsCell = s.ad_breaks > 0
        ? `${s.ad_breaks} pub(s) (${Math.round(s.ad_paused_seconds)}s)`
        : `<span class="text-secondary">0</span>`;

      const platBadge = s.platform === "kick" ? `<span class="badge bg-green-lt ms-1">Kick</span>` : "";
      return `<tr>
        <td><span class="color-dot me-2" style="background:${esc(s.text_color)}"></span><strong>${esc(s.name)}</strong>${platBadge}</td>
        <td>${badge}</td>
        <td>${titleCell}</td>
        <td>${recCell}</td>
        <td>${adsCell}</td>
      </tr>`;
    }).join("");
  } catch (e) {
    console.error(e);
  }
}

function fmtMirrorCountdown(baseTs, retentionDays) {
  if (!baseTs) return `~${retentionDays}j`;
  const expiresAt = baseTs + retentionDays * 86400;
  const remSec = expiresAt - Date.now() / 1000;
  if (remSec <= 0) return "expiré ?";
  if (remSec >= 86400) return `~${Math.ceil(remSec / 86400)}j`;
  return `~${Math.max(1, Math.ceil(remSec / 3600))}h`;
}

function stateBadge(job) {
  const state = typeof job === "string" ? job : job.state;
  const map = {
    pending_download: ["bg-secondary-lt", "Téléchargement"],
    pending_remux: ["bg-cyan-lt", "Remux / Concat"],
    pending_upload: ["bg-azure-lt", "Upload YouTube"],
    pending_copyright_check: ["bg-purple-lt", "Check copyright"],
    pending_force_mirror: ["bg-orange-lt", "Upload miroir"],
    done: ["bg-green-lt", "Terminé"],
    failed: ["bg-red-lt", "Échec"],
  };
  const [cls, label] = map[state] || ["bg-secondary-lt", state];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

async function loadJobs() {
  const state = document.getElementById("jobs-filter-state").value;
  const q = document.getElementById("jobs-filter-q").value.trim();
  const params = new URLSearchParams();
  if (state) params.set("state", state);
  if (q) params.set("q", q);
  try {
    const data = await (await api("/api/jobs?" + params.toString())).json();
    const tbody = document.getElementById("jobs-body");
    if (!data.jobs.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-secondary">Aucun job trouvé.</td></tr>`;
      return;
    }
    tbody.innerHTML = data.jobs.map(j => {
      const links = [];
      const isBlocked = String(j.copyright_status || "").startsWith("blocked");
      const mTs = j.mirrored_at || j.finished_at || j.updated_at || j.created_at;
      if (j.yt_video_id) {
        const ytLabel = isBlocked ? "YouTube (bloqué)" : "YouTube";
        links.push(`<a class="badge bg-red-lt text-decoration-none" target="_blank" rel="noopener noreferrer" href="https://youtu.be/${esc(encodeURIComponent(j.yt_video_id))}">${ytLabel}</a>`);
      }
      if (safeHttpUrl(j.transferit_url)) {
        links.push(`<a class="badge bg-azure-lt text-decoration-none" target="_blank" rel="noopener noreferrer" href="${esc(safeHttpUrl(j.transferit_url))}" title="Estimation sans téléchargement (~90j, Transfer.it / MEGA)">Transfer.it (${esc(fmtMirrorCountdown(mTs, 90))})</a>`);
      }
      if (safeHttpUrl(j.buzzheavier_url)) {
        links.push(`<a class="badge bg-orange-lt text-decoration-none" target="_blank" rel="noopener noreferrer" href="${esc(safeHttpUrl(j.buzzheavier_url))}" title="Estimation sans téléchargement (~60j, ancien miroir)">Buzzheavier (${esc(fmtMirrorCountdown(mTs, 60))})</a>`);
      }
      if (safeHttpUrl(j.gofile_url)) {
        links.push(`<a class="badge bg-teal-lt text-decoration-none" target="_blank" rel="noopener noreferrer" href="${esc(safeHttpUrl(j.gofile_url))}" title="Estimation sans téléchargement (~10j d'inactivité)">Gofile (${esc(fmtMirrorCountdown(mTs, 10))})</a>`);
      }
      if (j.chat_gh_ref) {
        if (safeHttpUrl(j.chat_gh_url)) {
          links.push(`<a class="badge bg-purple-lt text-decoration-none" target="_blank" rel="noopener noreferrer" href="${esc(safeHttpUrl(j.chat_gh_url))}" title="${esc(j.chat_gh_ref)}">Chat GH</a>`);
        } else {
          links.push(`<span class="badge bg-purple-lt" title="${esc(j.chat_gh_ref)}">Chat GH</span>`);
        }
      }

      let progHtml = "";
      if (j.progress_label || (j.progress_pct !== null && j.progress_pct !== undefined)) {
        const pct = (j.progress_pct !== null && j.progress_pct !== undefined) ? j.progress_pct : null;
        progHtml = `<div class="mt-1">
          <div class="text-secondary small">${esc(j.progress_label || "")}</div>
          ${pct !== null ? `<div class="progress progress-sm mt-1" style="max-width:260px"><div class="progress-bar bg-primary" style="width:${pct}%"></div></div>` : ""}
        </div>`;
      }

      const errHtml = j.last_error ? `<div class="text-danger small mt-1">${esc(j.last_error.slice(0, 140))}</div>` : "";
      const isDeferred = j.state === "pending_upload" && j.deferred_reason && j.next_retry_at && j.next_retry_at > Date.now() / 1000;
      const deferHtml = isDeferred ? `<div class="text-warning small mt-1"><span class="badge bg-yellow-lt me-1">En attente quota</span>${esc(j.deferred_reason)}</div>` : "";
      const retryNote = (j.next_retry_at && j.next_retry_at > Date.now() / 1000 && j.state !== "done" && j.state !== "failed")
        ? `<div class="text-secondary small">Prochain essai : ${fmtDate(j.next_retry_at)}</div>` : "";

      const actions = [];
      if (isDeferred) {
        actions.push(`<button class="btn btn-sm btn-outline-warning" data-action="force-upload" data-job-id="${esc(j.job_id)}">Forcer</button>`);
      }
      if (j.state !== "done") {
        actions.push(`<button class="btn btn-sm btn-outline-primary" data-action="retry" data-job-id="${esc(j.job_id)}">Relancer</button>`);
      }
      if (j.has_local_mp4) {
        actions.push(`<button class="btn btn-sm btn-outline-warning" data-action="mirror" data-job-id="${esc(j.job_id)}">Miroir</button>`);
      }
      actions.push(`<button class="btn btn-sm btn-outline-danger" data-action="delete" data-job-id="${esc(j.job_id)}">Suppr</button>`);

      return `<tr>
        <td class="text-nowrap small">${fmtDate(j.created_at)}</td>
        <td><strong>${esc(j.streamer)}</strong></td>
        <td><div>${esc(j.raw_title)}</div>${progHtml}${deferHtml}${errHtml}${retryNote}</td>
        <td>${stateBadge(j)}</td>
        <td><div class="d-flex flex-wrap gap-1">${links.join("") || '<span class="text-secondary">—</span>'}</div></td>
        <td class="text-end text-nowrap"><div class="btn-list justify-content-end">${actions.join("")}</div></td>
      </tr>`;
    }).join("");
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function retryJob(id) {
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" });
    showToast("Job replanifié immédiatement.");
    loadJobs();
  } catch (e) { showToast(e.message, "error"); }
}

async function forceUploadJob(id) {
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/force-upload`, { method: "POST" });
    showToast("Upload forcé immédiatement (priorité contournée).");
    loadJobs();
  } catch (e) { showToast(e.message, "error"); }
}

async function mirrorJob(id) {
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}/mirror`, { method: "POST" });
    showToast("Upload miroir Transfer.it + Gofile lancé.");
    loadJobs();
  } catch (e) { showToast(e.message, "error"); }
}

async function deleteJob(id) {
  if (!confirm("Supprimer ce job de l'historique / file ?")) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" });
    showToast("Job supprimé.");
    loadJobs();
  } catch (e) { showToast(e.message, "error"); }
}

async function loadStreamers() {
  try {
    const data = await (await api("/api/streamers")).json();
    cachedStreamers = data.streamers;
    const grid = document.getElementById("streamers-grid");
    grid.innerHTML = data.streamers.map(s => {
      const bgImg = s.background_url
        ? `<img src="${esc(s.background_url)}?t=${Date.now()}" class="bg-thumb mb-2" alt="${esc(s.name)}" />`
        : `<div class="bg-thumb mb-2 d-flex align-items-center justify-content-center text-secondary">Pas de fond</div>`;
      const statusBadge = s.enabled
        ? `<span class="badge bg-green-lt">Actif</span>`
        : `<span class="badge bg-secondary-lt">En pause</span>`;
      const visBadges = [];
      if (s.upload_priority === "low") {
        visBadges.push(`<span class="badge bg-azure-lt me-1 mt-1">Priorité basse</span>`);
      }
      if (s.upload_to_youtube === false) {
        visBadges.push(`<span class="badge bg-red-lt me-1 mt-1">Sans YouTube</span>`);
      }
      if (s.mirror_mode === "always") {
        visBadges.push(`<span class="badge bg-teal-lt me-1 mt-1">Miroirs auto</span>`);
      } else if (s.mirror_mode === "never") {
        visBadges.push(`<span class="badge bg-secondary-lt me-1 mt-1">Sans miroirs</span>`);
      }
      if (s.enable_vtt_captions === false) {
        visBadges.push(`<span class="badge bg-secondary-lt me-1 mt-1">Sans VTT</span>`);
      }
      if (s.include_in_general_playlist === false) {
        visBadges.push(`<span class="badge bg-yellow-lt me-1 mt-1">Hors playlist gén.</span>`);
      }
      if (s.include_in_description === false) {
        visBadges.push(`<span class="badge bg-yellow-lt me-1 mt-1">Hors description</span>`);
      }
      if (s.public_visibility === "opt_in") {
        visBadges.push(`<span class="badge bg-purple-lt mt-1">Public sur sélection</span>`);
      } else if (s.public_visibility === "hidden" || s.include_in_public_site === false) {
        visBadges.push(`<span class="badge bg-orange-lt mt-1">Hors site public</span>`);
      }
      return `<div class="col-md-6 col-lg-4">
        <div class="card">
          <div class="card-body">
            ${bgImg}
            <div class="d-flex justify-content-between align-items-center mb-1">
              <h4 class="mb-0"><span class="color-dot me-2" style="background:${esc(s.text_color)}"></span>${esc(s.name)}${s.platform === "kick" ? `<span class="badge bg-green-lt ms-1">Kick</span>` : ""}</h4>
              ${statusBadge}
            </div>
            <div class="text-secondary small mb-2">
              Couleur : <code>${esc(s.text_color)}</code> • Assombrissement : <code>${s.bg_darken}</code><br/>
              Playlist : <code>${esc(s.playlist_id || "—")}</code>
              ${visBadges.length ? `<br/>${visBadges.join("")}` : ""}
            </div>
            <div class="btn-list">
              <button class="btn btn-sm btn-outline-primary" data-action="edit" data-streamer="${esc(s.name)}">Modifier</button>
              <button class="btn btn-sm btn-outline-secondary" data-action="preview" data-streamer="${esc(s.name)}">Aperçu miniature</button>
              <button class="btn btn-sm btn-outline-danger ms-auto" data-action="delete" data-streamer="${esc(s.name)}">Supprimer</button>
            </div>
          </div>
        </div>
      </div>`;
    }).join("");
  } catch (e) { showToast(e.message, "error"); }
}

function openAddStreamerModal() {
  document.getElementById("sm-mode").value = "create";
  document.getElementById("streamerModalTitle").textContent = "Ajouter un streamer";
  const nameEl = document.getElementById("sm-name");
  nameEl.value = "";
  nameEl.disabled = false;
  document.getElementById("sm-platform").value = "twitch";
  document.getElementById("sm-playlist").value = "";
  document.getElementById("sm-color").value = "#FFFFFF";
  document.getElementById("sm-color-picker").value = "#ffffff";
  document.getElementById("sm-darken").value = "0.5";
  document.getElementById("sm-priority").value = "normal";
  document.getElementById("sm-vtt").value = "global";
  document.getElementById("sm-mirror-mode").value = "on_copyright";
  document.getElementById("sm-public-vis").value = "default";
  document.getElementById("sm-public-name").value = "";
  document.getElementById("sm-yt-enabled").checked = true;
  document.getElementById("sm-mirror-ti").checked = true;
  document.getElementById("sm-mirror-gf").checked = true;
  document.getElementById("sm-enabled").checked = true;
  document.getElementById("sm-in-general").checked = true;
  document.getElementById("sm-in-desc").checked = true;
  document.getElementById("sm-white-bg").checked = false;
  document.getElementById("sm-white-wrap").classList.remove("d-none");
  document.getElementById("sm-bg-file").value = "";
  streamerModalObj.show();
}

function openEditStreamerModal(name) {
  const s = cachedStreamers.find(x => x.name === name);
  if (!s) return;
  document.getElementById("sm-mode").value = "edit";
  document.getElementById("streamerModalTitle").textContent = `Modifier ${name}`;
  const nameEl = document.getElementById("sm-name");
  nameEl.value = s.name;
  nameEl.disabled = true;
  document.getElementById("sm-platform").value = s.platform || "twitch";
  document.getElementById("sm-playlist").value = s.playlist_id || "";
  document.getElementById("sm-color").value = s.text_color || "white";
  if (/^#[0-9a-fA-F]{6}$/.test(s.text_color || "")) {
    document.getElementById("sm-color-picker").value = s.text_color;
  }
  document.getElementById("sm-darken").value = String(s.bg_darken ?? 0.5);
  document.getElementById("sm-priority").value = s.upload_priority || "normal";
  document.getElementById("sm-vtt").value = s.enable_vtt_captions === true ? "true" : (s.enable_vtt_captions === false ? "false" : "global");
  document.getElementById("sm-mirror-mode").value = s.mirror_mode || "on_copyright";
  document.getElementById("sm-public-vis").value = s.public_visibility || (s.include_in_public_site === false ? "hidden" : "default");
  document.getElementById("sm-public-name").value = s.public_display_name || "";
  document.getElementById("sm-yt-enabled").checked = s.upload_to_youtube !== false;
  document.getElementById("sm-mirror-ti").checked = s.mirror_transferit !== false;
  document.getElementById("sm-mirror-gf").checked = s.mirror_gofile !== false;
  document.getElementById("sm-enabled").checked = !!s.enabled;
  document.getElementById("sm-in-general").checked = s.include_in_general_playlist !== false;
  document.getElementById("sm-in-desc").checked = s.include_in_description !== false;
  document.getElementById("sm-white-wrap").classList.add("d-none");
  document.getElementById("sm-bg-file").value = "";
  streamerModalObj.show();
}

async function saveStreamerModal() {
  const mode = document.getElementById("sm-mode").value;
  const name = document.getElementById("sm-name").value.trim();
  const platform = document.getElementById("sm-platform").value;
  const playlist_id = document.getElementById("sm-playlist").value.trim();
  const text_color = document.getElementById("sm-color").value.trim();
  const bg_darken = parseFloat(document.getElementById("sm-darken").value || "0.5");
  const upload_priority = document.getElementById("sm-priority").value;
  const vttRaw = document.getElementById("sm-vtt").value;
  const enable_vtt_captions = vttRaw === "global" ? null : (vttRaw === "true");
  const clear_vtt_override = vttRaw === "global";
  const mirror_mode = document.getElementById("sm-mirror-mode").value;
  const public_visibility = document.getElementById("sm-public-vis").value;
  const public_display_name = document.getElementById("sm-public-name").value.trim();
  const upload_to_youtube = document.getElementById("sm-yt-enabled").checked;
  const mirror_transferit = document.getElementById("sm-mirror-ti").checked;
  const mirror_gofile = document.getElementById("sm-mirror-gf").checked;
  const enabled = document.getElementById("sm-enabled").checked;
  const include_in_general_playlist = document.getElementById("sm-in-general").checked;
  const include_in_description = document.getElementById("sm-in-desc").checked;
  const include_in_public_site = public_visibility !== "hidden";
  const bgFile = document.getElementById("sm-bg-file").files[0];

  try {
    if (mode === "create") {
      await api("/api/streamers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name, platform, playlist_id, text_color, bg_darken, enabled,
          upload_priority, upload_to_youtube, enable_vtt_captions,
          mirror_mode, mirror_transferit, mirror_gofile,
          include_in_general_playlist, include_in_description, include_in_public_site,
          public_visibility, public_display_name,
          create_white_bg: document.getElementById("sm-white-bg").checked,
        }),
      });
    } else {
      await api(`/api/streamers/${encodeURIComponent(name)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          platform, playlist_id, text_color, bg_darken, enabled,
          upload_priority, upload_to_youtube, enable_vtt_captions, clear_vtt_override,
          mirror_mode, mirror_transferit, mirror_gofile,
          include_in_general_playlist, include_in_description, include_in_public_site,
          public_visibility, public_display_name,
        }),
      });
    }

    if (bgFile) {
      const fd = new FormData();
      fd.append("file", bgFile);
      await api(`/api/streamers/${encodeURIComponent(name)}/background`, { method: "POST", body: fd });
    }

    streamerModalObj.hide();
    showToast(`Streamer ${name} enregistré (pris en compte automatiquement par le DVR).`);
    loadStreamers();
  } catch (e) { showToast(e.message, "error"); }
}

async function removeStreamer(name) {
  if (!confirm(`Retirer ${name} de la surveillance ?`)) return;
  try {
    await api(`/api/streamers/${encodeURIComponent(name)}`, { method: "DELETE" });
    showToast(`Streamer ${name} retiré.`);
    loadStreamers();
  } catch (e) { showToast(e.message, "error"); }
}

function openPreviewModal(name) {
  previewStreamerName = name;
  document.getElementById("previewModalTitle").textContent = `Aperçu miniature — ${name}`;
  previewModalObj.show();
  refreshPreviewImage();
}

async function refreshPreviewImage() {
  if (!previewStreamerName) return;
  const title = document.getElementById("preview-title-input").value;
  try {
    const res = await api(`/api/streamers/${encodeURIComponent(previewStreamerName)}/preview-thumbnail`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    const blob = await res.blob();
    const imgEl = document.getElementById("preview-img");
    if (imgEl.dataset.blobUrl) URL.revokeObjectURL(imgEl.dataset.blobUrl);
    const url = URL.createObjectURL(blob);
    imgEl.dataset.blobUrl = url;
    imgEl.src = url;
  } catch (e) { showToast(e.message, "error"); }
}

async function loadStreamersForSelect() {
  const data = await (await api("/api/streamers")).json();
  const sel = document.getElementById("rat-vod-streamer");
  sel.innerHTML = data.streamers.map(s => `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("");
}

async function loadOrphans() {
  try {
    const data = await (await api("/api/rattrapage/orphans")).json();
    cachedOrphans = data.orphans || [];
    const tbody = document.getElementById("orphans-body");
    if (!cachedOrphans.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="text-secondary">Aucun fichier orphelin détecté dans data/replay/.</td></tr>`;
      return;
    }
    tbody.innerHTML = cachedOrphans.map((o, idx) => `<tr>
      <td><strong>${esc(o.streamer)}</strong></td>
      <td class="small">${esc(o.filename)} ${o.has_vtt ? '<span class="badge bg-secondary-lt">VTT</span>' : ''}</td>
      <td class="text-nowrap">${fmtBytes(o.size_bytes)}</td>
      <td class="text-end">
        <button class="btn btn-sm btn-primary" data-action="enqueue-orphan" data-idx="${idx}">Injecter en file</button>
      </td>
    </tr>`).join("");
  } catch (e) { showToast(e.message, "error"); }
}

function readRattrapageOverrides() {
  const yt = document.getElementById("rat-ov-yt").value;
  const prio = document.getElementById("rat-ov-prio").value;
  const vtt = document.getElementById("rat-ov-vtt").value;
  const mirror = document.getElementById("rat-ov-mirror").value;
  const ti = document.getElementById("rat-ov-ti").checked;
  const gf = document.getElementById("rat-ov-gf").checked;
  const ov = {};
  if (yt) ov.upload_to_youtube = yt === "true";
  if (prio) ov.upload_priority = prio;
  if (vtt) ov.enable_vtt_captions = vtt === "true";
  if (mirror) ov.mirror_mode = mirror;
  if (!ti || !gf) {
    ov.mirror_transferit = ti;
    ov.mirror_gofile = gf;
  }
  return Object.keys(ov).length ? ov : null;
}

async function enqueueOrphan(streamer, filePath) {
  try {
    const overrides = readRattrapageOverrides();
    await api("/api/rattrapage/enqueue-local", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ streamer, file_path: filePath, overrides }),
    });
    showToast("Fichier ajouté à la file d'upload !");
    loadOrphans();
  } catch (e) { showToast(e.message, "error"); }
}

async function submitTwitchVod() {
  const streamer = document.getElementById("rat-vod-streamer").value;
  const vod_url = document.getElementById("rat-vod-url").value.trim();
  const title = document.getElementById("rat-vod-title").value.trim() || null;
  const date_str = document.getElementById("rat-vod-date").value.trim() || null;
  const overrides = readRattrapageOverrides();
  if (!vod_url) { showToast("Colle une URL de VOD Twitch ou Kick.", "error"); return; }
  try {
    await api("/api/rattrapage/twitch-vod", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ streamer, vod_url, title, date_str, overrides }),
    });
    document.getElementById("rat-vod-url").value = "";
    document.getElementById("rat-vod-title").value = "";
    showToast("VOD ajoutée à la file de traitement.");
    switchTab("jobs");
  } catch (e) { showToast(e.message, "error"); }
}

async function loadSettings() {
  try {
    const s = await (await api("/api/settings")).json();
    document.getElementById("set-concat-grace").value = s.concat_grace_seconds;
    document.getElementById("set-max-concat").value = s.max_concat_total_seconds;
    document.getElementById("set-poll-interval").value = s.poll_interval_seconds;
    document.getElementById("set-chapter-poll").value = s.chapter_poll_seconds;
    document.getElementById("set-max-hls").value = s.max_hls_duration;
    document.getElementById("set-disk-min").value = s.min_free_disk_gb;
    document.getElementById("set-disk-crit").value = s.critical_free_disk_gb;
    document.getElementById("set-block-countries").value = (s.copyright_block_countries || []).join(", ");
    document.getElementById("set-copy-delay").value = s.copyright_check_delay_seconds;
    document.getElementById("set-copy-attempts").value = s.copyright_check_max_attempts;
    document.getElementById("set-lp-hour").value = s.low_priority_window_start_hour ?? 5;
    document.getElementById("set-lp-margin").value = s.low_priority_safety_margin_units ?? 200;
    document.getElementById("set-lp-reserve").value = s.low_priority_reserve_units ?? 6500;
    document.getElementById("set-enable-vtt").checked = !!s.enable_vtt_captions;
    document.getElementById("set-enable-mirror").checked = !!s.enable_copyright_mirror;
  } catch (e) { showToast(e.message, "error"); }
}

async function saveSettings() {
  const countriesRaw = document.getElementById("set-block-countries").value;
  const countries = countriesRaw.split(",").map(x => x.trim().toUpperCase()).filter(x => x.length === 2);
  const payload = {
    concat_grace_seconds: parseInt(document.getElementById("set-concat-grace").value, 10),
    max_concat_total_seconds: parseInt(document.getElementById("set-max-concat").value, 10),
    poll_interval_seconds: parseInt(document.getElementById("set-poll-interval").value, 10),
    chapter_poll_seconds: parseInt(document.getElementById("set-chapter-poll").value, 10),
    max_hls_duration: document.getElementById("set-max-hls").value.trim(),
    min_free_disk_gb: parseFloat(document.getElementById("set-disk-min").value),
    critical_free_disk_gb: parseFloat(document.getElementById("set-disk-crit").value),
    copyright_block_countries: countries,
    copyright_check_delay_seconds: parseInt(document.getElementById("set-copy-delay").value, 10),
    copyright_check_max_attempts: parseInt(document.getElementById("set-copy-attempts").value, 10),
    low_priority_window_start_hour: parseInt(document.getElementById("set-lp-hour").value, 10),
    low_priority_safety_margin_units: parseInt(document.getElementById("set-lp-margin").value, 10),
    low_priority_reserve_units: parseInt(document.getElementById("set-lp-reserve").value, 10),
    enable_vtt_captions: document.getElementById("set-enable-vtt").checked,
    enable_copyright_mirror: document.getElementById("set-enable-mirror").checked,
  };
  try {
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast("Paramètres enregistrés et rechargés automatiquement !");
  } catch (e) { showToast(e.message, "error"); }
}

async function loadLogs() {
  const level = document.getElementById("logs-level").value;
  const params = new URLSearchParams({ lines: "200" });
  if (level) params.set("level", level);
  try {
    const data = await (await api("/api/logs?" + params.toString())).json();
    const box = document.getElementById("recorder-log-box");
    box.innerHTML = data.recorder.map(ln => {
      const cls = ln.includes("[ERROR]") ? "log-error" : ln.includes("[WARNING]") ? "log-warn" : "";
      return `<div class="${cls}">${esc(ln)}</div>`;
    }).join("") || "Log vide.";
    box.scrollTop = box.scrollHeight;

    const mbox = document.getElementById("mirror-log-box");
    mbox.textContent = data.mirrors.length ? data.mirrors.join("\n") : "Aucun lien miroir enregistré pour le moment.";
  } catch (e) { showToast(e.message, "error"); }
}

const REQ_REASON_LABELS = {
  blocked_no_mirror: "Bloquée sans miroir",
  mirror_expired: "Miroir expiré",
  missing_chat: "Chat manquant",
  other: "Autre",
};

function updateRequestsBadge(count) {
  const el = document.getElementById("nav-requests-badge");
  if (!el) return;
  if (count > 0) {
    el.textContent = String(count);
    el.classList.remove("d-none");
  } else {
    el.classList.add("d-none");
  }
}

async function pollRequestsBadge() {
  try {
    const data = await (await api("/api/requests?status=open&limit=1")).json();
    updateRequestsBadge(data.open_count || 0);
  } catch (_) {}
}

async function loadRequests() {
  const st = document.getElementById("requests-filter-status").value;
  const params = new URLSearchParams();
  if (st) params.set("status", st);
  try {
    const data = await (await api("/api/requests?" + params.toString())).json();
    cachedRequests = data.requests || [];
    updateRequestsBadge(data.open_count || 0);
    const tbody = document.getElementById("requests-body");
    if (!cachedRequests.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-secondary">Aucune demande trouvée.</td></tr>`;
      return;
    }
    tbody.innerHTML = cachedRequests.map(r => {
      const statusBadge = r.status === "open"
        ? `<span class="badge bg-yellow-lt">En attente</span>`
        : `<span class="badge bg-green-lt">Résolue</span>`;
      const reasonLabel = REQ_REASON_LABELS[r.reason] || r.reason;
      const msgHtml = r.message ? `<div class="text-secondary small mt-1">« ${esc(r.message)} »</div>` : "";
      const reqId = Number(r.id);
      const actions = [
        `<button class="btn btn-sm btn-outline-primary" data-action="mirrors" data-req-id="${reqId}">Miroirs</button>`,
      ];
      if (r.status === "open") {
        actions.push(`<button class="btn btn-sm btn-outline-success" data-action="resolve" data-req-id="${reqId}">Résolu</button>`);
      }
      actions.push(`<button class="btn btn-sm btn-outline-danger" data-action="delete" data-req-id="${reqId}">Suppr</button>`);
      return `<tr>
        <td class="text-nowrap small">${fmtDate(r.created_at)}</td>
        <td><strong>${esc(r.streamer)}</strong></td>
        <td>
          <a href="https://youtu.be/${esc(encodeURIComponent(r.yt_video_id))}" target="_blank" rel="noopener noreferrer" class="text-reset">${esc(r.title)}</a>
          ${msgHtml}
        </td>
        <td class="small">${esc(reasonLabel)}</td>
        <td>${statusBadge}</td>
        <td class="text-end text-nowrap"><div class="btn-list justify-content-end">${actions.join("")}</div></td>
      </tr>`;
    }).join("");
  } catch (e) { showToast(e.message, "error"); }
}

function openMirrorModal(videoId, title, tiUrl, gfUrl) {
  document.getElementById("mm-video-id").value = videoId;
  document.getElementById("mirrorModalTitle").textContent = `Miroirs — ${title}`;
  document.getElementById("mm-transferit").value = tiUrl || "";
  document.getElementById("mm-gofile").value = gfUrl || "";
  mirrorModalObj.show();
}

async function saveMirrorModal() {
  const vid = document.getElementById("mm-video-id").value;
  const ti = document.getElementById("mm-transferit").value.trim();
  const gf = document.getElementById("mm-gofile").value.trim();
  try {
    await api(`/api/catalog/${encodeURIComponent(vid)}/mirrors`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ transferit_url: ti, gofile_url: gf }),
    });
    mirrorModalObj.hide();
    showToast("Liens miroirs mis à jour dans le catalogue public.");
    loadRequests();
  } catch (e) { showToast(e.message, "error"); }
}

async function resolveRequest(reqId) {
  try {
    await api(`/api/requests/${reqId}/resolve`, { method: "POST" });
    showToast("Demande marquée comme résolue.");
    loadRequests();
  } catch (e) { showToast(e.message, "error"); }
}

async function deleteRequest(reqId) {
  if (!confirm("Supprimer cette demande ?")) return;
  try {
    await api(`/api/requests/${reqId}`, { method: "DELETE" });
    showToast("Demande supprimée.");
    loadRequests();
  } catch (e) { showToast(e.message, "error"); }
}

async function refreshCatalogImportStatus() {
  try {
    const data = await (await api("/api/catalog/import/status")).json();
    const el = document.getElementById("catalog-import-status");
    const btn = document.getElementById("btn-sync-catalog");
    if (!el || !btn) return;
    const total = data.catalog_stats ? data.catalog_stats.total_vods : 0;
    const blocked = data.catalog_stats ? data.catalog_stats.blocked_vods : 0;
    if (data.running) {
      el.textContent = `${data.message || "Synchronisation en cours..."} (${total} VODs)`;
      btn.disabled = true;
      btn.textContent = "Synchronisation...";
      if (!catalogPollTimer) {
        catalogPollTimer = setInterval(refreshCatalogImportStatus, 2500);
      }
    } else {
      btn.disabled = false;
      btn.textContent = "Synchroniser les anciens lives";
      if (catalogPollTimer) {
        clearInterval(catalogPollTimer);
        catalogPollTimer = null;
      }
      if (data.last_error) {
        el.innerHTML = `<span class="text-danger">Erreur : ${esc(data.last_error)}</span>`;
      } else if (data.last_result) {
        el.textContent = `${total} VODs en catalogue (${blocked} bloquées) • Dernier import : ${data.last_result.imported} importées (${data.last_result.quota_units} unités API).`;
      } else {
        el.textContent = `${total} VODs actuellement dans le catalogue public (${blocked} bloquées).`;
      }
    }
  } catch (_) {}
}

async function triggerCatalogImport() {
  try {
    await api("/api/catalog/import", { method: "POST" });
    showToast("Synchronisation du catalogue YouTube lancée.");
    refreshCatalogImportStatus();
  } catch (e) { showToast(e.message, "error"); }
}

document.addEventListener("DOMContentLoaded", () => {
  applyTheme(localStorage.getItem("dvr_theme") || "light");
  streamerModalObj = new bootstrap.Modal(document.getElementById("streamerModal"));
  previewModalObj = new bootstrap.Modal(document.getElementById("previewModal"));
  mirrorModalObj = new bootstrap.Modal(document.getElementById("mirrorModal"));

  document.getElementById("sm-color-picker").addEventListener("input", e => {
    document.getElementById("sm-color").value = e.target.value.toUpperCase();
  });

  document.querySelectorAll("#mainTabs .nav-link").forEach(a => {
    a.addEventListener("click", e => {
      e.preventDefault();
      switchTab(a.dataset.tab);
    });
  });

  document.getElementById("jobs-filter-state").addEventListener("change", loadJobs);
  document.getElementById("jobs-filter-q").addEventListener("keydown", e => {
    if (e.key === "Enter") loadJobs();
  });

  document.getElementById("jobs-body").addEventListener("click", e => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const jobId = btn.dataset.jobId;
    if (!jobId) return;
    if (btn.dataset.action === "retry") retryJob(jobId);
    else if (btn.dataset.action === "force-upload") forceUploadJob(jobId);
    else if (btn.dataset.action === "mirror") mirrorJob(jobId);
    else if (btn.dataset.action === "delete") deleteJob(jobId);
  });

  document.getElementById("streamers-grid").addEventListener("click", e => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const name = btn.dataset.streamer;
    if (!name) return;
    if (btn.dataset.action === "edit") openEditStreamerModal(name);
    else if (btn.dataset.action === "preview") openPreviewModal(name);
    else if (btn.dataset.action === "delete") removeStreamer(name);
  });

  document.getElementById("orphans-body").addEventListener("click", e => {
    const btn = e.target.closest("button[data-action='enqueue-orphan']");
    if (!btn) return;
    const idx = parseInt(btn.dataset.idx, 10);
    const o = cachedOrphans[idx];
    if (o) enqueueOrphan(o.streamer, o.file_path);
  });

  document.getElementById("requests-body").addEventListener("click", e => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const reqId = parseInt(btn.dataset.reqId, 10);
    if (!Number.isFinite(reqId)) return;
    if (btn.dataset.action === "mirrors") {
      const r = cachedRequests.find(x => Number(x.id) === reqId);
      if (r) openMirrorModal(r.yt_video_id, r.title || "", r.transferit_url || "", r.gofile_url || "");
    } else if (btn.dataset.action === "resolve") {
      resolveRequest(reqId);
    } else if (btn.dataset.action === "delete") {
      deleteRequest(reqId);
    }
  });

  loadOverview();
  pollRequestsBadge();
  setInterval(() => {
    if (currentTab === "overview") loadOverview();
    else if (currentTab === "jobs") loadJobs();
    else if (currentTab === "requests") loadRequests();
    else if (currentTab === "logs") loadLogs();
    pollRequestsBadge();
  }, 5000);
});
