/* ClipSort front-end. Plain JavaScript, no framework: talks to the Python engine via POST /api/<method>. */
"use strict";

const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (id, cls = "") => `<svg class="i ${cls}"><use href="#i-${id}"/></svg>`;

async function api(name, args = {}) {
  const r = await fetch("/api/" + name, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-ClipSort-Token": TOKEN },
    body: JSON.stringify(args),
  });
  const j = await r.json();
  if (!j.ok) throw new Error(j.error || "Something went wrong");
  return j.data;
}

const S = {
  settings: {}, levelsMeta: {}, clips: [], sessions: [], byId: new Map(), sessById: new Map(),
  filters: {}, search: "", selected: new Set(), anchor: null, view: "import", hasExif: false, lastResult: null,
};
let PROFILE_GROUPS = { Log: ["V-Log"], HDR: ["HLG"], Standard: ["Rec.709"] };  // replaced from the engine at boot
const PROFILE_SOURCE = {
  metadata: "Read from the clip's metadata", sidecar: "Read from the camera's sidecar file",
  "colour tags": "From the clip's colour tags", guess: "Guessed: 10-bit and untagged, so assumed to be this camera's log",
};

/* ------------------------------------------------------------------ appearance */
function applyTheme(t) {
  if (!["light", "dark", "system"].includes(t)) t = "system";
  document.documentElement.dataset.theme = t;
  $$("#theme-seg button").forEach((b) => b.classList.toggle("on", b.dataset.themeSet === t));
}
$("#theme-seg").addEventListener("click", (e) => {
  const b = e.target.closest("[data-theme-set]"); if (!b) return;
  applyTheme(b.dataset.themeSet);
  S.settings.theme = b.dataset.themeSet;
  api("save_settings", { settings: { theme: b.dataset.themeSet } }).catch(() => {});
});
applyTheme(document.documentElement.dataset.theme);

/* ------------------------------------------------------------------ helpers */
const roll = (c) => c.roll_override || c.roll_auto || "B-Roll";
const profile = (c) => c.profile_override || c.profile;

/* content tags (auto-tagging). Off by default; everything below hides itself when it's off. */
let CONTENT_TAGS = ["Interview", "Talking head"];  // replaced from the engine (autotag.CONTENT_TAGS) at boot
let PEOPLE_TAGS = ["Interview", "Talking head"];   // the first few of CONTENT_TAGS
const NO_TAG = "No tag", NOT_ANALYSED = "Not analysed";
const autotagOn = () => !!(S.settings.autotag && S.autotagAvailable);
const analysed = (c) => !!(c.autotag && c.autotag.signals);
// Your choice if you made one ("" means you chose no tag), otherwise the suggestion. null = none.
const contentTag = (c) => (c.tag_override != null ? c.tag_override || null : c.autotag?.tag || null);
const tagIsSuggested = (c) => c.tag_override == null && !!c.autotag?.tag;
function contentFacetValue(c) {
  if (c.media_type !== "video") return null;
  if (c.tag_override == null && !analysed(c)) return NOT_ANALYSED;
  return contentTag(c) || NO_TAG;
}
// One line explaining a suggestion, e.g. "Suggested (82%): 1 face, camera 91% steady, 64% speech"
function signalsText(c) {
  const g = c.autotag?.signals; if (!g) return "";
  const parts = [`${g.faces} face${g.faces === 1 ? "" : "s"}`,
    g.steadiness == null ? "steadiness unknown" : `camera ${Math.round(g.steadiness * 100)}% steady`,
    `${Math.round(g.speech_ratio * 100)}% speech`];
  return parts.join(", ");
}
// "Water 82% · Nature 9% · Landscape 4%": the three best scene matches (share of the total)
const scenesText = (c) => (c.autotag?.scenes || []).map(([t, , share]) => `${t} ${Math.round(share * 100)}%`).join(" · ");
function tagTitle(c) {
  if (!tagIsSuggested(c)) return "Set by you";
  const why = c.autotag.kind === "scene" ? `looks most like ${scenesText(c)}` : signalsText(c);
  return `Suggested (${Math.round((c.autotag.confidence || 0) * 100)}% confidence): ${why}`;
}
const fmtDur = (s) => { if (s == null) return ""; s = Math.round(s); const m = Math.floor(s / 60); return `${m}:${String(s % 60).padStart(2, "0")}`; };
const fmtBytes = (b) => { if (!b) return "0 MB"; const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; } return `${b.toFixed(b < 10 && i > 1 ? 1 : 0)} ${u[i]}`; };
const fmtTime = (iso) => iso ? iso.slice(11, 16) : "";
const fileUrl = (name) => `/thumb/${name}?t=${encodeURIComponent(TOKEN)}`;  // thumbnails + filmstrips
const thumbUrl = (c) => c.thumb ? fileUrl(c.thumb) : null;
const typeIcon = (c) => ({ video: "film", photo: "image", audio: "mic" }[c.media_type] || "film");
const orientIcon = (o) => ({ Vertical: "vert", Horizontal: "horiz", Square: "square" }[o]);

let toastTimer;
// warn: a heads-up that needs reading, so it uses the warning colour and stays up longer
function toast(msg, err = false, warn = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "") + (warn ? " warn" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), warn ? 9000 : 3200);
}

function confirmModal(title, body, okLabel = "Confirm", danger = false) {
  return new Promise((resolve) => {
    $("#modal-body").innerHTML = `<h3>${esc(title)}</h3><p>${body}</p>
      <div class="modal-actions"><button class="btn ghost" data-r="0">Cancel</button><button class="btn ${danger ? "danger" : "primary"}" data-r="1">${esc(okLabel)}</button></div>`;
    $("#modal").classList.remove("hidden");
    $("#modal-body").onclick = (e) => {
      const b = e.target.closest("[data-r]"); if (!b) return;
      $("#modal").classList.add("hidden"); resolve(b.dataset.r === "1");
    };
  });
}

async function chooseFolder() {
  if (window.pywebview && window.pywebview.api && window.pywebview.api.choose_folder) {
    try { return await window.pywebview.api.choose_folder(); } catch (e) { return null; }
  }
  toast("Paste the folder path into the box (browser mode).");
  return null;
}

/* ------------------------------------------------------------------ navigation */
function show(view) {
  if (PV.id && view !== "review") closePreview();
  S.view = view;
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
  $$(".step").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".rail-link").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view === "organise") renderOrganise();
  if (view === "settings") renderSettings();
}
function enableSteps(on) {
  $$('.step[data-view="review"], .step[data-view="organise"]').forEach((b) => (b.disabled = !on));
  $('.step[data-view="import"]').classList.toggle("done", on);
}
$("#steps").addEventListener("click", (e) => { const b = e.target.closest(".step"); if (b && !b.disabled) show(b.dataset.view); });
$$(".rail-link").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));

/* ------------------------------------------------------------------ import + scanning */
function renderRecents() {
  const r = (S.settings.recent_sources || []).slice(0, 4);
  $("#recents").innerHTML = r.length ? `<div class="recents-h">Recent</div>` +
    r.map((p) => `<button class="recent" data-path="${esc(p)}">${icon("folder")}<span>${esc(p)}</span></button>`).join("") : "";
}
$("#recents").addEventListener("click", (e) => { const b = e.target.closest(".recent"); if (b) startScan(b.dataset.path); });
$("#btn-choose-source").addEventListener("click", async () => { const p = await chooseFolder(); if (p) startScan(p); });
$("#btn-scan-path").addEventListener("click", () => { const p = $("#source-path").value.trim(); if (p) startScan(p); });
$("#source-path").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#btn-scan-path").click(); });
$("#btn-cancel-scan").addEventListener("click", () => api("cancel_scan"));

async function startScan(path) {
  try {
    const r = await api("scan", { source: path });
    if (!r.ok) return toast(r.message, true);
    if (r.warning) toast(r.warning, false, true);
    else if (r.scene_hint && !S.sceneHintShown) {
      S.sceneHintShown = true;  // once per session is enough
      toast("Scene tags (Landscape, Food, Water …) are skipped until you download the scene model in Settings › Auto-tagging. People tags still work.", false, true);
    }
  } catch (e) { return toast(e.message, true); }
  show("import");
  $("#import-idle").classList.add("hidden");
  $("#import-scanning").classList.remove("hidden");
  pollScan();
}

// Time left, said the way a person would: never exact, and calmer the further away it is.
function fmtLeft(s) {
  if (s < 10) return "A few seconds left";
  if (s < 45) return `About ${Math.round(s / 10) * 10} seconds left`;
  if (s < 60) return "Less than a minute left";
  if (s < 90) return "About a minute left";
  const m = Math.round(s / 60);
  if (m < 60) return `About ${m} min left`;
  const h = Math.floor(m / 60), rest = Math.round((m % 60) / 10) * 10;
  return `About ${h} h${rest ? ` ${rest} min` : ""} left`;
}
const NO_ETA_PHASES = new Set(["Starting", "Finding media"]);
function scanEtaText(p) {
  if (NO_ETA_PHASES.has(p.phase)) return "";
  if (p.quick) return "Already analysed, so this will be quick";
  if (p.eta == null) return "Working out the time left…";
  return fmtLeft(p.eta);
}

function pollScan() {
  const tick = async () => {
    let p;
    try { p = await api("scan_progress"); } catch (e) { return setTimeout(tick, 800); }
    const finding = p.phase === "Finding media" || p.phase === "Starting";
    const pct = p.total ? Math.round((p.done / p.total) * 100) : 0;
    $("#scan-ring").style.strokeDashoffset = 326.7 * (1 - pct / 100);
    // While searching, there's no total yet: show a live count of files found instead of 0%.
    $("#scan-pct").textContent = finding ? String(p.done) : pct + "%";
    $("#scan-count").textContent = finding ? (p.done === 1 ? "file found" : "files found") : `${p.done} / ${p.total || "…"}`;
    $("#scan-step").textContent = p.steps ? `Step ${p.step} of ${p.steps}` : "";
    $("#scan-phase").textContent = (p.phase || "Working") + "…";
    $("#scan-eta").textContent = scanEtaText(p);
    $("#scan-elapsed").textContent = p.elapsed != null ? `${fmtDur(p.elapsed)} elapsed` : "";
    $("#scan-current").textContent = p.current || "";
    if (p.state === "scanning") return setTimeout(tick, 300);
    $("#import-scanning").classList.add("hidden");
    $("#import-idle").classList.remove("hidden");
    if (p.state === "done") {
      if (p.message) toast(p.message);
      await loadResults();
      if (S.clips.length) show("review");
    } else if (p.state === "error") toast(p.message || "Scan failed", true);
    else if (p.state === "cancelled") toast("Scan cancelled");
  };
  tick();
}

async function loadResults(data) {
  const r = data || (await api("results"));
  if (PV.id) closePreview();
  S.clips = r.clips; S.sessions = r.sessions;
  S.byId = new Map(S.clips.map((c) => [c.id, c]));
  S.sessById = new Map(S.sessions.map((s) => [s.id, s]));
  S.selected.clear(); S.filters = {};
  enableSteps(S.clips.length > 0);
  $("#step-review-sub").textContent = S.clips.length ? `${S.clips.length} files` : "Check categories";
  renderReview();
}

/* ------------------------------------------------------------------ review: facets */
const FACETS = [
  { key: "roll", label: "Roll", get: (c) => roll(c), dot: (v) => ({ "A-Roll": "var(--a-roll)", "B-Roll": "var(--b-roll)", Stills: "var(--still)", Audio: "var(--audio)" }[v]) },
  { key: "orientation", label: "Orientation", get: (c) => c.orientation },
  { key: "media_type", label: "Type", get: (c) => ({ video: "Video", photo: "Photo", audio: "Audio" }[c.media_type]) },
  { key: "camera", label: "Camera", get: (c) => c.camera },
  { key: "resolution", label: "Resolution", get: (c) => (c.media_type === "video" ? c.resolution : null) },
  { key: "fps", label: "Frame rate", get: (c) => (c.media_type === "video" ? c.fps_label : null) },
  { key: "profile", label: "Colour profile", get: (c) => (c.media_type === "video" ? profile(c) : null) },
  { key: "content", label: "Content", when: autotagOn, get: contentFacetValue,
    dot: (v) => (v === NO_TAG || v === NOT_ANALYSED ? "var(--muted)" : "var(--content)") },
  { key: "shoot", label: "Shoot", get: (c) => S.sessById.get(c.session_id)?.name },
  { key: "flags", label: "Flags", multi: (c) => [c.misfire && "Misfire", c.duplicate_of && "Duplicate", (c.fps || 0) >= 48 && "Slow-mo", c.excluded && "Excluded", (c.roll_override || c.profile_override || (autotagOn() && c.tag_override != null)) && "Edited",
    c.media_type === "video" && !c.profile_override && c.profile_source === "guess" && "Profile guessed",
    autotagOn() && tagIsSuggested(c) && "Tag suggested"].filter(Boolean) },
];
const facetOn = (f) => !f.when || f.when();
const facetVals = (f, c) => (f.multi ? f.multi(c) : [f.get(c)].filter((v) => v != null && v !== ""));

function passes(c, skipKey) {
  if (S.search && !c.name.toLowerCase().includes(S.search)) return false;
  for (const f of FACETS) {
    if (f.key === skipKey || !facetOn(f)) continue;
    const sel = S.filters[f.key];
    if (sel && sel.size && !facetVals(f, c).some((v) => sel.has(v))) return false;
  }
  return true;
}
const visibleClips = () => S.clips.filter((c) => passes(c));

function renderFacets() {
  const html = FACETS.filter(facetOn).map((f) => {
    const counts = new Map();
    S.clips.forEach((c) => { if (passes(c, f.key)) facetVals(f, c).forEach((v) => counts.set(v, (counts.get(v) || 0) + 1)); });
    const all = new Set(); S.clips.forEach((c) => facetVals(f, c).forEach((v) => all.add(v)));
    if (!all.size) return "";
    const sel = S.filters[f.key] || new Set();
    const vals = [...all].sort((a, b) => (counts.get(b) || 0) - (counts.get(a) || 0) || String(a).localeCompare(String(b)));
    return `<div class="facet"><div class="facet-h"><span>${f.label}</span>${sel.size ? `<button class="link" data-clear="${f.key}">Clear</button>` : ""}</div>
      ${vals.map((v) => `<button class="fopt ${sel.has(v) ? "on" : ""}" data-f="${f.key}" data-v="${esc(v)}"><span class="box"></span>
        ${f.dot ? `<span class="dot" style="background:${f.dot(v) || "var(--muted)"}"></span>` : ""}<span class="lbl">${esc(v)}</span><span class="cnt">${counts.get(v) || 0}</span></button>`).join("")}</div>`;
  }).join("");
  $("#facets").innerHTML = html;
}
$("#facets").addEventListener("click", (e) => {
  const clr = e.target.closest("[data-clear]");
  if (clr) { delete S.filters[clr.dataset.clear]; return renderReview(); }
  const b = e.target.closest(".fopt"); if (!b) return;
  const set = S.filters[b.dataset.f] || (S.filters[b.dataset.f] = new Set());
  set.has(b.dataset.v) ? set.delete(b.dataset.v) : set.add(b.dataset.v);
  renderReview();
});
$("#search").addEventListener("input", (e) => { S.search = e.target.value.trim().toLowerCase(); renderReview(); });
$("#zoom").addEventListener("input", (e) => document.documentElement.style.setProperty("--card-w", e.target.value + "px"));

/* ------------------------------------------------------------------ review: grid */
function renderSummary() {
  const n = (fn) => S.clips.filter(fn).length;
  const pills = [
    [S.clips.length, "files"], [S.sessions.length, S.sessions.length === 1 ? "shoot" : "shoots"],
    [n((c) => roll(c) === "A-Roll"), "A-Roll"], [n((c) => roll(c) === "B-Roll"), "B-Roll"],
    [n((c) => c.orientation === "Vertical" && c.media_type === "video"), "vertical"],
  ];
  $("#summary").innerHTML = pills.map(([v, l]) => `<span class="pill"><b>${v}</b> ${l}</span>`).join("");
}

function cardHtml(c) {
  const t = thumbUrl(c);
  const r = roll(c);
  const spec = c.media_type === "video" ? [c.resolution, c.fps_label, profile(c)].filter((x) => x && x !== "Unknown").join(" · ")
    : c.media_type === "photo" ? [c.resolution, c.profile].filter(Boolean).join(" · ") : `${c.ext.toUpperCase()} audio`;
  const badges = [];
  if (orientIcon(c.orientation)) badges.push(`<span class="badge">${icon(orientIcon(c.orientation))}${c.orientation === "Vertical" ? "9:16" : c.orientation === "Square" ? "1:1" : "16:9"}</span>`);
  badges.push(`<span class="sp"></span>`);
  if ((c.fps || 0) >= 48) badges.push(`<span class="badge slow" title="High frame rate">${icon("slow")}Slow-mo</span>`);
  if (c.misfire) badges.push(`<span class="badge warn" title="Shorter than 2 seconds">${icon("warn")}Misfire</span>`);
  if (c.duplicate_of) badges.push(`<span class="badge dup" title="Identical file found elsewhere">${icon("copy")}Dup</span>`);
  const manual = c.roll_override ? '<span class="edited" title="Changed by you"></span>' : "";
  const rollCtl = c.media_type === "video"
    ? `<div class="ab" title="${c.roll_override ? "Set by you" : `Auto: ${Math.round((c.speech_ratio || 0) * 100)}% speech`}">${manual ? "" : ""}
        <button data-roll="A-Roll" class="${r === "A-Roll" ? "on" : ""}">A</button><button data-roll="B-Roll" class="${r === "B-Roll" ? "on" : ""}">B</button></div>`
    : `<span class="tag ${r}">${r}</span>`;
  return `<div class="card ${S.selected.has(c.id) ? "sel" : ""} ${c.excluded ? "excluded" : ""}" data-id="${c.id}">
    <div class="thumb">${t ? `<img loading="lazy" src="${t}" alt="">` : `<span class="ph">${icon(typeIcon(c))}</span>`}
      ${c.strip ? `<div class="skim"></div><div class="skim-line"></div>` : ""}
      <div class="badges">${badges.join("")}</div>${c.duration ? `<span class="dur">${fmtDur(c.duration)}</span>` : ""}
      ${autotagOn() && contentTag(c) ? `<span class="ctag ${tagIsSuggested(c) ? "" : "set"}" title="${esc(tagTitle(c))}">${esc(contentTag(c))}</span>` : ""}</div>
    <div class="card-b"><div class="card-name" title="${esc(c.name)}">${manual}${esc(c.name)}</div>
      <div class="card-sub">${esc(spec)}</div>
      <div class="card-row"><span class="cam">${esc(c.camera || "")} · ${fmtTime(c.created)}</span>${rollCtl}</div></div></div>`;
}

function renderGrid() {
  const vis = visibleClips();
  if (!vis.length) { $("#grid").innerHTML = `<div class="empty">No clips match these filters.</div>`; return; }
  const groups = new Map();
  vis.forEach((c) => { if (!groups.has(c.session_id)) groups.set(c.session_id, []); groups.get(c.session_id).push(c); });
  $("#grid").innerHTML = S.sessions.filter((s) => groups.has(s.id)).map((s) => {
    const items = groups.get(s.id);
    return `<section class="shoot" data-sid="${s.id}">
      <div class="shoot-h">
        <input class="shoot-name" value="${esc(s.name)}" size="${Math.max(10, s.name.length + 1)}" data-sid="${s.id}" title="Rename this shoot" spellcheck="false">
        <span class="shoot-loc">${icon("pin", "sm")}<input value="${esc(s.location || "")}" placeholder="Add location" data-loc="${s.id}" spellcheck="false"></span>
        <span class="shoot-meta">${fmtTime(s.start)}–${fmtTime(s.end)} · ${items.length}${items.length !== s.count ? ` of ${s.count}` : ""} files</span>
        <button class="link" data-selshoot="${s.id}">Select all</button>
      </div>
      <div class="cards">${items.map(cardHtml).join("")}</div></section>`;
  }).join("");
}

function renderReview() {
  renderSummary(); renderFacets(); renderGrid(); renderSelection();
}

function refreshCards(ids) {
  ids.forEach((id) => { const el = $(`.card[data-id="${id}"]`); if (el) el.outerHTML = cardHtml(S.byId.get(id)); });
  renderSummary(); renderFacets(); renderSelection();
}

/* selection */
function renderSelection() {
  const n = S.selected.size;
  $("#selbar").classList.toggle("hidden", n < 2);
  $("#bulk-content-wrap").classList.toggle("hidden", !autotagOn());
  $("#sel-count").textContent = `${n} selected`;
  $$(".card").forEach((el) => el.classList.toggle("sel", S.selected.has(el.dataset.id)));
  renderInspector();
}

$("#grid").addEventListener("click", async (e) => {
  const sel = e.target.closest("[data-selshoot]");
  if (sel) { visibleClips().filter((c) => c.session_id === sel.dataset.selshoot).forEach((c) => S.selected.add(c.id)); return renderSelection(); }
  const card = e.target.closest(".card"); if (!card) return;
  const id = card.dataset.id;
  const rb = e.target.closest(".ab button");
  if (rb) {
    const ids = S.selected.has(id) && S.selected.size > 1 ? [...S.selected] : [id];
    return setRoll(ids, rb.dataset.roll);
  }
  const order = visibleClips().map((c) => c.id);
  if (e.shiftKey && S.anchor) {
    const [a, b] = [order.indexOf(S.anchor), order.indexOf(id)].sort((x, y) => x - y);
    if (!(e.metaKey || e.ctrlKey)) S.selected.clear();
    order.slice(a, b + 1).forEach((x) => S.selected.add(x));
  } else if (e.metaKey || e.ctrlKey) {
    S.selected.has(id) ? S.selected.delete(id) : S.selected.add(id); S.anchor = id;
  } else { S.selected = new Set([id]); S.anchor = id; }
  renderSelection();
});
$("#grid").addEventListener("dblclick", (e) => {
  const card = e.target.closest(".card");
  if (card && !e.target.closest(".ab, input")) openPreview(card.dataset.id);
});

$("#grid").addEventListener("change", async (e) => {
  const n = e.target.closest(".shoot-name"), l = e.target.closest("[data-loc]");
  if (n) { const s = await api("update_session", { id: n.dataset.sid, name: n.value }); Object.assign(S.sessById.get(s.id), s); renderFacets(); toast("Shoot renamed"); }
  if (l) { const s = await api("update_session", { id: l.dataset.loc, location: l.value }); Object.assign(S.sessById.get(s.id), s); }
});
$("#grid").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("input")) e.target.blur(); });

async function updateClips(ids, changes) {
  ids = ids.filter((id) => S.byId.has(id));
  if (!ids.length) return;
  await api("update_clips", { ids, changes });
  ids.forEach((id) => Object.assign(S.byId.get(id), changes));
  refreshCards(ids);
}
// tag: a tag name, "" for "no tag", or null to go back to the suggestion
function setContent(ids, tag) {
  ids = ids.filter((id) => S.byId.get(id).media_type === "video");
  if (!ids.length) return;
  // Choosing exactly what was suggested clears your override, like the A/B buttons do
  const per = ids.map((id) => { const c = S.byId.get(id); return [id, tag === null || (analysed(c) && tag === (c.autotag.tag || "")) ? null : tag]; });
  const toAuto = per.filter(([, v]) => v === null).map(([id]) => id);
  const groups = new Map();
  per.filter(([, v]) => v !== null).forEach(([id, v]) => groups.set(v, [...(groups.get(v) || []), id]));
  return Promise.all([toAuto.length && updateClips(toAuto, { tag_override: null }),
    ...[...groups].map(([v, list]) => updateClips(list, { tag_override: v }))]);
}
function renderContentMenu() {
  // Keys 1-9 cover the first nine tags; any after that are in the menu only.
  const key = (i) => (i < 9 ? `<span class="muted"> · ${i + 1}</span>` : "");
  const item = (t, i) => `<button data-t="${esc(t)}">${esc(t)}${key(i)}</button>`;
  $("#menu-content").innerHTML = `<div class="menu-h">People</div>` + CONTENT_TAGS.slice(0, PEOPLE_TAGS.length).map(item).join("")
    + `<div class="menu-h">Scene</div>` + CONTENT_TAGS.slice(PEOPLE_TAGS.length).map((t, i) => item(t, i + PEOPLE_TAGS.length)).join("")
    + `<div class="menu-sep"></div><button data-t="">${NO_TAG}<span class="muted"> · 0</span></button><button data-t="auto">Back to suggestion</button>`;
  $("#content-keys").innerHTML = CONTENT_TAGS.slice(0, 9).map((t, i) => `<span><kbd>${i + 1}</kbd></span><span>Content: ${esc(t)}</span>`).join("")
    + `<span><kbd>0</kbd></span><span>Content: no tag</span>`;
}
$("#btn-bulk-content").addEventListener("click", (e) => { e.stopPropagation(); $("#menu-content").classList.toggle("hidden"); });
$("#menu-content").addEventListener("click", (e) => {
  const b = e.target.closest("[data-t]"); if (!b) return;
  setContent([...S.selected], b.dataset.t === "auto" ? null : b.dataset.t);
  $("#menu-content").classList.add("hidden");
});
document.addEventListener("click", () => $("#menu-content").classList.add("hidden"));

function setRoll(ids, r) {
  ids = ids.filter((id) => S.byId.get(id).media_type === "video");
  if (!ids.length) return;
  // Setting it back to what the detector said clears the manual override
  const per = ids.map((id) => [id, S.byId.get(id).roll_auto === r ? null : r]);
  const toAuto = per.filter(([, v]) => v === null).map(([id]) => id);
  const toManual = per.filter(([, v]) => v !== null).map(([id]) => id);
  return Promise.all([
    toAuto.length && updateClips(toAuto, { roll_override: null }),
    toManual.length && updateClips(toManual, { roll_override: r }),
  ]);
}

/* selection bar */
$("#selbar").addEventListener("click", (e) => {
  const b = e.target.closest("[data-bulk]"); if (!b) return;
  const ids = [...S.selected], a = b.dataset.bulk;
  if (a === "A-Roll" || a === "B-Roll") setRoll(ids, a);
  else if (a === "exclude") updateClips(ids, { excluded: true });
  else if (a === "include") updateClips(ids, { excluded: false });
  else if (a === "clear") { S.selected.clear(); renderSelection(); }
});
function renderProfileMenu() {
  $("#menu-profile").innerHTML = Object.entries(PROFILE_GROUPS).map(([g, list]) =>
    `<div class="menu-h">${esc(g)}</div>` + list.map((p) => `<button data-p="${esc(p)}">${esc(p)}</button>`).join("")).join("")
    + `<div class="menu-sep"></div><button data-p="">Reset to auto-detected</button>`;
}
$("#btn-bulk-profile").addEventListener("click", (e) => { e.stopPropagation(); $("#menu-profile").classList.toggle("hidden"); });
$("#menu-profile").addEventListener("click", (e) => {
  const b = e.target.closest("[data-p]"); if (!b) return;
  updateClips([...S.selected].filter((id) => S.byId.get(id).media_type === "video"), { profile_override: b.dataset.p || null });
  $("#menu-profile").classList.add("hidden");
});
document.addEventListener("click", () => $("#menu-profile").classList.add("hidden"));

/* inspector */
function inspectorContent(c) {
  const auto = c.autotag?.tag;
  const first = analysed(c) ? `Suggested: ${auto || "no tag"}${auto ? ` (${Math.round((c.autotag.confidence || 0) * 100)}%)` : ""}`
    : "Not analysed yet (scan again)";
  const option = (t) => `<option value="${esc(t)}" ${c.tag_override === t ? "selected" : ""}>${esc(t)}</option>`;
  const why = c.autotag?.kind === "scene"
    ? "A suggestion from what the shot looks like, using the scene model on this Mac."
    : "A suggestion from faces, camera steadiness and speech. Faces are only detected, never recognised.";
  return `<div class="ins-sec"><h4>Content</h4>
    <select class="select" id="ins-content"><option value="auto">${esc(first)}</option>
      <optgroup label="People">${CONTENT_TAGS.slice(0, PEOPLE_TAGS.length).map(option).join("")}</optgroup>
      <optgroup label="Scene">${CONTENT_TAGS.slice(PEOPLE_TAGS.length).map(option).join("")}</optgroup>
      <option value="" ${c.tag_override === "" ? "selected" : ""}>${NO_TAG}</option></select>
    ${analysed(c) ? `<div class="signals">${signalsText(c).split(", ").map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
    ${scenesText(c) ? `<div class="signals"><span>Looks like</span>${scenesText(c).split(" · ").map((x) => `<span>${esc(x)}</span>`).join("")}</div>` : ""}
    <div class="muted small" style="margin-top:6px">${c.tag_override != null ? "Set by you" : why}</div></div>`;
}

function renderInspector() {
  const ins = $("#inspector");
  if (S.selected.size !== 1) { ins.classList.add("hidden"); return; }
  const c = S.byId.get([...S.selected][0]); if (!c) return;
  const s = S.sessById.get(c.session_id) || {};
  const t = thumbUrl(c), r = roll(c), sp = Math.round((c.speech_ratio || 0) * 100);
  const kv = [
    ["Captured", c.created?.replace("T", " ")], ["Shoot", s.name], ["Location", s.location ? s.location + (c.gps ? "" : s.gps ? " (from shoot)" : "") : "—"],
    ["Camera", c.camera], ["Resolution", c.width ? `${c.resolution} · ${c.width}×${c.height}` : c.resolution],
    ["Frame rate", c.fps ? `${c.fps_label} (${(+c.fps).toFixed(3).replace(/\.?0+$/, "")})` : null], ["Codec", [c.codec, c.bit_depth && c.bit_depth + "-bit", c.chroma].filter(Boolean).join(" · ")],
    ["Duration", c.duration ? fmtDur(c.duration) : null], ["Size", fmtBytes(c.size)],
  ].filter(([, v]) => v);
  ins.innerHTML = `
    <div class="ins-thumb">${t ? `<img src="${t}" alt="">` : `<span class="ph">${icon(typeIcon(c), "xl")}</span>`}</div>
    <div class="ins-name">${esc(c.name)}</div><div class="ins-path">${esc(c.folder)}</div>
    ${c.error ? `<p class="hint" style="color:var(--danger)">Couldn't fully read this file: ${esc(c.error)}</p>` : ""}
    ${c.media_type === "video" ? `
    <div class="ins-sec"><h4>Roll</h4>
      <div class="seg-sm" id="ins-roll"><button data-roll="A-Roll" class="${r === "A-Roll" ? "on" : ""}">A-Roll</button><button data-roll="B-Roll" class="${r === "B-Roll" ? "on" : ""}">B-Roll</button></div>
      <div class="meter"><div class="meter-fg" style="width:${sp}%"></div><div class="meter-th" style="left:30%" title="A-Roll threshold"></div></div>
      <div class="muted small">${sp}% sustained speech · ${c.roll_override ? "set by you" : "auto-detected"}</div></div>
    <div class="ins-sec"><h4>Colour profile</h4>
      <select class="select" id="ins-profile"><option value="">Auto (${esc(c.profile)})</option>
        ${Object.entries(PROFILE_GROUPS).map(([g, list]) => `<optgroup label="${esc(g)}">${list.map((p) =>
          `<option value="${esc(p)}" ${c.profile_override === p ? "selected" : ""}>${esc(p)}</option>`).join("")}</optgroup>`).join("")}</select>
      <div class="muted small" style="margin-top:6px">${c.profile_override ? "Set by you" : esc(PROFILE_SOURCE[c.profile_source] || "")}</div></div>` : ""}
    ${c.media_type === "video" && autotagOn() ? inspectorContent(c) : ""}
    <div class="ins-sec"><h4>Details</h4><dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>
    <div class="ins-actions">
      <button class="btn sm" id="ins-reveal">${icon("folder", "sm")}Show in Finder</button>
      <button class="btn sm" id="ins-exclude">${icon("eye-off", "sm")}${c.excluded ? "Include" : "Exclude"}</button>
    </div>`;
  ins.classList.remove("hidden");
  $("#ins-roll")?.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setRoll([c.id], b.dataset.roll); });
  $("#ins-profile")?.addEventListener("change", (e) => updateClips([c.id], { profile_override: e.target.value || null }));
  $("#ins-content")?.addEventListener("change", (e) => setContent([c.id], e.target.value === "auto" ? null : e.target.value));
  $("#ins-reveal").addEventListener("click", () => api("reveal", { path: c.path }));
  $("#ins-exclude").addEventListener("click", () => updateClips([c.id], { excluded: !c.excluded }));
}

/* keyboard */
document.addEventListener("keydown", (e) => {
  if (S.view !== "review") return;
  if (PV.id) return viewerKeyDown(e);  // the preview panel gets every key while it's open
  if (e.target.matches("input, select, textarea")) return;
  const ids = [...S.selected];
  const k = e.key.toLowerCase();
  if ((e.metaKey || e.ctrlKey) && k === "a") { e.preventDefault(); visibleClips().forEach((c) => S.selected.add(c.id)); return renderSelection(); }
  if (e.metaKey || e.ctrlKey) return;
  if (k === " " && ids.length) { e.preventDefault(); return openPreview(S.anchor && S.selected.has(S.anchor) ? S.anchor : ids[0]); }
  if (k === "escape") { S.selected.clear(); return renderSelection(); }
  if (k === "a" && ids.length) return setRoll(ids, "A-Roll");
  if (k === "b" && ids.length) return setRoll(ids, "B-Roll");
  if (k === "x" && ids.length) return updateClips(ids, { excluded: !S.byId.get(ids[0]).excluded });
  // 1-9 pick a content tag (in CONTENT_TAGS order), 0 = no tag. Only while auto-tagging is on.
  if (autotagOn() && ids.length && /^[0-9]$/.test(k)) {
    const n = +k;
    if (n === 0) return setContent(ids, "");
    if (n <= CONTENT_TAGS.length) return setContent(ids, CONTENT_TAGS[n - 1]);
  }
  if (k === "arrowright" || k === "arrowleft") {
    e.preventDefault();
    const order = visibleClips().map((c) => c.id);
    const cur = S.anchor ? order.indexOf(S.anchor) : -1;
    const next = order[Math.max(0, Math.min(order.length - 1, cur + (k === "arrowright" ? 1 : -1)))];
    if (next) { S.selected = new Set([next]); S.anchor = next; renderSelection(); $(`.card[data-id="${next}"]`)?.scrollIntoView({ block: "nearest" }); }
  }
});

/* ------------------------------------------------------------------ preview panel */
// Plays the original file when this Mac can decode it. Otherwise it plays a 720p proxy that the
// engine makes with ffmpeg (cached in Application Support, so each clip is only converted once).
const PV = {
  id: null,           // clip being previewed (null means the panel is closed)
  fps: 25,
  source: null,       // "original" or "proxy"
  needsProxy: false,  // the engine says this format can't play directly
  rate: 0,            // shuttle speed: 0 off, 1/2/4/8 forwards, -1/-2/-4/-8 backwards
  kHeld: false,       // K held down: J / L step a single frame
  ticket: 0,          // bumped whenever playback restarts, so stale async work can tell it's stale
  reverseTimer: null,
  watchdog: null,
  scrubbing: false,
  looping: false,
};
const video = $("#vw-video");
const STRIP_FRAMES = 20;           // must match STRIP_FRAMES in clipsort/preview.py
const NO_FRAME_TIMEOUT_MS = 6000;  // no picture after this long = this Mac can't decode it
const SHUTTLE_SPEEDS = [1, 2, 4, 8];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const mediaUrl = (id, proxy) => `/media/${id}?t=${encodeURIComponent(TOKEN)}${proxy ? "&proxy=1" : ""}`;

function timecode(seconds, fps) {
  const perSec = Math.round(fps);
  const frame = Math.max(0, Math.floor(seconds * fps + 1e-3));
  const s = Math.floor(frame / perSec);
  const two = (n) => String(n).padStart(2, "0");
  return `${two(Math.floor(s / 3600))}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}:${two(frame % perSec)}`;
}

async function openPreview(id) {
  const c = S.byId.get(id);
  if (!c) return;
  if (c.media_type === "photo") return api("open_file", { path: c.path });  // photos open in Preview
  stopPlayback();
  const ticket = PV.ticket;
  PV.id = id; PV.fps = c.fps || 25; PV.needsProxy = false;
  S.selected = new Set([id]); S.anchor = id; renderSelection();
  $(`.card[data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });

  $("#vw-name").textContent = c.name;
  $("#vw-spec").textContent = [c.resolution, c.fps_label, profile(c), [c.codec, c.bit_depth && c.bit_depth + "-bit", c.chroma].filter(Boolean).join(" "), c.camera]
    .filter((x) => x && x !== "Unknown").join(" · ");
  $("#vw-dur").textContent = c.duration ? timecode(c.duration, PV.fps) : "";
  renderMarks();
  $("#viewer").classList.remove("hidden");
  if (!PV.looping) { PV.looping = true; requestAnimationFrame(tickViewer); }

  let info;
  try { info = await api("preview_info", { id }); } catch (e) { return showWait("error", e.message); }
  if (ticket !== PV.ticket) return;  // the user moved on while we were asking
  if (!info.ok) return showWait("error", info.message);
  PV.needsProxy = info.needs_proxy;
  if (info.proxy.state === "ready") return playSource("proxy");  // made earlier because the original struggled
  if (info.needs_proxy) return useProxy("This format can't be played directly, so ClipSort is making a small preview copy. It's kept for next time.");
  playSource("original");
}

function closePreview() {
  stopPlayback();
  PV.id = null;
  $("#viewer").classList.add("hidden");
}

function stopPlayback() {
  PV.ticket++;
  clearTimeout(PV.watchdog);
  stopShuttle();
  video.pause();
  video.removeAttribute("src");
  video.load();  // lets go of the file and the open HTTP request
  hideWait();
}

function playSource(source, startAt = 0) {
  const ticket = PV.ticket, id = PV.id;
  PV.source = source;
  renderSourceToggle();
  hideWait();
  video.src = mediaUrl(id, source === "proxy");
  if (startAt) video.addEventListener("loadedmetadata", () => { video.currentTime = startAt; }, { once: true });
  video.play().catch(() => {});

  // Watchdog: if the original never shows a single frame, this Mac can't decode it -> use a proxy.
  if (source !== "original" || S.byId.get(id).media_type !== "video") return;
  let frames = 0;
  if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(() => frames++);
  else video.addEventListener("loadeddata", () => frames++, { once: true });
  clearTimeout(PV.watchdog);
  PV.watchdog = setTimeout(() => {
    if (ticket === PV.ticket && frames === 0 && !video.paused) {
      useProxy("This clip didn't play directly on this Mac, so ClipSort is making a small preview copy. It's kept for next time.");
    }
  }, NO_FRAME_TIMEOUT_MS);
  watchSmoothness(ticket);
}

// Some clips decode, but too slowly to watch. On an M4, LUMIX 4K H.264 4:2:2 10-bit plays at about
// a third of real time. After a few seconds of untouched playback we compare how far the video got
// with how much time really passed, and switch to a proxy if it's falling behind.
const SMOOTH_CHECK_MS = 3500;
const MIN_REALTIME = 0.75;
function watchSmoothness(ticket) {
  let start = null, touched = false;
  video.addEventListener("playing", () => { if (start === null) start = { t: video.currentTime, wall: performance.now() }; }, { once: true });
  for (const ev of ["seeking", "pause", "ratechange"]) video.addEventListener(ev, () => { touched = true; }, { once: true });
  setTimeout(() => {
    if (ticket !== PV.ticket || touched || start === null) return;  // user seeked/paused/shuttled: no fair test
    const ratio = (video.currentTime - start.t) / ((performance.now() - start.wall) / 1000);
    if (ratio < MIN_REALTIME) {
      useProxy("This clip is too heavy to play smoothly on this Mac, so ClipSort is making a 720p preview copy. It's kept for next time.");
    }
  }, SMOOTH_CHECK_MS);
}

video.addEventListener("error", () => {
  if (!PV.id || !video.getAttribute("src")) return;
  if (PV.source === "original") useProxy("This clip can't be played directly on this Mac, so ClipSort is making a small preview copy. It's kept for next time.");
  else showWait("error", "The preview copy wouldn't play either.");
});

async function useProxy(why) {
  const at = video.currentTime || 0;
  stopPlayback();
  const ticket = PV.ticket, id = PV.id;
  PV.source = "proxy";
  renderSourceToggle();
  showWait("making", why);
  let st;
  try {
    st = await api("make_proxy", { id });
    while (st.state === "making" && ticket === PV.ticket) {
      $("#vw-wait-pct").textContent = Math.round(st.progress * 100) + "%";
      await sleep(400);
      st = await api("proxy_status", { id });
    }
  } catch (e) { st = { state: "error", message: e.message }; }
  if (ticket !== PV.ticket) return;  // closed, or switched clip / source; the proxy keeps cooking for later
  if (st.state === "ready") playSource("proxy", at);
  else showWait("error", st.message || "ClipSort couldn't make a preview copy of this clip.", st.detail);
}

function showWait(kind, text, detail = "") {
  const making = kind === "making";
  $("#vw-wait").classList.remove("hidden");
  $("#vw-spinner").classList.toggle("hidden", !making);
  $("#vw-warn").classList.toggle("hidden", making);
  $("#vw-wait-title").textContent = making ? "Making a 720p preview…" : "Can't preview this clip";
  $("#vw-wait-pct").textContent = making ? "0%" : "";
  $("#vw-wait-why").textContent = text || "";
  $("#vw-wait-why").title = detail || "";  // the technical reason, on hover
  $("#vw-open-ext").classList.toggle("hidden", making);
}
function hideWait() { $("#vw-wait").classList.add("hidden"); }

function renderMarks() {
  const c = S.byId.get(PV.id);
  if (!c) return;
  $$("#vw-marks button").forEach((b) => {
    const m = b.dataset.mark;
    b.classList.toggle("on", m === "exclude" ? !!c.excluded : roll(c) === m);
    b.disabled = m !== "exclude" && c.media_type !== "video";
  });
}

function renderSourceToggle() {
  $$("#vw-src button").forEach((b) => {
    b.classList.toggle("on", b.dataset.src === PV.source);
    if (b.dataset.src === "original") b.disabled = PV.needsProxy;
  });
  $("#vw-src").classList.toggle("hidden", S.byId.get(PV.id)?.media_type !== "video");
}

/* playback controls */
function togglePlay() {
  stopShuttle();
  if (video.paused) video.play().catch(() => {}); else video.pause();
}

function stopShuttle() {
  PV.rate = 0;
  clearInterval(PV.reverseTimer);
  video.playbackRate = 1;
}

// J / L: each press in the same direction doubles the speed (1x, 2x, 4x, 8x).
function shuttle(dir) {
  const sameWay = Math.sign(PV.rate) === dir;
  const speed = sameWay ? SHUTTLE_SPEEDS[Math.min(SHUTTLE_SPEEDS.indexOf(Math.abs(PV.rate)) + 1, SHUTTLE_SPEEDS.length - 1)] : 1;
  clearInterval(PV.reverseTimer);
  PV.rate = speed * dir;
  if (dir > 0) {
    video.playbackRate = speed;
    video.play().catch(() => {});
  } else {
    // Browsers can't play backwards, so keep jumping back instead. Each jump covers the time
    // that has really passed, so the speed holds even when 4K seeks are slow.
    video.pause();
    let last = performance.now();
    PV.reverseTimer = setInterval(() => {
      if (video.seeking) return;  // wait for the last jump to land
      const now = performance.now();
      const t = video.currentTime - ((now - last) / 1000) * speed;
      last = now;
      video.currentTime = Math.max(0, t);
      if (t <= 0) stopShuttle();
    }, 100);
  }
}

function stepFrame(dir) {
  stopShuttle();
  video.pause();
  const frame = Math.floor(video.currentTime * PV.fps + 1e-3) + dir;
  const last = Math.floor((video.duration || 0) * PV.fps) - 1;
  // Aim for the middle of the frame so rounding can't land on its neighbour
  video.currentTime = (Math.max(0, Math.min(frame, last)) + 0.5) / PV.fps;
}

function nextClip(dir) {
  const order = visibleClips().filter((c) => c.media_type !== "photo").map((c) => c.id);
  const next = order[order.indexOf(PV.id) + dir];
  if (next) openPreview(next);
}

async function markClip(key) {
  const c = S.byId.get(PV.id);
  if (key === "x") await updateClips([c.id], { excluded: !c.excluded });
  else if (c.media_type === "video") await setRoll([c.id], key === "a" ? "A-Roll" : "B-Roll");
  renderMarks();
}

function viewerKeyDown(e) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  const take = () => e.preventDefault();
  if (k === "escape") { take(); return closePreview(); }
  if (k === " ") { take(); return togglePlay(); }
  if (k === "k") { take(); PV.kHeld = true; stopShuttle(); return video.pause(); }
  if (k === "j" || k === "l") { take(); const dir = k === "l" ? 1 : -1; return PV.kHeld ? stepFrame(dir) : shuttle(dir); }
  if (k === "arrowleft" || k === "arrowright") { take(); return stepFrame(k === "arrowright" ? 1 : -1); }
  if (k === "arrowup" || k === "arrowdown") { take(); return nextClip(k === "arrowdown" ? 1 : -1); }
  if (k === "a" || k === "b" || k === "x") { take(); if (!e.repeat) markClip(k); }
}
document.addEventListener("keyup", (e) => { if (e.key.toLowerCase() === "k") PV.kHeld = false; });

// Keeps the timecode, playhead and play button in step with the video while the panel is open.
function tickViewer() {
  if (!PV.id) { PV.looping = false; return; }
  const dur = video.duration || S.byId.get(PV.id)?.duration || 0;
  $("#vw-tc").textContent = timecode(video.currentTime, PV.fps);
  if (!PV.scrubbing && dur) $("#vw-scrub").value = Math.round((video.currentTime / dur) * 1000);
  const playing = !video.paused || PV.rate < 0;
  const use = $("#vw-play use");
  if (use.getAttribute("href") !== (playing ? "#i-pause" : "#i-play")) use.setAttribute("href", playing ? "#i-pause" : "#i-play");
  $("#vw-rate").textContent = PV.rate && PV.rate !== 1 ? `${PV.rate < 0 ? "−" : ""}${Math.abs(PV.rate)}×` : "";
  requestAnimationFrame(tickViewer);
}

$("#vw-play").addEventListener("click", togglePlay);
$("#vw-close").addEventListener("click", closePreview);
$("#vw-open-ext").addEventListener("click", () => api("open_file", { path: S.byId.get(PV.id).path }));
$("#vw-marks").addEventListener("click", (e) => { const b = e.target.closest("[data-mark]"); if (b) markClip({ "A-Roll": "a", "B-Roll": "b", exclude: "x" }[b.dataset.mark]); });
$("#vw-src").addEventListener("click", (e) => {
  const b = e.target.closest("[data-src]");
  if (!b || b.disabled || b.dataset.src === PV.source) return;
  if (b.dataset.src === "proxy") useProxy("Making a smaller copy that's quicker to scrub. It's kept for next time.");
  else playSource("original", video.currentTime);
});
$("#vw-scrub").addEventListener("input", (e) => {
  PV.scrubbing = true;
  stopShuttle();
  const dur = video.duration || S.byId.get(PV.id)?.duration || 0;
  video.currentTime = (e.target.value / 1000) * dur;
});
$("#vw-scrub").addEventListener("change", () => { PV.scrubbing = false; });

/* ------------------------------------------------------------------ hover-skimming */
// Each video card has a filmstrip of 20 frames. Moving the mouse across the thumbnail shows the
// frame under the pointer, like scrubbing through the clip.
function frameAspect(c) {
  let w = c.width || 16, h = c.height || 9;
  if (c.orientation === "Vertical" && w > h) [w, h] = [h, w];  // phone clips stored sideways
  return w / h;
}

$("#grid").addEventListener("mousemove", (e) => {
  const th = e.target.closest(".thumb");
  const skim = th && th.querySelector(".skim");
  if (!skim) return;
  const c = S.byId.get(th.closest(".card").dataset.id);
  const box = th.getBoundingClientRect();
  const frac = Math.min(Math.max((e.clientX - box.left) / box.width, 0), 0.9999);
  const frame = Math.floor(frac * STRIP_FRAMES);
  // Fit one frame inside the thumbnail the same way the poster image is fitted
  const ar = frameAspect(c);
  const fw = Math.min(box.width, box.height * ar), fh = fw / ar;
  Object.assign(skim.style, {
    width: `${fw}px`, height: `${fh}px`, left: `${(box.width - fw) / 2}px`, top: `${(box.height - fh) / 2}px`,
    backgroundImage: `url("${fileUrl(c.strip)}")`,
    backgroundSize: `${fw * STRIP_FRAMES}px ${fh}px`,
    backgroundPosition: `${-frame * fw}px 0`,
  });
  th.querySelector(".skim-line").style.width = `${frac * 100}%`;
  th.classList.add("skimming");
});
$("#grid").addEventListener("mouseout", (e) => {
  const th = e.target.closest(".thumb");
  if (th && !th.contains(e.relatedTarget)) th.classList.remove("skimming");
});

$("#btn-to-organise").addEventListener("click", () => show("organise"));

/* ------------------------------------------------------------------ organise */
const DEFAULT_LEVELS = ["shoot", "roll", "orientation"];
let previewTimer;

function exampleFor(level) {
  const c = S.clips.find((x) => x.media_type === "video") || S.clips[0];
  if (!c) return "";
  const s = S.sessById.get(c.session_id) || {};
  return { shoot: s.name, date: c.created?.slice(0, 10), month: c.created?.slice(0, 7), roll: roll(c), orientation: c.orientation, camera: c.camera,
    resolution: c.resolution, fps: c.fps_label, profile: profile(c), location: s.location || "Unknown location",
    type: { video: "Video", photo: "Photos", audio: "Audio" }[c.media_type], content: contentTag(c) || "Untagged" }[level] || "";
}

function renderOrganise() {
  const st = S.settings;
  $("#dest-path").value = st.destination || "";
  // The "Content" level only exists while auto-tagging is on
  const lv = (st.levels && st.levels.length ? st.levels : DEFAULT_LEVELS).filter((k) => k !== "content" || autotagOn());
  $("#levels").innerHTML = lv.map((k, i) => `<div class="level" draggable="true" data-i="${i}" data-k="${k}">
      <span class="grip">${icon("grip", "sm")}</span><span class="depth">${i + 1}</span><span class="name">${esc(S.levelsMeta[k] || k)}</span>
      <span class="ex">${esc(exampleFor(k))}</span><button class="rm" data-rm="${i}" title="Remove">${icon("x", "sm")}</button></div>`).join("")
    || `<div class="hint">No levels — every file would land in one folder. Add one below.</div>`;
  $("#add-levels").innerHTML = Object.entries(S.levelsMeta).filter(([k]) => !lv.includes(k) && (k !== "content" || autotagOn()))
    .map(([k, l]) => `<button class="chip" data-add="${k}">+ ${esc(l)}</button>`).join("");
  $$("#seg-action button").forEach((b) => b.classList.toggle("on", b.dataset.action === (st.action || "copy")));
  ["skip_duplicates", "separate_misfires", "tag_filenames", "verify", "export_csv"].forEach((k) => ($("#opt-" + k).checked = !!st[k]));
  const n = S.clips.filter((c) => !c.excluded).length;
  $("#org-summary").innerHTML = `<span class="pill"><b>${n}</b> files ready</span>`;
  schedulePreview(0);
}

async function saveSettings(patch) {
  Object.assign(S.settings, patch);
  try { S.settings = await api("save_settings", { settings: patch }); } catch (e) { toast(e.message, true); }
  renderOrganise();
}
function setLevels(lv) { saveSettings({ levels: lv }); }

$("#levels").addEventListener("click", (e) => {
  const rm = e.target.closest("[data-rm]"); if (!rm) return;
  const lv = [...S.settings.levels]; lv.splice(+rm.dataset.rm, 1); setLevels(lv);
});
$("#add-levels").addEventListener("click", (e) => { const b = e.target.closest("[data-add]"); if (b) setLevels([...(S.settings.levels || []), b.dataset.add]); });
$("#btn-reset-levels").addEventListener("click", () => setLevels([...DEFAULT_LEVELS]));
let dragIdx = null;
$("#levels").addEventListener("dragstart", (e) => { const l = e.target.closest(".level"); if (!l) return; dragIdx = +l.dataset.i; l.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
$("#levels").addEventListener("dragend", () => $$(".level").forEach((l) => l.classList.remove("dragging", "over")));
$("#levels").addEventListener("dragover", (e) => { e.preventDefault(); const l = e.target.closest(".level"); $$(".level").forEach((x) => x.classList.toggle("over", x === l)); });
$("#levels").addEventListener("drop", (e) => {
  e.preventDefault(); const l = e.target.closest(".level"); if (!l || dragIdx === null) return;
  const lv = [...S.settings.levels]; const [m] = lv.splice(dragIdx, 1); lv.splice(+l.dataset.i, 0, m); dragIdx = null; setLevels(lv);
});
$("#seg-action").addEventListener("click", (e) => { const b = e.target.closest("[data-action]"); if (b) saveSettings({ action: b.dataset.action }); });
["skip_duplicates", "separate_misfires", "tag_filenames", "verify", "export_csv"].forEach((k) =>
  $("#opt-" + k).addEventListener("change", (e) => saveSettings({ [k]: e.target.checked })));
$("#btn-choose-dest").addEventListener("click", async () => { const p = await chooseFolder(); if (p) saveSettings({ destination: p }); });
$("#dest-path").addEventListener("change", (e) => saveSettings({ destination: e.target.value.trim() }));

function schedulePreview(ms = 200) { clearTimeout(previewTimer); previewTimer = setTimeout(renderPreview, ms); }

function treeRows(node, depth, rows) {
  const total = (n) => (n.__files__ || 0) + Object.entries(n).filter(([k]) => k !== "__files__").reduce((a, [, v]) => a + total(v), 0);
  const keys = Object.keys(node).filter((k) => k !== "__files__").sort((a, b) => (a.startsWith("_") - b.startsWith("_")) || a.localeCompare(b));
  for (const k of keys) {
    if (rows.length > 400) return;
    rows.push(`<div class="trow" style="padding-left:${10 + depth * 18}px">${icon("folder")}<span class="tn">${esc(k)}</span><span class="tc">${total(node[k])}</span></div>`);
    treeRows(node[k], depth + 1, rows);
  }
}

async function renderPreview() {
  const btn = $("#btn-run");
  if (!S.settings.destination) {
    $("#tree").innerHTML = `<div class="empty">Choose a destination to preview the folders.</div>`;
    $("#preview-stats").textContent = ""; $("#skipped").innerHTML = ""; btn.disabled = true; return;
  }
  let p;
  try { p = await api("preview", { config: {} }); } catch (e) { return toast(e.message, true); }
  if (!p.ok) { $("#tree").innerHTML = `<div class="empty">${esc(p.message)}</div>`; btn.disabled = true; return; }
  const rows = [`<div class="trow root">${icon("folder")}<span class="tn">${esc(p.destination)}</span><span class="tc">${p.count}</span></div>`];
  treeRows(p.tree, 1, rows);
  $("#tree").innerHTML = rows.join("");
  $("#preview-stats").textContent = `${p.count} files · ${fmtBytes(p.total_bytes)}`;
  const dup = p.skipped.filter((s) => s.reason === "Duplicate").length, exc = p.skipped.filter((s) => s.reason === "Excluded").length;
  $("#skipped").innerHTML = dup || exc ? `Skipping ${[dup && `${dup} duplicate${dup > 1 ? "s" : ""}`, exc && `${exc} excluded`].filter(Boolean).join(" and ")}.` : "";
  const verb = S.settings.action === "move" ? "Move" : "Copy";
  $("#btn-run-label").textContent = `${verb} ${p.count} file${p.count === 1 ? "" : "s"}`;
  btn.disabled = p.count === 0;
}

$("#btn-run").addEventListener("click", async () => {
  if (S.settings.action === "move") {
    const ok = await confirmModal("Move files?", "Your files will be moved into the new folder structure. You can undo this afterwards from the results screen or Settings › History.", "Move files");
    if (!ok) return;
  }
  let r;
  try { r = await api("organise", { config: {} }); } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  $("#run-overlay").classList.remove("hidden");
  $("#run-progress").classList.remove("hidden");
  $("#run-done").classList.add("hidden");
  $("#run-title").textContent = S.settings.action === "move" ? "Moving files…" : "Copying files…";
  pollRun();
});
$("#btn-cancel-run").addEventListener("click", () => api("cancel_organise"));

function pollRun() {
  const tick = async () => {
    let p;
    try { p = await api("organise_progress"); } catch (e) { return setTimeout(tick, 800); }
    const pct = p.bytes_total ? (p.bytes_done / p.bytes_total) * 100 : p.total ? (p.done / p.total) * 100 : 0;
    $("#run-bar").style.width = pct.toFixed(1) + "%";
    $("#run-files").textContent = `${p.done} / ${p.total} files`;
    $("#run-bytes").textContent = `${fmtBytes(p.bytes_done)} of ${fmtBytes(p.bytes_total)}`;
    $("#run-current").textContent = p.current || "";
    if (p.state === "running") return setTimeout(tick, 300);
    if (p.state === "error") { $("#run-overlay").classList.add("hidden"); return toast(p.message || "Something went wrong", true); }
    showDone(p.result);
  };
  tick();
}

function showDone(res) {
  S.lastResult = res;
  const skipped = res.skipped.length;
  const moved = res.action === "move";
  $("#run-progress").classList.add("hidden");
  const d = $("#run-done");
  d.classList.remove("hidden");
  d.innerHTML = `<div class="done-icon">${icon(res.errors.length ? "warn" : "check")}</div>
    <h2>${res.cancelled ? "Stopped early" : res.errors.length ? "Done, with a few problems" : "Library organised"}</h2>
    <p class="muted">${moved ? "Moved" : "Copied"} into <span class="mono">${esc(res.destination)}</span></p>
    <div class="stats">
      <div class="stat"><b>${res.processed}</b><span>${moved ? "moved" : "copied"}</span></div>
      <div class="stat"><b>${skipped + res.already_there}</b><span>skipped${res.already_there ? ` (${res.already_there} already there)` : ""}</span></div>
      <div class="stat"><b>${res.errors.length}</b><span>errors</span></div>
    </div>
    ${res.errors.length ? `<div class="errs">${res.errors.map((e) => `${esc(e.name)} — ${esc(e.error)}`).join("<br>")}</div>` : ""}
    <div class="done-actions">
      <button class="btn primary" data-act="reveal">${icon("folder")}Show in Finder</button>
      ${res.exports.resolve ? `<button class="btn" data-act="csv">Resolve CSV</button>` : ""}
      ${res.processed ? `<button class="btn" data-act="undo">${icon("undo")}Undo</button>` : ""}
      <button class="btn ghost" data-act="close">Close</button>
    </div>`;
  d.onclick = async (e) => {
    const b = e.target.closest("[data-act]"); if (!b) return;
    const a = b.dataset.act;
    if (a === "reveal") api("reveal", { path: res.destination });
    if (a === "csv") api("reveal", { path: res.exports.resolve });
    if (a === "close") { $("#run-overlay").classList.add("hidden"); if (moved) await loadResults(); }
    if (a === "undo") {
      const ok = await confirmModal("Undo this run?", moved ? "Every file will be moved back to where it was." : "The copies will be deleted. Your original files are not affected.", "Undo", !moved);
      if (!ok) return;
      const u = await api("undo", { manifest: res.manifest });
      $("#run-overlay").classList.add("hidden");
      if (moved) await loadResults();
      toast(u.ok ? (moved ? `Restored ${u.restored} files` : `Removed ${u.removed} copies`) + (u.problems.length ? ` · ${u.problems.length} need attention` : "") : u.message, !u.ok);
    }
  };
}

/* ------------------------------------------------------------------ settings */
async function renderSettings() {
  const st = S.settings;
  $("#gap").value = st.gap_hours || 2;
  $("#gap-val").textContent = `${st.gap_hours || 2} h`;
  $("#opt-geocode").checked = !!st.geocode;
  $("#opt-autotag").checked = autotagOn();
  $("#opt-autotag").disabled = !S.autotagAvailable;
  refreshSceneModel();
  $("#autotag-status").textContent = S.autotagAvailable ? ""
    : "Auto-tagging isn't available in this copy of ClipSort: the face detector is missing.";
  renderLicences();
  const ex = S.exif || {};
  $("#exif-status").innerHTML = ex.available
    ? `<span style="color:var(--ok)">✓ ExifTool ${esc(ex.version || "")} ${ex.bundled ? "built in" : "(system copy)"}</span> — reads camera models, maker notes (where log profiles hide), GPS, photo orientation and offline place names. Nothing to install.`
    : `<span style="color:var(--warn)">ExifTool couldn't start.</span> It needs the Perl that ships with macOS (<span class="mono">/usr/bin/perl</span>). ClipSort still works, with less detail.`;
  try {
    const h = await api("history", {});
    $("#history").innerHTML = h.length ? h.map((r) => `<div class="hist"><span class="grow">${esc(r.created.replace("T", " "))} · ${r.action === "move" ? "Moved" : "Copied"} ${r.count} files</span>
      ${r.undone ? `<span class="muted small">Undone</span>` : `<button class="btn sm" data-undo="${esc(r.manifest)}" data-action="${r.action}">${icon("undo", "sm")}Undo</button>`}</div>`).join("")
      : `<p class="hint">No runs yet in ${st.destination ? `<span class="mono">${esc(st.destination)}</span>` : "your destination"}.</p>`;
  } catch (e) { /* ignore */ }
}
$("#gap").addEventListener("input", (e) => ($("#gap-val").textContent = `${e.target.value} h`));
$("#gap").addEventListener("change", async (e) => {
  S.settings.gap_hours = +e.target.value;
  if (S.clips.length) { const r = await api("regroup", { gap_hours: +e.target.value }); await loadResults(r); toast(`Regrouped into ${S.sessions.length} shoot${S.sessions.length === 1 ? "" : "s"}`); }
  else await api("save_settings", { settings: { gap_hours: +e.target.value } });
});
/* Settings › Auto-tagging › scene model download. The only network use, and only on a click. */
let sceneModelTimer = null;
function renderSceneModel() {
  const m = S.sceneModel; if (!m) return;
  const mb = (b) => Math.round(b / 1e6);
  let html;
  if (m.ready) {
    html = `<p class="hint">Scene model downloaded (${m.size_mb} MB). Scene tags: ${esc(CONTENT_TAGS.slice(PEOPLE_TAGS.length).join(", "))}.</p>
      <button class="btn sm" id="btn-scene-remove">Remove scene model</button>`;
  } else if (m.state === "downloading") {
    const pct = Math.min(100, Math.round((m.done / m.total) * 100));
    html = `<div class="meter"><div class="meter-fg plain" style="width:${pct}%"></div></div>
      <p class="hint">Downloading… ${pct}% (${mb(m.done)} of ${mb(m.total)} MB)</p>
      <button class="btn sm" id="btn-scene-pause">Pause</button>`;
  } else {
    const resume = m.done > 0;
    html = `<p class="hint">Scene tags (Landscape, Food, Water …) need a one-off download of the SigLIP model. This is the only time it uses the internet; after that, scene tagging runs on this Mac.</p>
      ${m.message ? `<p class="hint" style="color:var(--${m.state === "error" ? "danger" : "text-2"})">${esc(m.message)}</p>` : ""}
      <button class="btn sm" id="btn-scene-download">${resume ? `Carry on downloading (${mb(m.done)} of ${m.size_mb} MB done)` : `Download scene tagging model (about ${m.size_mb} MB)`}</button>`;
  }
  $("#scene-model").innerHTML = html;
  clearTimeout(sceneModelTimer);
  if (m.state === "downloading") sceneModelTimer = setTimeout(refreshSceneModel, 500);
}
async function refreshSceneModel() {
  try { S.sceneModel = await api("scene_model_status"); } catch (e) { return; }
  renderSceneModel();
}
$("#scene-model").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.id === "btn-scene-download") S.sceneModel = await api("download_scene_model");
  if (b.id === "btn-scene-pause") S.sceneModel = await api("pause_scene_model_download");
  if (b.id === "btn-scene-remove") {
    if (!(await confirmModal("Remove the scene model?", "Scene tags won't be suggested until you download it again. People tags, your own tag choices and everything else stay as they are.", "Remove", true))) return;
    S.sceneModel = await api("remove_scene_model");
    toast("Scene model removed. Scan again to update suggestions.");
  }
  renderSceneModel();
});

$("#opt-autotag").addEventListener("change", async (e) => {
  S.settings = await api("save_settings", { settings: { autotag: e.target.checked } });
  $("#content-keys").classList.toggle("hidden", !autotagOn());
  if (!S.clips.length) return;
  renderReview();
  const missing = S.clips.filter((c) => c.media_type === "video" && !c.error && !analysed(c)).length;
  if (autotagOn() && missing) toast(`Scan again to get content suggestions for ${missing} clip${missing === 1 ? "" : "s"}. Only the new analysis runs; everything else is cached.`, false, true);
});
$("#opt-geocode").addEventListener("change", (e) => api("save_settings", { settings: { geocode: e.target.checked } }).then((s) => (S.settings = s)));
$("#history").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-undo]"); if (!b) return;
  const moved = b.dataset.action === "move";
  if (!(await confirmModal("Undo this run?", moved ? "Every file will be moved back to where it was." : "The copies will be deleted. Your originals are not affected.", "Undo", !moved))) return;
  const u = await api("undo", { manifest: b.dataset.undo });
  toast(u.ok ? (moved ? `Restored ${u.restored} files` : `Removed ${u.removed} copies`) : u.message, !u.ok);
  if (moved && S.clips.length) await loadResults();
  renderSettings();
});

/* ------------------------------------------------------------------ licences (Settings) */
let LICENCES = [];
async function renderLicences() {
  if (!LICENCES.length) {
    try { LICENCES = await api("licences"); } catch (e) { $("#licences").innerHTML = `<p class="hint">Licence files are missing from this copy of ClipSort.</p>`; return; }
  }
  $("#licences").innerHTML = LICENCES.map((l, i) => `<button class="lic" data-lic="${i}">
      <span><b>${esc(l.name)}</b> <span class="ver">${esc(l.version)}</span></span>
      <span class="kind">${esc(l.licence)}</span>
      <span class="use">${esc(l.use)}</span></button>`).join("");
}
async function showLicence(l) {
  if (l.text == null) l.text = await api("licence_text", { file: l.file });
  const box = $("#modal-body");
  box.classList.add("wide");
  box.innerHTML = `<h3>${esc(l.name)} ${l.version ? `<span class="ver mono muted">${esc(l.version)}</span>` : ""}</h3>
    <div class="lic-meta"><span>${esc(l.licence)}</span><a data-link="${esc(l.url)}">${esc(l.url.replace(/^https?:\/\//, ""))}</a>
      ${l.source ? `<a data-link="${esc(l.source)}">Source code</a>` : ""}</div>
    <pre class="lic-text">${esc(l.text)}</pre>
    <div class="modal-actions"><button class="btn primary" data-close>Close</button></div>`;
  $("#modal").classList.remove("hidden");
  const close = () => { $("#modal").classList.add("hidden"); box.classList.remove("wide"); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("keydown", onKey);
  box.onclick = (e) => {
    const a = e.target.closest("[data-link]");
    if (a) return api("open_link", { url: a.dataset.link });
    if (e.target.closest("[data-close]")) close();
  };
}
$("#licences").addEventListener("click", (e) => { const b = e.target.closest("[data-lic]"); if (b) showLicence(LICENCES[+b.dataset.lic]); });
$("#btn-licence-files").addEventListener("click", () => api("reveal_licences"));

/* ------------------------------------------------------------------ boot */
(async function boot() {
  try {
    const st = await api("state");
    S.settings = st.settings; S.levelsMeta = st.levels; S.exif = st.exiftool;
    S.autotagAvailable = !!st.autotag_available;
    if (st.content_tags) CONTENT_TAGS = st.content_tags;
    if (st.people_tags) PEOPLE_TAGS = st.people_tags;
    S.sceneModel = st.scene_model;
    renderContentMenu();
    $("#content-keys").classList.toggle("hidden", !autotagOn());
    if (st.profiles) PROFILE_GROUPS = st.profiles;
    renderProfileMenu();
    applyTheme(S.settings.theme || document.documentElement.dataset.theme);
    $("#rail-foot").innerHTML = `ClipSort v${esc(st.version)}${st.exiftool?.available ? ` · ExifTool ${esc(st.exiftool.version)}` : ""}`;
    renderRecents();
    if (st.has_results) { await loadResults(); show("review"); }
  } catch (e) {
    toast("Couldn't reach the ClipSort engine: " + e.message, true);
  }
})();
