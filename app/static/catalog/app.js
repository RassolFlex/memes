(() => {
"use strict";

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const store = {
  get(k, d) { try { const v = localStorage.getItem("memes:" + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("memes:" + k, JSON.stringify(v)); } catch {} }
};

function getCookie(name) {
  const m = document.cookie.match(new RegExp("(?:^|; )" + name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "=([^;]*)"));
  return m ? decodeURIComponent(m[1]) : "";
}

const LOCAL_MODE = document.body.dataset.localMode === "true";

let USER = { authenticated: false, id: null, username: "", role: "guest", is_admin: false };
try {
  const raw = $("#initial-user-data")?.textContent;
  if (raw) USER = JSON.parse(raw);
} catch {}

let CATALOG = {
  items: [], page: 1, total_filtered: 0, total_all: 0, total_pages: 1, has_more: false,
  folder_total: 0, folders: [], all_folders: [], manual_tags: [], auto_tags: [], layout_fixed: false
};
let currentIndex = -1;
let currentItem = null;

const state = {
  q: "",
  folder: store.get("folder", ""),
  tags: {},
  dur: "",
  orient: "",
  sort: store.get("sort", "cat"),
  sound: store.get("sound", false),
  size: store.get("size", 230),
  vol: Math.max(0, Math.min(1, Number(store.get("vol", 0.8)))),
  volMuted: !!store.get("volMuted", false),
};

// Глубокие ссылки через URL-параметры (?folder=..., ?tag=..., ?dur=..., ?orient=..., ?q=..., ?login=1)
let shouldAutoOpenLogin = false;
(() => {
  const params = new URLSearchParams(window.location.search);
  shouldAutoOpenLogin = params.get("login") === "1";
  const hasDeepLink =
    params.has("folder") || params.has("category") || params.has("tag")
    || params.has("dur") || params.has("orient") || params.has("q");
  if (!hasDeepLink) return;
  if (params.has("folder") || params.has("category")) {
    state.folder = (params.get("folder") || params.get("category") || "").trim();
  } else {
    state.folder = "";
  }
  if (params.has("dur")) {
    const d = (params.get("dur") || "").trim().toLowerCase();
    if (["s", "m", "l", "xl"].includes(d)) state.dur = d;
  }
  if (params.has("orient")) {
    const o = (params.get("orient") || "").trim().toLowerCase();
    if (["h", "v", "sq"].includes(o)) state.orient = o;
  }
  if (params.has("tag")) {
    const rawTags = params.getAll("tag").join(",");
    for (const raw of rawTags.split(",")) {
      const clean = raw.trim().toLowerCase();
      if (clean) state.tags[clean] = 1;
    }
  }
  if (params.has("q")) {
    state.q = (params.get("q") || "").trim();
    const qInput = $("#q");
    if (qInput) qInput.value = state.q;
  }
})();

const DURS = [
  ["", "любая"], ["s", "до 3 с"], ["m", "3-10 с"], ["l", "10-20 с"], ["xl", "больше 20 с"]
];
const ORIENTS = [
  ["", "любая"], ["h", "горизонтальный"], ["v", "вертикальный"], ["sq", "квадратный"]
];

// ---------- Утилиты ----------
const fmtDur = d => { if (d == null) return ""; d = Math.round(d); return Math.floor(d / 60) + ":" + String(d % 60).padStart(2, "0"); };
const catLabel = c => String(c || "").replace(/^\d+\s+/, "");
const isNew = it => it.added && (Date.now() - new Date(it.added).getTime()) < 7 * 864e5;
const fmtMb = b => b ? (b / 1048576).toFixed(1) + " МБ" : "";
const fmtRating = v => Number(v || 0).toFixed(1).replace(".", ",");

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove("show"), 2000);
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast("Скопировано");
}

async function apiGet(url) {
  const r = await fetch(url, { credentials: "same-origin" });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

async function apiPost(url, body) {
  const isForm = body instanceof FormData;
  const headers = { "X-CSRFToken": getCookie("csrftoken") };
  if (!isForm) headers["Content-Type"] = "application/json";
  const r = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers,
    body: isForm ? body : JSON.stringify(body || {}),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

async function apiDelete(url) {
  const r = await fetch(url, {
    method: "DELETE",
    credentials: "same-origin",
    headers: { "X-CSRFToken": getCookie("csrftoken") },
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

// ---------- Роли и интерфейс авторизации ----------
function updateRoleUI() {
  const auth = !!USER.authenticated;
  const admin = !!USER.is_admin;

  $("#loginOpenBtn").hidden = auth;
  $("#userChip").hidden = !auth;
  if (auth) {
    $("#userName").textContent = USER.username;
    $("#userRoleBadge").hidden = !admin;
  }

  $$(".auth-only").forEach(el => { el.hidden = !auth; });
  $$(".admin-only").forEach(el => {
    if (el.id === "msourceBox" || el.id === "mtextAdminBox" || el.id === "mMoveBox" || el.id === "tagInput") return;
    el.hidden = !admin;
  });
  $$(".local-admin-only").forEach(el => {
    if (el.closest("#modal")) return;
    el.hidden = !(admin && LOCAL_MODE);
  });
}

async function refreshSession() {
  try {
    const me = await apiGet("/api/auth/me");
    USER = me.user;
    updateRoleUI();
    if (USER.is_admin) {
      updateModBadge(me.pending_moderation_count || 0);
      resumeActiveTasks();
    } else {
      updateModBadge(0);
    }
    if (currentItem && $("#modal").classList.contains("open")) {
      renderModalRating(currentItem);
    }
    if (shouldAutoOpenLogin && !USER.authenticated) {
      shouldAutoOpenLogin = false;
      openAuthModal("login");
    }
  } catch (e) {
    console.error(e);
  }
}

function updateModBadge(count) {
  const badge = $("#modBadge");
  if (!badge) return;
  badge.textContent = String(count);
  badge.hidden = !count;
}

// ---------- Загрузка каталога с сервера ----------
function buildCatalogQuery(page = 1) {
  const params = new URLSearchParams();
  if (state.q.trim()) params.set("q", state.q.trim());
  if (state.folder) params.set("folder", state.folder);
  if (state.dur) params.set("dur", state.dur);
  if (state.orient) params.set("orient", state.orient);
  if (state.sort) params.set("sort", state.sort);
  const inc = [], exc = [];
  for (const [t, m] of Object.entries(state.tags)) {
    if (m === 1) inc.push(t);
    else if (m === -1) exc.push(t);
  }
  if (inc.length) params.set("include", inc.join(","));
  if (exc.length) params.set("exclude", exc.join(","));
  params.set("page", String(page));
  return params.toString();
}

let fetchSeq = 0;
async function loadCatalog({ append = false, page = 1 } = {}) {
  const seq = ++fetchSeq;
  try {
    const data = await apiGet("/api/catalog?" + buildCatalogQuery(page));
    if (seq !== fetchSeq) return;
    if (append) {
      const existingIds = new Set(CATALOG.items.map(x => x.id));
      for (const it of data.items) {
        if (!existingIds.has(it.id)) CATALOG.items.push(it);
      }
      CATALOG.page = data.page;
      CATALOG.has_more = data.has_more;
      CATALOG.total_filtered = data.total_filtered;
      CATALOG.total_all = data.total_all;
      CATALOG.total_pages = data.total_pages;
    } else {
      CATALOG = data;
      if (data.resolved_folder && state.folder && data.resolved_folder !== state.folder) {
        state.folder = data.resolved_folder;
      }
    }
    renderSide();
    renderGrid();
  } catch (e) {
    toast("Ошибка загрузки каталога: " + e.message);
  }
}

// ---------- Отрисовка боковой панели ----------
function renderSide() {
  const folders = CATALOG.folders || [];
  $("#folders").innerHTML =
    `<button data-f="" class="${!state.folder ? "on" : ""}"><span>Все мемы</span><span class="n">${CATALOG.folder_total || 0}</span></button>` +
    folders.map(f =>
      `<button data-f="${esc(f.name)}" class="${state.folder === f.name ? "on" : ""}"><span>${esc(f.label || catLabel(f.name))}</span><span class="n">${f.count || 0}</span></button>`
    ).join("");

  $("#durs").innerHTML = DURS.map(([k, l]) => `<button class="chip ${state.dur === k ? "on" : ""}" data-d="${k}">${l}</button>`).join("");
  $("#orients").innerHTML = ORIENTS.map(([k, l]) => `<button class="chip ${state.orient === k ? "on" : ""}" data-o="${k}">${l}</button>`).join("");

  const chip = (t, n, auto) => {
    const m = state.tags[t];
    return `<button class="chip ${auto ? "auto" : ""} ${m === 1 ? "on" : m === -1 ? "not" : ""}" data-t="${esc(t)}">${esc(t)} <span class="n">${n || 0}</span></button>`;
  };
  const manual = CATALOG.manual_tags || [];
  const auto = CATALOG.auto_tags || [];
  $("#tags").innerHTML = manual.map(x => chip(x.name, x.count, false)).join("") || '<span class="hint">Тегов пока нет</span>';
  $("#autotags").innerHTML = auto.map(x => chip(x.name, x.count, true)).join("");
  $("#tagList").innerHTML = manual.map(x => `<option value="${esc(x.name)}">`).join("");
}

// ---------- Отрисовка сетки ----------
let io;
function renderGrid() {
  const items = CATALOG.items || [];
  const fixedNote = CATALOG.layout_fixed ? " · исправлена раскладка" : "";
  $("#count").textContent = `Показано ${items.length} из ${CATALOG.total_filtered} (всего в каталоге: ${CATALOG.total_all})${fixedNote}`;
  const closeBtn = $("#asideCloseBtn");
  if (closeBtn) closeBtn.textContent = `✓ Показать (${CATALOG.total_filtered})`;

  const act = [];
  if (state.folder) act.push(`<button class="chip on" data-clear="folder">${esc(catLabel(state.folder))} ✕</button>`);
  if (state.dur) act.push(`<button class="chip on" data-clear="dur">${DURS.find(d => d[0] === state.dur)[1]} ✕</button>`);
  if (state.orient) act.push(`<button class="chip on" data-clear="orient">${ORIENTS.find(o => o[0] === state.orient)[1]} ✕</button>`);
  for (const [t, m] of Object.entries(state.tags)) {
    act.push(`<button class="chip ${m === 1 ? "on" : "not"}" data-clear-tag="${esc(t)}">${esc(t)} ✕</button>`);
  }
  $("#active").innerHTML = act.join("");
  $("#empty").hidden = items.length > 0;
  $("#pager").hidden = !CATALOG.has_more;

  const grid = $("#grid");
  grid.innerHTML = items.map((it, i) => `
    <div class="card" tabindex="0" data-i="${i}">
      <div class="thumb">
        ${it.kind === "audio" ? '<div class="audio-ph">🔊</div>' :
          it.thumb_url ? `<img class="bg" data-src="${esc(it.thumb_url)}" alt=""><img class="fg" data-src="${esc(it.thumb_url)}" alt="">` :
          `<video class="fg" data-poster="${esc(it.media_url)}#t=0.5" preload="none" muted></video>`}
        ${isNew(it) ? '<span class="badge new">НОВОЕ</span>' : ""}
        ${(it.auto || []).includes("гринскрин") ? '<span class="badge l">GS</span>' : ""}
        <span class="badge">${fmtDur(it.dur)}</span>
        <div class="prog"></div>
      </div>
      <div class="meta">
        <a class="title title-link" href="${esc(it.page_url || ("/memes/" + it.id + "/"))}" title="${esc(it.name)}">${esc(it.name)}</a>
        <div class="sub">${esc(catLabel(it.cat))}${(it.tags || []).length ? " · " + esc(it.tags.join(", ")) : ""}</div>
        <div class="card-stats">
          <span title="Просмотры">👁 ${it.views_count || 0}</span>
          <span title="Скачивания">⬇ ${it.downloads_count || 0}</span>
          ${it.rating_count ? `<span class="cstar" title="Рейтинг">★ ${fmtRating(it.rating_avg)}</span>` : ""}
        </div>
      </div>
    </div>`).join("");

  io && io.disconnect();
  io = new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    e.target.querySelectorAll("[data-src]").forEach(img => { img.src = img.dataset.src; img.removeAttribute("data-src"); });
    const v = e.target.querySelector("video[data-poster]");
    if (v) { v.preload = "metadata"; v.src = v.dataset.poster; v.removeAttribute("data-poster"); }
    io.unobserve(e.target);
  }), { root: $("#content"), rootMargin: "600px" });
  grid.querySelectorAll(".card").forEach(c => io.observe(c));
}

// ---------- Предпросмотр при наведении ----------
let hoverEl = null, hoverMedia = null, hoverTimer = null;
function stopHover() {
  clearTimeout(hoverTimer);
  if (hoverMedia) { hoverMedia.pause(); hoverMedia.removeAttribute("src"); hoverMedia.load(); hoverMedia.remove(); }
  if (hoverEl) hoverEl.querySelector(".prog").style.width = 0;
  hoverEl = hoverMedia = null;
}
function startHover(card) {
  if (hoverEl === card) return;
  stopHover();
  hoverEl = card;
  hoverTimer = setTimeout(() => {
    const it = CATALOG.items[+card.dataset.i];
    if (!it) return;
    const m = document.createElement(it.kind === "audio" ? "audio" : "video");
    m.src = it.media_url;
    m.volume = state.vol;
    m.muted = !state.sound;
    m.loop = true;
    m.playsInline = true;
    m.style.objectFit = "contain";
    const prog = card.querySelector(".prog");
    m.ontimeupdate = () => { if (m.duration) prog.style.width = (m.currentTime / m.duration * 100) + "%"; };
    card.querySelector(".thumb").insertBefore(m, card.querySelector(".badge"));
    hoverMedia = m;
    m.play().catch(() => { m.muted = true; m.play().catch(() => {}); });
  }, 120);
}

// ---------- Модальное окно просмотра мема ----------
function openModalByItem(it, idx = -1) {
  stopHover();
  currentIndex = idx;
  currentItem = it;
  const admin = !!USER.is_admin;
  const localAdmin = admin && LOCAL_MODE;

  const pl = $("#mplayer");
  pl.querySelectorAll("video,audio").forEach(m => { m.pause(); m.remove(); });
  const m = document.createElement(it.kind === "audio" ? "audio" : "video");
  m.src = it.media_url;
  m.controls = true;
  m.autoplay = true;
  m.volume = state.vol;
  m.muted = state.volMuted;
  m.addEventListener("volumechange", () => {
    state.vol = m.volume;
    state.volMuted = m.muted;
    store.set("vol", m.volume);
    store.set("volMuted", m.muted);
  });
  pl.append(m);

  const pageHref = it.page_url || ("/memes/" + it.id + "/");
  $("#mtitleLink").textContent = it.name;
  $("#mtitleLink").href = pageHref;
  const res = it.w ? ` · ${it.w}x${it.h}` : "";
  const mb = it.size ? ` · ${fmtMb(it.size)}` : "";
  let subHtml = `${esc(catLabel(it.cat))} · ${fmtDur(it.dur)}${res}${mb}`;
  if (admin && it.rel_path) subHtml += `<br>${esc(it.rel_path)}`;
  if (admin && it.audio_name) subHtml += `<br>Аудиодорожка: ${esc(it.audio_name)}`;
  $("#msub").innerHTML = subHtml;

  // Счетчики просмотров и скачиваний + фиксация просмотра
  $("#mViews").textContent = String(it.views_count || 0);
  $("#mDownloads").textContent = String(it.downloads_count || 0);
  apiPost(`/api/memes/${it.id}/view`, {}).then(res => {
    if (res && typeof res.views_count === "number") {
      it.views_count = res.views_count;
      if (currentItem && currentItem.id === it.id) {
        $("#mViews").textContent = String(res.views_count);
      }
      updateCardStatsDOM(it);
    }
  }).catch(() => {});

  // Пятизвездочный рейтинг
  modalStarHover = 0;
  renderModalRating(it);

  // Источник (только админ)
  const hasSource = admin && !!it.source;
  $("#msourceBox").hidden = !hasSource;
  if (hasSource) {
    $("#msource").href = it.source;
    $("#msource").textContent = it.source;
  }

  // Текст речи
  $("#mtextAdminBox").hidden = !admin;
  if (admin) {
    $("#mtext").value = it.text || "";
    $("#mtextPublicBox").hidden = true;
  } else {
    $("#mtextPublicBox").hidden = !it.text;
    $("#mtextPublic").textContent = it.text || "";
  }

  // Действия
  $("#bDownloadFile").href = it.download_url;
  $("#bPageLink").href = pageHref;
  $("#bCopyPath").hidden = !localAdmin;
  $("#bReveal").hidden = !localAdmin;
  $("#bOpen").hidden = !localAdmin;

  // Теги
  renderModalTags(it);
  $("#tagInput").hidden = !admin;

  // Перенос и удаление (только админ)
  $("#mMoveBox").hidden = !admin;
  if (admin) {
    const folders = [...new Set([...(CATALOG.all_folders || []), it.cat])];
    $("#mfolder").innerHTML = folders.map(f => `<option value="${esc(f)}" ${f === it.cat ? "selected" : ""}>${esc(catLabel(f))}</option>`).join("");
    $("#mname").value = it.name;
  }

  $("#mnavHint").textContent = localAdmin
    ? "← → соседний мем · Esc закрыть · C копировать путь · E проводник · Del удалить"
    : admin
    ? "← → соседний мем · Esc закрыть · Del удалить"
    : "← → соседний мем · Esc закрыть";

  $("#modal").classList.add("open");
}

function openModal(idx) {
  const it = CATALOG.items[idx];
  if (it) openModalByItem(it, idx);
}

function renderModalTags(it) {
  const admin = !!USER.is_admin;
  const tags = it.tags || [];
  $("#mtags").innerHTML = tags.map(t =>
    admin
      ? `<span class="chip" data-rm="${esc(t)}" title="Убрать тег">${esc(t)} ✕</span>`
      : `<span class="chip">${esc(t)}</span>`
  ).join("") || '<span class="hint" style="margin:0">Своих тегов нет</span>';
  $("#mauto").innerHTML = (it.auto || []).map(t => `<span class="chip auto">${esc(t)}</span>`).join("");
}

function closeModal() {
  $("#modal").classList.remove("open");
  $("#mplayer").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); m.remove(); });
  currentIndex = -1;
  currentItem = null;
}

function updateCardStatsDOM(it) {
  const idx = CATALOG.items.findIndex(x => x.id === it.id);
  if (idx < 0) return;
  const card = $(`#grid .card[data-i="${idx}"] .card-stats`);
  if (!card) return;
  card.innerHTML =
    `<span title="Просмотры">👁 ${it.views_count || 0}</span>` +
    `<span title="Скачивания">⬇ ${it.downloads_count || 0}</span>` +
    (it.rating_count ? `<span class="cstar" title="Рейтинг">★ ${fmtRating(it.rating_avg)}</span>` : "");
}

let modalStarHover = 0;

function closeRateConfirm() { $("#rateConfirmModal").classList.remove("open"); }
$("#rateConfirmClose").onclick = closeRateConfirm;
$("#rateConfirmNo").onclick = closeRateConfirm;
$("#rateConfirmModal").addEventListener("click", e => { if (e.target.id === "rateConfirmModal") closeRateConfirm(); });

function renderModalRating(it) {
  const box = $("#mRatingBox");
  if (!box || !it) return;
  const isAuth = !!USER.authenticated;
  const avg = Number(it.rating_avg || 0);
  const count = Number(it.rating_count || 0);
  const userRating = it.user_rating != null ? parseInt(it.user_rating, 10) : null;
  const canHover = isAuth && userRating === null;

  const pct = canHover && modalStarHover > 0
    ? (modalStarHover / 5) * 100
    : Math.max(0, Math.min(100, (avg / 5) * 100));

  const meter = $("#mStars");
  meter.classList.toggle("interactive", isAuth);
  meter.classList.toggle("locked", isAuth && userRating !== null);
  $$("#mStars [data-star]").forEach(btn => { btn.disabled = !isAuth; });
  $("#mStarsFill").style.width = pct.toFixed(2) + "%";
  $("#mRatingSummary").textContent = count > 0 ? `${fmtRating(avg)} (${count})` : "Нет оценок";

  if (isAuth) {
    if (canHover && modalStarHover > 0) {
      $("#mRatingHint").textContent = `Поставить оценку: ${modalStarHover} из 5`;
    } else if (userRating !== null) {
      $("#mRatingHint").textContent = `Твоя оценка: ${userRating} из 5 (кликни по звездам, чтобы изменить)`;
    } else {
      $("#mRatingHint").textContent = "Наведи и кликни по звездам, чтобы оценить";
    }
  } else {
    $("#mRatingHint").innerHTML = '<button type="button" class="rating-login-link" id="mRateLoginBtn">Войдите, чтобы поставить оценку</button>';
    const lb = $("#mRateLoginBtn");
    if (lb) lb.onclick = () => openAuthModal("login");
  }
}

async function submitModalRating(score) {
  if (!USER.authenticated || !currentItem) return;
  const it = currentItem;
  try {
    const res = await apiPost(`/api/memes/${it.id}/rate`, { score });
    it.rating_avg = res.rating_avg;
    it.rating_count = res.rating_count;
    it.user_rating = res.user_rating;
    modalStarHover = 0;
    renderModalRating(it);
    updateCardStatsDOM(it);
    toast(`Оценка ${res.user_rating}/5 сохранена`);
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
}

async function removeModalRating() {
  if (!USER.authenticated || !currentItem) return;
  const it = currentItem;
  try {
    const res = await apiDelete(`/api/memes/${it.id}/rate`);
    it.rating_avg = res.rating_avg;
    it.rating_count = res.rating_count;
    it.user_rating = null;
    modalStarHover = 0;
    closeRateConfirm();
    renderModalRating(it);
    updateCardStatsDOM(it);
    toast("Прошлая оценка удалена - можно выбрать новую");
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
}

$("#rateConfirmYes").onclick = removeModalRating;

$$("#mStars [data-star]").forEach(btn => {
  const starVal = parseInt(btn.dataset.star, 10);
  btn.addEventListener("mouseenter", () => {
    if (!USER.authenticated || !currentItem || currentItem.user_rating != null) return;
    modalStarHover = starVal;
    renderModalRating(currentItem);
  });
  btn.addEventListener("click", () => {
    if (!USER.authenticated || !currentItem) return;
    if (currentItem.user_rating != null) {
      $("#rateConfirmText").textContent = `Твоя текущая оценка: ${currentItem.user_rating} из 5. Прошлая оценка будет удалена, и ты сможешь выбрать новую.`;
      $("#rateConfirmModal").classList.add("open");
      return;
    }
    submitModalRating(starVal);
  });
});
$("#mStars").addEventListener("mouseleave", () => {
  if (modalStarHover !== 0 && currentItem) {
    modalStarHover = 0;
    renderModalRating(currentItem);
  }
});

$("#bDownloadFile").addEventListener("click", () => {
  if (!currentItem) return;
  currentItem.downloads_count = (currentItem.downloads_count || 0) + 1;
  $("#mDownloads").textContent = String(currentItem.downloads_count);
  updateCardStatsDOM(currentItem);
});

function replaceLocalItem(updated) {
  currentItem = updated;
  const i = CATALOG.items.findIndex(x => x.id === updated.id);
  if (i >= 0) {
    CATALOG.items[i] = updated;
    currentIndex = i;
  }
  renderModalTags(updated);
  const pageHref = updated.page_url || ("/memes/" + updated.id + "/");
  $("#bPageLink").href = pageHref;
  $("#mtitleLink").textContent = updated.name;
  $("#mtitleLink").href = pageHref;
  if (USER.is_admin) {
    $("#mname").value = updated.name;
    $("#mtext").value = updated.text || "";
  }
  loadCatalog({ page: 1 });
}

// ---------- Авторизация / Регистрация ----------
let authMode = "login";
function setAuthMode(mode) {
  authMode = mode;
  $("#tabLogin").classList.toggle("on", mode === "login");
  $("#tabRegister").classList.toggle("on", mode === "register");
  $("#authEmailWrap").hidden = mode !== "register";
  $("#authSubmit").textContent = mode === "login" ? "Войти" : "Зарегистрироваться";
  $("#authPassword").autocomplete = mode === "login" ? "current-password" : "new-password";
  $("#authErr").hidden = true;
}
function openAuthModal(mode = "login") {
  setAuthMode(mode);
  $("#authModal").classList.add("open");
  $("#authUsername").focus();
}
function closeAuthModal() { $("#authModal").classList.remove("open"); }

$("#loginOpenBtn").onclick = () => openAuthModal("login");
$("#tabLogin").onclick = () => setAuthMode("login");
$("#tabRegister").onclick = () => setAuthMode("register");
$("#authClose").onclick = closeAuthModal;
$("#authModal").addEventListener("click", e => { if (e.target.id === "authModal") closeAuthModal(); });

$("#authForm").onsubmit = async e => {
  e.preventDefault();
  $("#authErr").hidden = true;
  $("#authSubmit").disabled = true;
  try {
    const endpoint = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
    const payload = {
      username: $("#authUsername").value.trim(),
      password: $("#authPassword").value,
    };
    if (authMode === "register") payload.email = $("#authEmail").value.trim();
    await apiPost(endpoint, payload);
    $("#authPassword").value = "";
    closeAuthModal();
    await refreshSession();
    await loadCatalog({ page: 1 });
    toast(authMode === "login" ? "Добро пожаловать!" : "Аккаунт создан!");
  } catch (err) {
    $("#authErr").textContent = err.message;
    $("#authErr").hidden = false;
  } finally {
    $("#authSubmit").disabled = false;
  }
};

$("#logoutBtn").onclick = async () => {
  try {
    await apiPost("/api/auth/logout", {});
    closeModal();
    await refreshSession();
    await loadCatalog({ page: 1 });
    toast("Вы вышли из аккаунта");
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
};

// ---------- Загрузка видео пользователем ----------
function closeUploadModal() { $("#uploadModal").classList.remove("open"); }
$("#uploadBtn").onclick = () => {
  const folders = CATALOG.all_folders || [];
  const def = folders.find(f => f === "Новые (разобрать)" || f.startsWith("Новые")) || folders[0] || "";
  $("#upFolder").innerHTML = folders.map(f => `<option value="${esc(f)}" ${f === def ? "selected" : ""}>${esc(catLabel(f))}</option>`).join("");
  $("#upErr").hidden = true;
  $("#uploadModal").classList.add("open");
};
$("#uploadClose").onclick = closeUploadModal;
$("#uploadCancel").onclick = closeUploadModal;
$("#uploadModal").addEventListener("click", e => { if (e.target.id === "uploadModal") closeUploadModal(); });

$("#uploadForm").onsubmit = async e => {
  e.preventDefault();
  const file = $("#upFile").files[0];
  if (!file) return;
  $("#upErr").hidden = true;
  $("#upSubmit").disabled = true;
  $("#upSubmit").textContent = "Загружаю...";
  try {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("title", $("#upTitle").value.trim());
    fd.append("folder", $("#upFolder").value);
    fd.append("tags", $("#upTags").value.trim());
    await apiPost("/api/uploads", fd);
    $("#uploadForm").reset();
    closeUploadModal();
    toast("Отправлено на премодерацию!");
    if (USER.is_admin) refreshSession();
  } catch (err) {
    $("#upErr").textContent = err.message;
    $("#upErr").hidden = false;
  } finally {
    $("#upSubmit").disabled = false;
    $("#upSubmit").textContent = "⬆ Отправить на модерацию";
  }
};

// ---------- Мои загрузки ----------
function closeMyUploads() {
  $("#myUploadsModal").classList.remove("open");
  $("#myUploadsBody").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); });
}
const STATUS_LABELS = { pending: "На модерации", approved: "Одобрен", rejected: "Отклонен" };

async function loadMyUploads() {
  $("#myUploadsBody").innerHTML = '<div class="empty">Загрузка...</div>';
  try {
    const data = await apiGet("/api/uploads/mine");
    const items = data.items || [];
    $("#myUploadsSub").textContent = `Всего загрузок: ${items.length}`;
    if (!items.length) {
      $("#myUploadsBody").innerHTML = '<div class="empty">Ты еще не загружал мемы. Нажми «⬆ Загрузить».</div>';
      return;
    }
    $("#myUploadsBody").innerHTML = items.map(it => `
      <div class="mod-card">
        <div class="mod-media">
          ${it.kind === "audio"
            ? `<audio controls src="${esc(it.media_url)}"></audio>`
            : `<video controls preload="metadata" src="${esc(it.media_url)}" ${it.thumb_url ? `poster="${esc(it.thumb_url)}"` : ""}></video>`}
        </div>
        <div class="mod-fields">
          <div class="row" style="justify-content:space-between">
            <b>${esc(it.name)}</b>
            <span class="status-pill ${esc(it.status)}">${esc(STATUS_LABELS[it.status] || it.status)}</span>
          </div>
          <div class="ditem-sub">Папка: ${esc(catLabel(it.cat))} · ${fmtDur(it.dur)} · ${fmtMb(it.size)}</div>
          ${it.moderation_note ? `<div class="dlerr">Комментарий модератора: ${esc(it.moderation_note)}</div>` : ""}
          ${it.status !== "approved" ? `<div class="row"><button class="btn danger" data-cancel-up="${it.id}">🗑 Удалить заявку</button></div>` : ""}
        </div>
      </div>`).join("");
  } catch (err) {
    $("#myUploadsBody").innerHTML = `<div class="empty">Ошибка: ${esc(err.message)}</div>`;
  }
}

$("#myUploadsBtn").onclick = () => { $("#myUploadsModal").classList.add("open"); loadMyUploads(); };
$("#myUploadsClose").onclick = closeMyUploads;
$("#myUploadsModal").addEventListener("click", e => { if (e.target.id === "myUploadsModal") closeMyUploads(); });
$("#myUploadsBody").addEventListener("click", async e => {
  const btn = e.target.closest("[data-cancel-up]");
  if (!btn) return;
  if (!confirm("Удалить эту заявку на загрузку?")) return;
  try {
    await apiPost(`/api/uploads/${btn.dataset.cancelUp}/cancel`, {});
    toast("Заявка удалена");
    loadMyUploads();
    if (USER.is_admin) refreshSession();
  } catch (err) {
    toast("Ошибка: " + err.message);
  }
});

// ---------- Очередь модерации (админ) ----------
let modStatus = "pending";
function closeModModal() {
  $("#modModal").classList.remove("open");
  $("#modBody").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); });
}

async function loadModeration() {
  $("#modTabPending").classList.toggle("primary", modStatus === "pending");
  $("#modTabRejected").classList.toggle("primary", modStatus === "rejected");
  $("#modBody").innerHTML = '<div class="empty">Загрузка очереди...</div>';
  try {
    const data = await apiGet("/api/admin/moderation?status=" + modStatus);
    updateModBadge(data.pending_count || 0);
    const items = data.items || [];
    const folders = data.folders || CATALOG.all_folders || [];
    $("#modSub").textContent = `На модерации: ${data.pending_count || 0}`;
    if (!items.length) {
      $("#modBody").innerHTML = '<div class="empty">Очередь пуста.</div>';
      return;
    }
    $("#modBody").innerHTML = items.map(it => `
      <div class="mod-card" data-mod-id="${it.id}">
        <div class="mod-media">
          ${it.kind === "audio"
            ? `<audio controls src="${esc(it.media_url)}"></audio>`
            : `<video controls preload="metadata" src="${esc(it.media_url)}" ${it.thumb_url ? `poster="${esc(it.thumb_url)}"` : ""}></video>`}
        </div>
        <div class="mod-fields">
          <div class="row" style="justify-content:space-between">
            <span class="ditem-sub">Автор: <b>${esc(it.uploaded_by || "неизвестен")}</b> · ${fmtDur(it.dur)} · ${fmtMb(it.size)}</span>
            <span class="status-pill ${esc(it.status)}">${esc(STATUS_LABELS[it.status] || it.status)}</span>
          </div>
          <input class="field" data-mod-name value="${esc(it.name)}" placeholder="Название">
          <div class="dlrow">
            <select class="field" data-mod-folder>
              ${folders.map(f => `<option value="${esc(f)}" ${f === it.cat ? "selected" : ""}>${esc(catLabel(f))}</option>`).join("")}
            </select>
            <input class="field" data-mod-tags value="${esc((it.tags || []).join(", "))}" placeholder="Теги через запятую">
          </div>
          <textarea class="field" data-mod-text rows="2" placeholder="Текст речи">${esc(it.text || "")}</textarea>
          <div class="row">
            <button class="btn ok" data-mod-approve="${it.id}">✓ Одобрить и опубликовать</button>
            <input class="field" data-mod-note value="${esc(it.moderation_note || "")}" placeholder="Причина отклонения..." style="flex:1 1 180px">
            <button class="btn danger" data-mod-reject="${it.id}">✕ Отклонить</button>
          </div>
        </div>
      </div>`).join("");
  } catch (err) {
    $("#modBody").innerHTML = `<div class="empty">Ошибка: ${esc(err.message)}</div>`;
  }
}

$("#modBtn").onclick = () => { modStatus = "pending"; $("#modModal").classList.add("open"); loadModeration(); };
$("#modTabPending").onclick = () => { modStatus = "pending"; loadModeration(); };
$("#modTabRejected").onclick = () => { modStatus = "rejected"; loadModeration(); };
$("#modClose").onclick = closeModModal;
$("#modModal").addEventListener("click", e => { if (e.target.id === "modModal") closeModModal(); });

$("#modBody").addEventListener("click", async e => {
  const appBtn = e.target.closest("[data-mod-approve]");
  if (appBtn) {
    const card = appBtn.closest(".mod-card");
    appBtn.disabled = true;
    try {
      const tags = card.querySelector("[data-mod-tags]").value.split(",").map(s => s.trim()).filter(Boolean);
      const res = await apiPost(`/api/admin/moderation/${appBtn.dataset.modApprove}/approve`, {
        name: card.querySelector("[data-mod-name]").value.trim(),
        folder: card.querySelector("[data-mod-folder]").value,
        tags,
        text: card.querySelector("[data-mod-text]").value.trim(),
      });
      updateModBadge(res.pending_count || 0);
      toast("Мем одобрен и опубликован!");
      await loadModeration();
      await loadCatalog({ page: 1 });
    } catch (err) {
      toast("Ошибка: " + err.message);
      appBtn.disabled = false;
    }
    return;
  }
  const rejBtn = e.target.closest("[data-mod-reject]");
  if (rejBtn) {
    const card = rejBtn.closest(".mod-card");
    const note = card.querySelector("[data-mod-note]").value.trim();
    rejBtn.disabled = true;
    try {
      const res = await apiPost(`/api/admin/moderation/${rejBtn.dataset.modReject}/reject`, {
        note: note || "Не подходит под формат каталога",
        delete_file: false,
      });
      updateModBadge(res.pending_count || 0);
      toast("Загрузка отклонена");
      await loadModeration();
    } catch (err) {
      toast("Ошибка: " + err.message);
      rejBtn.disabled = false;
    }
  }
});

// ---------- Фоновые задачи (scan, download_url, monitor) ----------
let scanPollTimer = null;
function stopScanPoll() { clearTimeout(scanPollTimer); scanPollTimer = null; }

async function pollScanTask(taskId) {
  try {
    const { task } = await apiGet(`/api/admin/tasks/${taskId}`);
    const bar = $("#scanbar");
    if (task.running) {
      bar.hidden = false;
      $("#rescanBtn").textContent = "⟳ Сканирую...";
      $("#rescanBtn").disabled = true;
      const pct = task.total > 0 ? Math.min(100, Math.round(task.done / task.total * 100)) : Math.max(15, task.percent || 15);
      $("#scanPhase").textContent = task.total > 0 ? `${task.phase}: ${task.done}/${task.total}` : (task.phase || "Сканирование...");
      $("#scanCur").textContent = task.current || "";
      $("#scanFill").style.width = pct + "%";
      scanPollTimer = setTimeout(() => pollScanTask(taskId), 500);
      return;
    }
    bar.hidden = true;
    $("#rescanBtn").textContent = "⟳ Обновить";
    $("#rescanBtn").disabled = false;
    stopScanPoll();
    if (task.status === "failed") {
      toast("Ошибка сканирования: " + task.error);
    } else {
      await loadCatalog({ page: 1 });
      const r = task.result || {};
      toast(`Сканирование готово: +${r.added || 0} новых, всего ${r.total ?? CATALOG.total_all}`);
    }
  } catch (err) {
    $("#scanbar").hidden = true;
    $("#rescanBtn").textContent = "⟳ Обновить";
    $("#rescanBtn").disabled = false;
    stopScanPoll();
    toast("Ошибка: " + err.message);
  }
}

$("#rescanBtn").onclick = async () => {
  $("#rescanBtn").textContent = "⟳ Сканирую...";
  $("#rescanBtn").disabled = true;
  try {
    const res = await apiPost("/api/admin/rescan", {});
    pollScanTask(res.task.id);
  } catch (err) {
    toast("Ошибка: " + err.message);
    $("#rescanBtn").textContent = "⟳ Обновить";
    $("#rescanBtn").disabled = false;
  }
};

// Скачивание по ссылке (админ)
let dlPollTimer = null;
function stopDlPoll() { clearTimeout(dlPollTimer); dlPollTimer = null; }
function closeDl() { $("#dlModal").classList.remove("open"); }
function setDlBusy(busy) {
  ["#dlUrl", "#dlFolder", "#dlName", "#dlStartM", "#dlStartS", "#dlEndM", "#dlEndS", "#dlAudio", "#bStartDl", "#tcReset"].forEach(s => $(s).disabled = busy);
  $("#bStartDl").textContent = busy ? "Скачиваю..." : "⬇ Скачать";
}
function readTcSec(mSel, sSel) {
  const m = Number($(mSel).value.trim() || 0), s = Number($(sSel).value.trim() || 0);
  if (isNaN(m) || isNaN(s) || m < 0 || s < 0) return 0;
  return m * 60 + s;
}
function writeTcSec(mSel, sSel, sec) {
  const v = Math.max(0, Number(sec || 0));
  const m = Math.floor(v / 60), s = Math.round((v - m * 60) * 100) / 100;
  $(mSel).value = m; $(sSel).value = s;
}
function resetTc() { writeTcSec("#dlStartM", "#dlStartS", 0); writeTcSec("#dlEndM", "#dlEndS", 0); }
function syncEndMin() {
  const sSec = readTcSec("#dlStartM", "#dlStartS"), eSec = readTcSec("#dlEndM", "#dlEndS");
  if (sSec > 0 && eSec < sSec + 1) writeTcSec("#dlEndM", "#dlEndS", sSec + 1);
}
function bindTcPair(mSel, sSel, isStart) {
  const mEl = $(mSel), sEl = $(sSel);
  mEl.addEventListener("keydown", e => { if (e.key === ":" || e.key === "ж" || e.key === "Ж") { e.preventDefault(); sEl.focus(); sEl.select(); } });
  [mEl, sEl].forEach(el => {
    el.addEventListener("focus", () => el.select());
    el.addEventListener("mouseup", e => { e.preventDefault(); el.select(); });
    el.addEventListener("blur", () => { if (el.value.trim() === "" || Number(el.value) < 0) el.value = "0"; if (isStart) syncEndMin(); });
    if (isStart) el.addEventListener("input", syncEndMin);
    el.addEventListener("paste", e => {
      const txt = (e.clipboardData || window.clipboardData).getData("text").trim();
      const parts = txt.split(":").map(x => x.trim());
      if (parts.length === 2 && !isNaN(Number(parts[0])) && !isNaN(Number(parts[1]))) {
        e.preventDefault(); mEl.value = parts[0]; sEl.value = parts[1]; if (isStart) syncEndMin();
      } else if (parts.length === 3 && !isNaN(Number(parts[0])) && !isNaN(Number(parts[1])) && !isNaN(Number(parts[2]))) {
        e.preventDefault(); mEl.value = Number(parts[0]) * 60 + Number(parts[1]); sEl.value = parts[2]; if (isStart) syncEndMin();
      }
    });
  });
}
bindTcPair("#dlStartM", "#dlStartS", true);
bindTcPair("#dlEndM", "#dlEndS", false);
$("#tcReset").onclick = resetTc;

function renderDlLog(logs) {
  const el = $("#dlLog");
  if (!logs || !logs.length) { el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  el.textContent = logs.join("\n");
  el.scrollTop = el.scrollHeight;
}

async function pollDlTask(taskId) {
  try {
    const { task } = await apiGet(`/api/admin/tasks/${taskId}`);
    renderDlLog(task.logs);
    if (task.running) {
      $("#dlProg").hidden = false;
      $("#dlErr").hidden = true;
      setDlBusy(true);
      $("#dlPhase").textContent = task.phase || "Скачивание...";
      $("#dlDetail").textContent = task.current || "";
      $("#dlFill").style.width = Math.max(5, Math.min(100, task.percent || 5)) + "%";
      dlPollTimer = setTimeout(() => pollDlTask(taskId), 450);
      return;
    }
    stopDlPoll();
    setDlBusy(false);
    $("#dlProg").hidden = true;
    if (task.status === "failed") {
      $("#dlErr").textContent = task.error || "Ошибка загрузки";
      $("#dlErr").hidden = false;
      return;
    }
    await loadCatalog({ page: 1 });
    closeDl();
    $("#dlUrl").value = "";
    $("#dlName").value = "";
    resetTc();
    toast("Скачано: " + (task.result?.title || "готово"));
    const addedId = task.result?.meme_id;
    if (addedId) {
      const idx = CATALOG.items.findIndex(x => x.id === addedId);
      if (idx >= 0) openModal(idx);
    }
  } catch (err) {
    stopDlPoll();
    setDlBusy(false);
    $("#dlProg").hidden = true;
    $("#dlErr").textContent = err.message;
    $("#dlErr").hidden = false;
  }
}

$("#dlBtn").onclick = () => {
  const folders = CATALOG.all_folders || [];
  const def = folders.find(f => f === "Новые (разобрать)" || f.startsWith("Новые")) || folders[0] || "";
  const prev = $("#dlFolder").value;
  $("#dlFolder").innerHTML = folders.map(f => `<option value="${esc(f)}" ${(prev ? f === prev : f === def) ? "selected" : ""}>${esc(catLabel(f))}</option>`).join("");
  $("#dlErr").hidden = true;
  $("#dlModal").classList.add("open");
  $("#dlUrl").focus();
};
$("#dlClose").onclick = closeDl;
$("#dlCancel").onclick = closeDl;
$("#dlModal").addEventListener("click", e => { if (e.target.id === "dlModal") closeDl(); });
$("#bStartDl").onclick = async () => {
  const url = $("#dlUrl").value.trim();
  if (!url) { $("#dlErr").textContent = "Вставь ссылку на видео"; $("#dlErr").hidden = false; return; }
  const sSec = readTcSec("#dlStartM", "#dlStartS"), eSec = readTcSec("#dlEndM", "#dlEndS");
  const hasRange = sSec > 0 || eSec > 0;
  if (hasRange && (eSec - sSec) < 1) {
    $("#dlErr").textContent = "Минимальная длина отрезка - 1 секунда";
    $("#dlErr").hidden = false;
    return;
  }
  $("#dlErr").hidden = true;
  $("#dlProg").hidden = false;
  $("#dlPhase").textContent = "Постановка в очередь...";
  $("#dlDetail").textContent = "";
  $("#dlFill").style.width = "5%";
  renderDlLog(["[client] отправка задачи на сервер..."]);
  setDlBusy(true);
  try {
    const res = await apiPost("/api/admin/download", {
      url,
      folder: $("#dlFolder").value,
      name: $("#dlName").value.trim(),
      start: hasRange ? String(sSec) : "",
      end: hasRange ? String(eSec) : "",
      audio_only: $("#dlAudio").checked,
    });
    pollDlTask(res.task.id);
  } catch (err) {
    setDlBusy(false);
    $("#dlProg").hidden = true;
    $("#dlErr").textContent = err.message;
    $("#dlErr").hidden = false;
  }
};
$("#dlUrl").addEventListener("keydown", e => { if (e.key === "Enter") $("#bStartDl").click(); });

// Монитор задач (админ)
function closeTasksModal() { $("#tasksModal").classList.remove("open"); }
async function loadTasksList() {
  $("#tasksBody").innerHTML = '<div class="empty">Загрузка...</div>';
  try {
    const data = await apiGet("/api/admin/tasks");
    const tasks = data.tasks || [];
    if (!tasks.length) {
      $("#tasksBody").innerHTML = '<div class="empty">Фоновых задач еще не было.</div>';
      return;
    }
    $("#tasksBody").innerHTML = tasks.map(t => `
      <div class="dpair">
        <div class="dpair-head">
          <span><b>#${t.id}</b> ${esc(t.task_type_label)} · ${esc(t.phase || "")} (${t.percent || 0}%)</span>
          <span class="status-pill ${esc(t.status)}">${esc(t.status_label)}</span>
        </div>
        <div class="ditem-sub">Инициатор: ${esc(t.created_by || "система")} · ${esc((t.created_at || "").replace("T", " ").slice(0, 19))}</div>
        ${t.error ? `<div class="dlerr">${esc(t.error)}</div>` : ""}
        ${(t.logs && t.logs.length) ? `<pre class="dllog">${esc(t.logs.join("\n"))}</pre>` : ""}
      </div>`).join("");
  } catch (err) {
    $("#tasksBody").innerHTML = `<div class="empty">Ошибка: ${esc(err.message)}</div>`;
  }
}
$("#tasksBtn").onclick = () => { $("#tasksModal").classList.add("open"); loadTasksList(); };
$("#tasksRefreshBtn").onclick = loadTasksList;
$("#tasksClose").onclick = closeTasksModal;
$("#tasksModal").addEventListener("click", e => { if (e.target.id === "tasksModal") closeTasksModal(); });

async function resumeActiveTasks() {
  try {
    const data = await apiGet("/api/admin/tasks");
    const tasks = data.tasks || [];
    const activeScan = tasks.find(t => t.task_type === "scan" && t.running);
    if (activeScan) pollScanTask(activeScan.id);
    const activeDl = tasks.find(t => t.task_type === "download_url" && t.running);
    if (activeDl) pollDlTask(activeDl.id);
  } catch {}
}

// ---------- Дубликаты (админ) ----------
let dupePairs = [];
let dupeIgnoredCount = 0;

function closeDupes() {
  $("#dupesModal").classList.remove("open");
  $("#dupesBody").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); m.remove(); });
}

function renderDupes() {
  $("#dupesSub").textContent = `Кандидатов: ${dupePairs.length} · помечено «не дубликаты»: ${dupeIgnoredCount}`;
  if (!dupePairs.length) {
    $("#dupesBody").innerHTML = '<div class="empty">Возможных дубликатов не найдено.</div>';
    return;
  }
  const cardHtml = (it, side, idx) => {
    const res = it.w ? ` · ${it.w}x${it.h}` : "";
    const mb = it.size ? ` · ${fmtMb(it.size)}` : "";
    return `
      <div class="ditem">
        <div class="thumb" data-dplay="${esc(it.media_url)}" data-dkind="${esc(it.kind)}" title="Кликни для предпросмотра">
          ${it.kind === "audio" ? '<div class="audio-ph">🔊</div>' :
            it.thumb_url ? `<img class="bg" src="${esc(it.thumb_url)}" alt=""><img class="fg" src="${esc(it.thumb_url)}" alt="">` :
            `<video class="fg" src="${esc(it.media_url)}#t=0.5" preload="metadata" muted></video>`}
          <span class="badge">${fmtDur(it.dur)}</span>
        </div>
        <div class="ditem-meta">
          <div class="ditem-title">${esc(it.name)}</div>
          <div class="ditem-sub">${esc(catLabel(it.cat))} · ${fmtDur(it.dur)}${res}${mb}</div>
          <div class="ditem-act">
            <button class="btn danger" data-ddel="${idx}" data-side="${side}">🗑 Удалить этот</button>
            ${LOCAL_MODE ? `<button class="btn" data-drev="${it.id}">📂 В проводнике</button>` : ""}
          </div>
        </div>
      </div>`;
  };
  $("#dupesBody").innerHTML = dupePairs.map((pair, idx) => `
    <div class="dpair">
      <div class="dpair-head">
        <span class="dpair-reason">${esc(pair.reason)}</span>
        <button class="btn primary" data-dignore="${idx}">✓ Не дубликаты</button>
      </div>
      <div class="dpair-grid">
        ${cardHtml(pair.a, "a", idx)}
        ${cardHtml(pair.b, "b", idx)}
      </div>
    </div>`).join("");
}

$("#dupesBtn").onclick = async () => {
  $("#dupesBtn").disabled = true;
  $("#dupesSub").textContent = "Ищу дубликаты...";
  $("#dupesBody").innerHTML = '<div class="empty">Анализирую файлы и превью...</div>';
  $("#dupesModal").classList.add("open");
  try {
    const j = await apiGet("/api/admin/dupes");
    dupePairs = j.pairs || [];
    dupeIgnoredCount = j.ignored_count || 0;
    renderDupes();
  } catch (err) {
    $("#dupesBody").innerHTML = `<div class="empty">Ошибка: ${esc(err.message)}</div>`;
  }
  $("#dupesBtn").disabled = false;
};
$("#dClose").onclick = closeDupes;
$("#dupesModal").addEventListener("click", e => { if (e.target.id === "dupesModal") closeDupes(); });

$("#dupesBody").addEventListener("click", async e => {
  const play = e.target.closest("[data-dplay]");
  if (play) {
    const existing = play.querySelector("video.dvid,audio.dvid");
    if (existing) { existing.pause(); existing.remove(); return; }
    $("#dupesBody").querySelectorAll("video.dvid,audio.dvid").forEach(m => { m.pause(); m.remove(); });
    const kind = play.dataset.dkind;
    const m = document.createElement(kind === "audio" ? "audio" : "video");
    m.className = "dvid";
    m.src = play.dataset.dplay;
    m.controls = true;
    m.autoplay = true;
    m.volume = state.vol;
    m.muted = state.volMuted;
    if (kind === "audio") { m.style.position = "absolute"; m.style.bottom = "8px"; m.style.left = "8px"; m.style.width = "calc(100% - 16px)"; }
    play.append(m);
    return;
  }
  const rev = e.target.closest("[data-drev]");
  if (rev) { apiPost(`/api/admin/memes/${rev.dataset.drev}/reveal`, {}).catch(err => toast("Ошибка: " + err.message)); return; }

  const ign = e.target.closest("[data-dignore]");
  if (ign) {
    const idx = +ign.dataset.dignore;
    const pair = dupePairs[idx];
    if (!pair) return;
    ign.disabled = true;
    try {
      const res = await apiPost("/api/admin/dupes/ignore", { a_id: pair.a.id, b_id: pair.b.id });
      dupePairs.splice(idx, 1);
      dupeIgnoredCount = res.ignored_count ?? (dupeIgnoredCount + 1);
      renderDupes();
      toast("Пара исключена из дубликатов");
    } catch (err) { toast("Ошибка: " + err.message); ign.disabled = false; }
    return;
  }

  const del = e.target.closest("[data-ddel]");
  if (del) {
    const idx = +del.dataset.ddel, side = del.dataset.side;
    const pair = dupePairs[idx];
    if (!pair) return;
    const target = pair[side];
    const msg = LOCAL_MODE
      ? `Удалить мем «${target.name}»?\n\nФайл уйдет в Корзину Windows.`
      : `Удалить мем «${target.name}» с сервера безвозвратно?`;
    if (!confirm(msg)) return;
    $("#dupesBody").querySelectorAll("video.dvid,audio.dvid").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); m.remove(); });
    try {
      await apiPost(`/api/admin/memes/${target.id}/delete`, {});
      dupePairs = dupePairs.filter(p => p.a.id !== target.id && p.b.id !== target.id);
      renderDupes();
      loadCatalog({ page: 1 });
      toast(LOCAL_MODE ? "Удалено в Корзину" : "Удалено");
    } catch (err) { toast("Ошибка: " + err.message); }
  }
});

// ---------- События каталога и модалки ----------
let qTimer = null;
$("#q").addEventListener("input", e => {
  state.q = e.target.value;
  clearTimeout(qTimer);
  qTimer = setTimeout(() => { loadCatalog({ page: 1 }); $("#content").scrollTop = 0; }, 160);
});

$("#sort").value = state.sort;
$("#sort").onchange = e => { state.sort = e.target.value; store.set("sort", state.sort); loadCatalog({ page: 1 }); };

$("#size").value = state.size;
document.documentElement.style.setProperty("--card-w", state.size + "px");
$("#size").oninput = e => { state.size = +e.target.value; store.set("size", state.size); document.documentElement.style.setProperty("--card-w", state.size + "px"); };

function setSound(v) {
  state.sound = v;
  store.set("sound", v);
  $("#soundBtn").textContent = v ? "🔊 Звук" : "🔇 Звук";
  $("#soundBtn").classList.toggle("on", v);
  if (hoverMedia) hoverMedia.muted = !v;
}
setSound(state.sound);
$("#soundBtn").onclick = () => setSound(!state.sound);

$("#randomBtn").onclick = async () => {
  try {
    const res = await apiGet("/api/catalog/random?" + buildCatalogQuery(1));
    if (res.item) {
      const idx = CATALOG.items.findIndex(x => x.id === res.item.id);
      openModalByItem(res.item, idx);
    }
  } catch (err) { toast(err.message); }
};

$("#filtersBtn").onclick = () => $("#aside").classList.toggle("mob");
$("#asideCloseBtn").onclick = () => $("#aside").classList.remove("mob");
$("#clearTags").onclick = () => { state.tags = {}; loadCatalog({ page: 1 }); };
$("#loadMoreBtn").onclick = () => { if (CATALOG.has_more) loadCatalog({ append: true, page: CATALOG.page + 1 }); };

$("#aside").addEventListener("click", e => {
  const f = e.target.closest("[data-f]"), d = e.target.closest("[data-d]"), o = e.target.closest("[data-o]"), t = e.target.closest("[data-t]");
  if (f) { state.folder = f.dataset.f; store.set("folder", state.folder); }
  else if (d) state.dur = d.dataset.d;
  else if (o) state.orient = o.dataset.o;
  else if (t) {
    const k = t.dataset.t, m = state.tags[k];
    if (!m) state.tags[k] = 1;
    else if (m === 1) state.tags[k] = -1;
    else delete state.tags[k];
  } else return;
  loadCatalog({ page: 1 });
  $("#content").scrollTop = 0;
});

$("#active").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.clear === "folder") { state.folder = ""; store.set("folder", ""); }
  if (b.dataset.clear === "dur") state.dur = "";
  if (b.dataset.clear === "orient") state.orient = "";
  if (b.dataset.clearTag) delete state.tags[b.dataset.clearTag];
  loadCatalog({ page: 1 });
});

const grid = $("#grid");
grid.addEventListener("mouseover", e => { const c = e.target.closest(".card"); if (c) startHover(c); });
grid.addEventListener("mouseleave", stopHover);
grid.addEventListener("mouseout", e => { const c = e.target.closest(".card"); if (c && !c.contains(e.relatedTarget)) stopHover(); });
grid.addEventListener("click", e => {
  if (e.target.closest("a.title-link")) return;
  const c = e.target.closest(".card");
  if (c) openModal(+c.dataset.i);
});
grid.addEventListener("keydown", e => {
  if (e.target.closest("a.title-link")) return;
  const c = e.target.closest(".card");
  if (c && e.key === "Enter") openModal(+c.dataset.i);
});

$("#mclose").onclick = closeModal;
$("#modal").addEventListener("click", e => { if (e.target.id === "modal") closeModal(); });
$("#bCopyName").onclick = () => currentItem && copyText(currentItem.name);
$("#bCopyPath").onclick = () => currentItem?.full_path && copyText(currentItem.full_path);
$("#bReveal").onclick = () => currentItem && apiPost(`/api/admin/memes/${currentItem.id}/reveal`, {}).catch(err => toast("Ошибка: " + err.message));
$("#bOpen").onclick = () => {
  if (!currentItem) return;
  $("#mplayer").querySelectorAll("video,audio").forEach(m => m.pause());
  apiPost(`/api/admin/memes/${currentItem.id}/open`, {}).catch(err => toast("Ошибка: " + err.message));
};

async function saveTags(it, tags) {
  try {
    const res = await apiPost(`/api/admin/memes/${it.id}/tags`, { tags });
    replaceLocalItem(res.item);
    toast("Теги сохранены");
  } catch (err) { toast("Ошибка: " + err.message); }
}

$("#mtags").addEventListener("click", e => {
  const c = e.target.closest("[data-rm]");
  if (!c || !USER.is_admin || !currentItem) return;
  saveTags(currentItem, (currentItem.tags || []).filter(t => t !== c.dataset.rm));
});

$("#tagInput").addEventListener("keydown", e => {
  if (e.key !== "Enter" || !USER.is_admin || !currentItem) return;
  const v = e.target.value.trim().toLowerCase();
  if (!v) return;
  e.target.value = "";
  const next = [...new Set([...(currentItem.tags || []), ...v.split(",").map(s => s.trim()).filter(Boolean)])];
  saveTags(currentItem, next);
});

$("#bSaveText").onclick = async () => {
  if (!USER.is_admin || !currentItem) return;
  try {
    const res = await apiPost(`/api/admin/memes/${currentItem.id}/text`, { text: $("#mtext").value });
    replaceLocalItem(res.item);
    toast("Текст сохранен");
  } catch (err) { toast("Ошибка: " + err.message); }
};

$("#bRetranscribe").onclick = async () => {
  if (!USER.is_admin || !currentItem) return;
  const memeId = currentItem.id;
  $("#bRetranscribe").disabled = true;
  $("#bRetranscribe").textContent = "🎙 В очереди...";
  try {
    const { task } = await apiPost(`/api/admin/memes/${memeId}/retranscribe`, {});
    toast("Задача распознавания запущена");
    const poll = async () => {
      const { task: st } = await apiGet(`/api/admin/tasks/${task.id}`);
      if (st.running) { setTimeout(poll, 700); return; }
      $("#bRetranscribe").disabled = false;
      $("#bRetranscribe").textContent = "🎙 Перераспознать";
      if (st.status === "failed") { toast("Ошибка: " + st.error); return; }
      await loadCatalog({ page: 1 });
      if (currentItem && currentItem.id === memeId) {
        $("#mtext").value = st.result?.text || "";
      }
      toast("Текст обновлен");
    };
    setTimeout(poll, 500);
  } catch (err) {
    toast("Ошибка: " + err.message);
    $("#bRetranscribe").disabled = false;
    $("#bRetranscribe").textContent = "🎙 Перераспознать";
  }
};

$("#bMove").onclick = async () => {
  if (!USER.is_admin || !currentItem) return;
  try {
    const res = await apiPost(`/api/admin/memes/${currentItem.id}/move`, {
      folder: $("#mfolder").value,
      name: $("#mname").value.trim(),
    });
    replaceLocalItem(res.item);
    toast("Сохранено");
  } catch (err) { toast("Ошибка: " + err.message); }
};

$("#bDelete").onclick = async () => {
  if (!USER.is_admin || !currentItem) return;
  const msg = LOCAL_MODE
    ? `Удалить мем «${currentItem.name}»?\n\nФайл уйдет в Корзину Windows.`
    : `Удалить мем «${currentItem.name}» с сервера безвозвратно?`;
  if (!confirm(msg)) return;
  const idx = currentIndex;
  $("#mplayer").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); });
  try {
    await apiPost(`/api/admin/memes/${currentItem.id}/delete`, {});
    closeModal();
    await loadCatalog({ page: 1 });
    toast(LOCAL_MODE ? "Удалено в Корзину" : "Удалено");
    if (idx >= 0 && CATALOG.items.length) openModal(Math.min(idx, CATALOG.items.length - 1));
  } catch (err) { toast("Ошибка: " + err.message); }
};

// ---------- Горячие клавиши ----------
document.addEventListener("keydown", e => {
  const typing = /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName);
  const openModals = [
    ["#rateConfirmModal", closeRateConfirm],
    ["#authModal", closeAuthModal],
    ["#uploadModal", closeUploadModal],
    ["#myUploadsModal", closeMyUploads],
    ["#modModal", closeModModal],
    ["#tasksModal", closeTasksModal],
    ["#dlModal", closeDl],
    ["#dupesModal", closeDupes],
    ["#modal", closeModal],
  ];
  const anySubModal = openModals.slice(0, -1).some(([sel]) => $(sel).classList.contains("open"));
  const mainOpen = $("#modal").classList.contains("open");

  if (e.key === "Escape") {
    for (const [sel, fn] of openModals) {
      if ($(sel).classList.contains("open")) { fn(); return; }
    }
    if ($("#aside").classList.contains("mob")) { $("#aside").classList.remove("mob"); return; }
    if (typing) document.activeElement.blur();
    return;
  }
  if (typing || anySubModal) return;

  if (mainOpen) {
    if (e.key === "ArrowRight" && currentIndex >= 0 && currentIndex < CATALOG.items.length - 1) openModal(currentIndex + 1);
    else if (e.key === "ArrowLeft" && currentIndex > 0) openModal(currentIndex - 1);
    else if ((e.key.toLowerCase() === "c" || e.key.toLowerCase() === "с") && USER.is_admin && LOCAL_MODE && currentItem?.full_path) copyText(currentItem.full_path);
    else if ((e.key.toLowerCase() === "e" || e.key.toLowerCase() === "у") && USER.is_admin && LOCAL_MODE) $("#bReveal").click();
    else if (e.key === "Delete" && USER.is_admin) $("#bDelete").click();
    return;
  }

  if (e.key === "/" || e.key === ".") { e.preventDefault(); $("#q").focus(); $("#q").select(); }
  else if (e.key.toLowerCase() === "s" || e.key.toLowerCase() === "ы") setSound(!state.sound);
  else if (e.key.toLowerCase() === "r" || e.key.toLowerCase() === "к") $("#randomBtn").click();
});

// ---------- Старт ----------
updateRoleUI();
refreshSession();
loadCatalog({ page: 1 });
})();
