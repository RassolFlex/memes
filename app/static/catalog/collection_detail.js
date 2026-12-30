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

function readJsonEl(id, fallback) {
  try {
    const raw = $(id)?.textContent;
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

const LOCAL_MODE = document.body.dataset.localMode === "true";
const CAN_REVEAL = document.body.dataset.canReveal === "true";
const COLLECTION_ID = Number(document.body.dataset.collectionId || 0);

const USER = readJsonEl("#initial-user-data", { authenticated: false, is_admin: false });
const ITEMS = readJsonEl("#col-items-data", []);
const ALL_TAG_GROUPS = readJsonEl("#col-tag-groups-data", []);
const ALL_TAGS = readJsonEl("#col-all-tags-data", []);

const state = {
  sound: store.get("sound", false),
  vol: Math.max(0, Math.min(1, Number(store.get("vol", 0.8)))),
  volMuted: !!store.get("volMuted", false),
};

const fmtDur = d => { if (d == null) return ""; d = Math.round(d); return Math.floor(d / 60) + ":" + String(d % 60).padStart(2, "0"); };
const isSafeHttpUrl = u => /^https?:\/\//i.test(String(u || "").trim());
const fmtMb = b => b ? (b / 1048576).toFixed(1) + " МБ" : "";
const fmtRating = v => Number(v || 0).toFixed(1).replace(".", ",");

function toast(msg) {
  const t = $("#toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.remove("show"), 2000);
}

async function apiGet(url) {
  const r = await fetch(url, { credentials: "same-origin" });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

async function apiPost(url, body) {
  const r = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": getCookie("csrftoken") },
    body: JSON.stringify(body || {}),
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

// Сайдбар на мобилках и копирование ссылки подборки
const aside = $("#aside");
$("#detailFiltersBtn")?.addEventListener("click", () => aside?.classList.toggle("mob"));
$("#asideCloseBtn")?.addEventListener("click", () => aside?.classList.remove("mob"));

$("#copyColLinkBtn")?.addEventListener("click", async () => {
  const txt = $("#copyColLinkBtn").dataset.copy || window.location.href;
  try { await navigator.clipboard.writeText(txt); } catch {}
  toast("Ссылка на подборку скопирована");
});

// Звук при наведении
let hoverEl = null, hoverMedia = null, hoverTimer = null;
function setSound(v) {
  state.sound = v;
  store.set("sound", v);
  const btn = $("#soundBtn");
  if (btn) {
    btn.textContent = v ? "🔊 Звук" : "🔇 Звук";
    btn.classList.toggle("on", v);
  }
  if (hoverMedia) hoverMedia.muted = !v;
}
setSound(state.sound);
$("#soundBtn")?.addEventListener("click", () => setSound(!state.sound));

function stopHover() {
  clearTimeout(hoverTimer);
  if (hoverMedia) { hoverMedia.pause(); hoverMedia.removeAttribute("src"); hoverMedia.load(); hoverMedia.remove(); }
  if (hoverEl) {
    const p = hoverEl.querySelector(".prog");
    if (p) p.style.width = 0;
  }
  hoverEl = hoverMedia = null;
}

function startHover(card) {
  if (hoverEl === card) return;
  stopHover();
  hoverEl = card;
  hoverTimer = setTimeout(() => {
    const it = ITEMS[+card.dataset.i];
    if (!it) return;
    const m = document.createElement(it.kind === "audio" ? "audio" : "video");
    m.src = it.media_url;
    m.volume = state.vol;
    m.muted = !state.sound;
    m.loop = true;
    m.playsInline = true;
    m.style.objectFit = "contain";
    const prog = card.querySelector(".prog");
    m.ontimeupdate = () => { if (prog && m.duration) prog.style.width = (m.currentTime / m.duration * 100) + "%"; };
    const thumb = card.querySelector(".thumb");
    if (!thumb) return;
    thumb.insertBefore(m, thumb.querySelector(".badge"));
    hoverMedia = m;
    m.play().catch(() => { m.muted = true; m.play().catch(() => {}); });
  }, 120);
}

// Заполнение справочников для админа
if (USER.is_admin) {
  const manualTags = ALL_TAGS.filter(t => !t.is_system);
  if ($("#tagList")) $("#tagList").innerHTML = manualTags.map(x => `<option value="${esc(x.name)}">`).join("");
  if ($("#tagNewGroup")) {
    $("#tagNewGroup").innerHTML = ALL_TAG_GROUPS.map(g =>
      `<option value="${g.id}" ${g.slug === "topic" ? "selected" : ""}>${esc(g.name)}</option>`
    ).join("");
  }
}

// ---------- Модальное окно просмотра мема ----------
let currentIndex = -1;
let currentItem = null;
let modalStarHover = 0;

function renderCardStatsHtml(it) {
  return (
    `<span title="Просмотры">👁 ${it.views_count || 0}</span>` +
    `<span title="Скачивания">⬇ ${it.downloads_count || 0}</span>` +
    (it.rating_count ? `<span class="cstar" title="Рейтинг">★ ${fmtRating(it.rating_avg)} (${it.rating_count})</span>` : "")
  );
}

function updateCardDOM(it) {
  const card = $(`#colMemeGrid .card[data-meme-id="${it.id}"]`);
  if (!card) return;
  const stats = card.querySelector(".card-stats");
  if (stats) stats.innerHTML = renderCardStatsHtml(it);
  const titleEl = card.querySelector("a.title-link");
  if (titleEl) {
    titleEl.textContent = it.name;
    titleEl.title = it.name;
    if (it.page_url) titleEl.href = it.page_url;
  }
  const subEl = card.querySelector(".sub");
  const subTxt = (it.tags || []).slice(0, 4).join(", ") || (it.auto || []).slice(0, 3).join(", ");
  if (subEl) subEl.textContent = subTxt;
}

function renderModalTags(it) {
  const admin = !!USER.is_admin;
  const tagItems = it.tag_items || [];
  const manualItems = tagItems.filter(t => t.is_manual);
  const autoItems = tagItems.filter(t => t.is_auto && !t.is_manual);

  if (manualItems.length) {
    $("#mtags").innerHTML = manualItems.map(t => {
      const dot = t.group_color ? `<span class="tg-dot sm" style="background:${esc(t.group_color)}"></span>` : "";
      const style = t.group_color ? ` style="--tag-c:${esc(t.group_color)}"` : "";
      const titleAttr = t.group_name ? ` title="${esc(t.group_name)}${admin ? " (клик - убрать)" : ""}"` : "";
      return admin
        ? `<span class="chip" data-rm="${esc(t.name)}"${style}${titleAttr}>${dot}${esc(t.name)} ✕</span>`
        : `<span class="chip"${style}${titleAttr}>${dot}${esc(t.name)}</span>`;
    }).join("");
  } else {
    $("#mtags").innerHTML = '<span class="hint" style="margin:0">Своих тегов нет</span>';
  }
  $("#mauto").innerHTML = autoItems.map(t => `<span class="chip auto" title="${esc(t.group_name || "Служебный")}">${esc(t.name)}</span>`).join("");
}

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
    if (canHover && modalStarHover > 0) $("#mRatingHint").textContent = `Поставить оценку: ${modalStarHover} из 5`;
    else if (userRating !== null) $("#mRatingHint").textContent = `Твоя оценка: ${userRating} из 5 (кликни по звездам, чтобы изменить)`;
    else $("#mRatingHint").textContent = "Наведи и кликни по звездам, чтобы оценить";
  } else {
    $("#mRatingHint").innerHTML = '<a href="/?login=1" class="rating-login-link">Войдите, чтобы поставить оценку</a>';
  }
}

async function loadMemeCollections(memeId) {
  const box = $("#mColChips");
  if (!box || !USER.authenticated) return;
  box.innerHTML = '<span class="hint" style="margin:0">Загрузка...</span>';
  try {
    const data = await apiGet(`/api/collections?meme_id=${memeId}`);
    if (!currentItem || currentItem.id !== memeId) return;
    const editable = [
      ...(data.mine || []),
      ...((USER.is_admin ? (data.editorial || []) : []).filter(c => c.mode !== "smart")),
    ];
    if (!editable.length) {
      box.innerHTML = '<span class="hint" style="margin:0">Создай первую коллекцию ниже</span>';
      return;
    }
    box.innerHTML = editable.map(c => {
      const inCol = !!c.contains_meme;
      const isExcl = c.item_role === "excluded";
      const cls = isExcl ? "mcol-chip excl" : inCol ? "mcol-chip in" : "mcol-chip";
      const prefix = isExcl ? "🚫" : inCol ? "✓" : "+";
      const tag = c.is_editorial ? " [ред.]" : "";
      return `<button type="button" class="${cls}" data-mcol-toggle="${c.id}" data-mcol-mode="${esc(c.mode)}" title="Клик - добавить/убрать">${prefix} ${esc(c.title)}${tag}</button>`;
    }).join("");
  } catch (err) {
    box.innerHTML = `<span class="hint" style="margin:0">Ошибка: ${esc(err.message)}</span>`;
  }
}

function openModal(idx) {
  const it = ITEMS[idx];
  if (!it) return;
  stopHover();
  currentIndex = idx;
  currentItem = it;
  const admin = !!USER.is_admin;
  const canReveal = admin && CAN_REVEAL;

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
  const metaParts = [];
  if (it.dur != null) metaParts.push(fmtDur(it.dur));
  if (it.w && it.h) metaParts.push(`${it.w}x${it.h}`);
  if (it.size) metaParts.push(fmtMb(it.size));
  if (it.added) metaParts.push(it.added);
  let subHtml = esc(metaParts.join(" · "));
  if (admin && it.rel_path) subHtml += `<br>media/${esc(it.rel_path)}`;
  if (admin && it.audio_name) subHtml += `<br>Аудиодорожка: ${esc(it.audio_name)}`;
  $("#msub").innerHTML = subHtml;

  $("#mViews").textContent = String(it.views_count || 0);
  $("#mDownloads").textContent = String(it.downloads_count || 0);
  apiPost(`/api/memes/${it.id}/view`, {}).then(res => {
    if (res && typeof res.views_count === "number") {
      it.views_count = res.views_count;
      if (currentItem && currentItem.id === it.id) $("#mViews").textContent = String(res.views_count);
      updateCardDOM(it);
    }
  }).catch(() => {});

  modalStarHover = 0;
  renderModalRating(it);

  const hasSource = admin && isSafeHttpUrl(it.source);
  $("#msourceBox").hidden = !hasSource;
  if (hasSource) {
    $("#msource").href = it.source;
    $("#msource").textContent = it.source;
  }

  $("#mtextAdminBox").hidden = !admin;
  if (admin) {
    $("#mtext").value = it.text || "";
    $("#mtextPublicBox").hidden = true;
  } else {
    $("#mtextPublicBox").hidden = !it.text;
    $("#mtextPublic").textContent = it.text || "";
  }

  $("#bDownloadFile").href = it.download_url;
  $("#bPageLink").href = pageHref;
  $("#bReveal").hidden = !canReveal;

  const colBox = $("#mColBox");
  if (colBox) {
    colBox.hidden = !USER.authenticated;
    if (USER.authenticated) loadMemeCollections(it.id);
  }

  renderModalTags(it);
  $("#tagAddRow").hidden = !admin;
  $("#mMoveBox").hidden = !admin;
  if (admin) $("#mname").value = it.name;

  $("#mnavHint").textContent = canReveal
    ? "← → соседний мем · Esc закрыть · E проводник · Del удалить"
    : admin
    ? "← → соседний мем · Esc закрыть · Del удалить"
    : "← → соседний мем · Esc закрыть";

  $("#modal").classList.add("open");
}

function closeModal() {
  $("#modal").classList.remove("open");
  $("#mplayer").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); m.remove(); });
  currentIndex = -1;
  currentItem = null;
}

function replaceLocalItem(updated) {
  currentItem = updated;
  const idx = ITEMS.findIndex(x => x.id === updated.id);
  if (idx >= 0) {
    ITEMS[idx] = updated;
    currentIndex = idx;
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
  updateCardDOM(updated);
}

// ---------- События сетки подборки ----------
const grid = $("#colMemeGrid");
if (grid) {
  grid.addEventListener("mouseover", e => { const c = e.target.closest(".card"); if (c) startHover(c); });
  grid.addEventListener("mouseleave", stopHover);
  grid.addEventListener("mouseout", e => { const c = e.target.closest(".card"); if (c && !c.contains(e.relatedTarget)) stopHover(); });

  grid.addEventListener("click", async e => {
    const rmBtn = e.target.closest("[data-col-rm]");
    if (rmBtn) {
      e.preventDefault();
      e.stopPropagation();
      const memeId = Number(rmBtn.dataset.colRm);
      rmBtn.disabled = true;
      try {
        const res = await apiPost(`/api/collections/${COLLECTION_ID}/items`, { meme_id: memeId, action: "remove" });
        const card = rmBtn.closest(".col-meme-card");
        if (card) card.remove();
        const idx = ITEMS.findIndex(x => x.id === memeId);
        if (idx >= 0) ITEMS.splice(idx, 1);
        $$("#colMemeGrid .card").forEach((el, i) => { el.dataset.i = String(i); });
        if ($("#colCountPill") && typeof res.memes_count === "number") {
          $("#colCountPill").textContent = `${res.memes_count} мемов`;
        }
        toast("Мем убран из подборки");
      } catch (err) {
        rmBtn.disabled = false;
        toast("Ошибка: " + err.message);
      }
      return;
    }
    if (e.target.closest("a.title-link")) return;
    const c = e.target.closest(".card");
    if (c) openModal(+c.dataset.i);
  });

  grid.addEventListener("keydown", e => {
    if (e.target.closest("a.title-link") || e.target.closest("[data-col-rm]")) return;
    const c = e.target.closest(".card");
    if (c && e.key === "Enter") openModal(+c.dataset.i);
  });
}

// ---------- События модалки ----------
$("#mclose").onclick = closeModal;
$("#modal").addEventListener("click", e => { if (e.target.id === "modal") closeModal(); });

$("#bDownloadFile").addEventListener("click", () => {
  if (!currentItem) return;
  currentItem.downloads_count = (currentItem.downloads_count || 0) + 1;
  $("#mDownloads").textContent = String(currentItem.downloads_count);
  updateCardDOM(currentItem);
});

$("#bReveal").onclick = () => currentItem && apiPost(`/api/admin/memes/${currentItem.id}/reveal`, {}).catch(err => toast("Ошибка: " + err.message));

// Рейтинг
function closeRateConfirm() { $("#rateConfirmModal").classList.remove("open"); }
$("#rateConfirmClose").onclick = closeRateConfirm;
$("#rateConfirmNo").onclick = closeRateConfirm;
$("#rateConfirmModal").addEventListener("click", e => { if (e.target.id === "rateConfirmModal") closeRateConfirm(); });

async function submitRating(score) {
  if (!USER.authenticated || !currentItem) return;
  const it = currentItem;
  try {
    const res = await apiPost(`/api/memes/${it.id}/rate`, { score });
    it.rating_avg = res.rating_avg;
    it.rating_count = res.rating_count;
    it.user_rating = res.user_rating;
    modalStarHover = 0;
    renderModalRating(it);
    updateCardDOM(it);
    toast(`Оценка ${res.user_rating}/5 сохранена`);
  } catch (err) { toast("Ошибка: " + err.message); }
}

$("#rateConfirmYes").onclick = async () => {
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
    updateCardDOM(it);
    toast("Прошлая оценка удалена - можно выбрать новую");
  } catch (err) { toast("Ошибка: " + err.message); }
};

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
    submitRating(starVal);
  });
});
$("#mStars").addEventListener("mouseleave", () => {
  if (modalStarHover !== 0 && currentItem) { modalStarHover = 0; renderModalRating(currentItem); }
});

// 1-клик добавление в коллекцию
$("#mColChips").addEventListener("click", async e => {
  const btn = e.target.closest("[data-mcol-toggle]");
  if (!btn || !currentItem || !USER.authenticated) return;
  btn.disabled = true;
  try {
    const res = await apiPost(`/api/collections/${btn.dataset.mcolToggle}/items`, {
      meme_id: currentItem.id,
      action: "toggle",
      role: btn.dataset.mcolMode === "hybrid" ? "pinned" : "manual",
    });
    toast(res.contains_meme ? "Добавлено в коллекцию" : "Убрано из коллекции");
    await loadMemeCollections(currentItem.id);
  } catch (err) {
    toast("Ошибка: " + err.message);
    btn.disabled = false;
  }
});

$("#mColQuickForm").onsubmit = async e => {
  e.preventDefault();
  if (!USER.authenticated || !currentItem) return;
  const title = $("#mColQuickName").value.trim();
  if (!title) return;
  try {
    const created = await apiPost("/api/collections", { title, visibility: "private" });
    $("#mColQuickName").value = "";
    await apiPost(`/api/collections/${created.collection.id}/items`, {
      meme_id: currentItem.id,
      action: "add",
      role: "manual",
    });
    toast(`Создано «${title}» и добавлен мем`);
    await loadMemeCollections(currentItem.id);
  } catch (err) { toast("Ошибка: " + err.message); }
};

// Админские правки прямо из модалки подборки
async function saveTags(it, tags, newGroupId = null) {
  try {
    const payload = { tags };
    if (newGroupId) payload.new_tag_group_id = Number(newGroupId);
    const res = await apiPost(`/api/admin/memes/${it.id}/tags`, payload);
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
  saveTags(currentItem, next, $("#tagNewGroup")?.value || null);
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
      if (currentItem && currentItem.id === memeId) {
        currentItem.text = st.result?.text || "";
        $("#mtext").value = currentItem.text;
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
    const res = await apiPost(`/api/admin/memes/${currentItem.id}/rename`, { name: $("#mname").value.trim() });
    replaceLocalItem(res.item);
    toast("Название сохранено");
  } catch (err) { toast("Ошибка: " + err.message); }
};

$("#bDelete").onclick = async () => {
  if (!USER.is_admin || !currentItem) return;
  const msg = LOCAL_MODE
    ? `Удалить мем «${currentItem.name}»?\n\nФайл уйдет в Корзину Windows.`
    : `Удалить мем «${currentItem.name}» с сервера безвозвратно?`;
  if (!confirm(msg)) return;
  const delId = currentItem.id;
  const idx = currentIndex;
  $("#mplayer").querySelectorAll("video,audio").forEach(m => { m.pause(); m.removeAttribute("src"); m.load(); });
  try {
    await apiPost(`/api/admin/memes/${delId}/delete`, {});
    closeModal();
    const card = $(`#colMemeGrid .card[data-meme-id="${delId}"]`);
    if (card) card.remove();
    const pos = ITEMS.findIndex(x => x.id === delId);
    if (pos >= 0) ITEMS.splice(pos, 1);
    $$("#colMemeGrid .card").forEach((el, i) => { el.dataset.i = String(i); });
    if ($("#colCountPill")) $("#colCountPill").textContent = `${ITEMS.length} мемов`;
    toast(LOCAL_MODE ? "Удалено в Корзину" : "Удалено");
    if (idx >= 0 && ITEMS.length) openModal(Math.min(idx, ITEMS.length - 1));
  } catch (err) { toast("Ошибка: " + err.message); }
};

// Горячие клавиши
document.addEventListener("keydown", e => {
  const typing = /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName);
  if (e.key === "Escape") {
    if ($("#rateConfirmModal").classList.contains("open")) { closeRateConfirm(); return; }
    if ($("#modal").classList.contains("open")) { closeModal(); return; }
    if (aside?.classList.contains("mob")) { aside.classList.remove("mob"); return; }
    if (typing) document.activeElement.blur();
    return;
  }
  if (typing || $("#rateConfirmModal").classList.contains("open") || e.ctrlKey || e.metaKey || e.altKey) return;

  if ($("#modal").classList.contains("open")) {
    if (e.key === "ArrowRight" && currentIndex >= 0 && currentIndex < ITEMS.length - 1) openModal(currentIndex + 1);
    else if (e.key === "ArrowLeft" && currentIndex > 0) openModal(currentIndex - 1);
    else if ((e.key.toLowerCase() === "e" || e.key.toLowerCase() === "у") && USER.is_admin && CAN_REVEAL) $("#bReveal").click();
    else if (e.key === "Delete" && USER.is_admin) $("#bDelete").click();
    return;
  }
  if (e.key.toLowerCase() === "s" || e.key.toLowerCase() === "ы") setSound(!state.sound);
});
})();
