/* clipdump front-end. Plain JavaScript, no framework: talks to the Python engine via POST /api/<method>. */
"use strict";

// The product name, typed once for the page and always lowercase. Everything that shows the name uses
// this (the window title and any [data-app-name] element too, filled in just below). Python has its own
// APP_NAME in clipsort/__init__.py; keep the two the same.
const APP_NAME = "clipdump";
document.title = APP_NAME;
document.querySelectorAll("[data-app-name]").forEach((el) => { el.textContent = APP_NAME; });

const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Icons come from the sprite at the bottom of index.html. Two sizes only:
// icon("folder", "sm") is 14px, for use next to text; icon("x") is 18px, for an icon on its own.
const icon = (id, size = "") => `<svg class="i ${size}"><use href="#i-${id}"/></svg>`;

// What to say when the engine can't be reached at all (it crashed, or the app is closing)
const ENGINE_GONE = `The engine isn't responding. Quit ${APP_NAME} and open it again. Your footage hasn't been touched.`;

async function api(name, args = {}) {
  let r, j;
  try {
    r = await fetch("/api/" + name, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-ClipSort-Token": TOKEN },
      body: JSON.stringify(args),
    });
    j = await r.json();
  } catch (e) {
    throw new Error(ENGINE_GONE);  // no answer, or not one the page can read
  }
  if (r.status === 403) throw new Error(`This window has lost its connection to ${APP_NAME}. Quit ${APP_NAME} and open it again.`);
  // The engine's errors are already in plain English (clipsort/errors.py)
  if (!j.ok) throw new Error(j.error || `Something went wrong inside ${APP_NAME}. Try again.`);
  return j.data;
}

const S = {
  settings: {}, levelsMeta: {}, nameTokens: {}, defaultTemplate: "", clips: [], sessions: [], byId: new Map(), sessById: new Map(),
  filters: {}, search: "", selected: new Set(), anchor: null,
  active: null,  // the clip the inspector and player show (a plain click, arrows). Separate from the ticked
                 // clips: ticking never changes it, and setting it never changes the ticks.
  view: "import", hasExif: false, lastResult: null,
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
// Counts in the UI: plural(1, "file") = "1 file", plural(3, "file") = "3 files",
// plural(2, "copy", "copies") = "2 copies". noun() is the word on its own, for when the number is styled separately.
const noun = (n, word, many = word + "s") => (n === 1 ? word : many);
const plural = (n, word, many) => `${n} ${noun(n, word, many)}`;
const roll = (c) => c.roll_override || c.roll_auto || "B-Roll";
// The engine wasn't sure about this clip's roll (speech.classify_roll). Once you pick A or B yourself, it's settled.
const needsRollCheck = (c) => c.media_type === "video" && !c.roll_override && !!c.roll_needs_check;
const rollCheckReason = (c) => c.roll_auto === "B-Roll"
  ? "Sounds like background noise, which may include voices, rather than someone talking to camera"
  : "Could be someone talking to camera, or just background noise";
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
  const parts = [plural(g.faces, "face"),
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
const typeIcon = (c) => ({ video: "clip", photo: "photo", audio: "audio" }[c.media_type] || "clip");
const orientIcon = (o) => ({ Vertical: "vert", Horizontal: "horiz", Square: "square" }[o]);

let toastTimer;
// The Undo the message on screen offers, if any. ⌘Z runs it while that message is showing
// (see undoFromKeyboard). It's cleared as soon as the message goes or another one replaces it.
let toastUndo = null;
// warn: a heads-up that needs reading, so it uses the warning colour and stays up longer
// action (optional): { label, run } adds a button, e.g. Undo. The toast then stays up longer too.
function toast(msg, err = false, warn = false, action = null) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "") + (warn ? " warn" : "");
  toastUndo = null;
  const hide = () => { t.classList.add("hidden"); toastUndo = null; };
  if (action) {
    const b = document.createElement("button");
    t.classList.add("has-action");
    b.className = "btn sm"; b.textContent = action.label;
    b.addEventListener("click", () => { hide(); action.run(); });
    t.append(b);
    if (action.label === "Undo") { toastUndo = action.run; b.title = "Undo (⌘Z)"; }
  }
  // Errors and warnings stay up long enough to read; a plain "done" message goes quickly
  clearTimeout(toastTimer); toastTimer = setTimeout(hide, err || warn || action ? 9000 : 3200);
}
// ⌘Z: the same as pressing Undo in the message, so it only works while that message is up.
// Returns true when there was something to undo.
function undoFromKeyboard() {
  if (!toastUndo) return false;
  const run = toastUndo;
  $("#toast").classList.add("hidden"); toastUndo = null;
  run();
  return true;
}

/* Dialogs. There's one dialog box (#modal), used by confirmModal, promptModal and the licence viewer.
   showModal() opens it and moves the keyboard into it. While it's open, Tab only cycles through its
   own buttons and fields, and Esc calls onEsc (usually Cancel). hideModal() closes it and puts the
   keyboard back on whatever had it before (like the Organise button).
   The run overlay works the same way while files are being copied or moved (see topLayer). */
const MODAL = { open: false, onEsc: null, back: null };
function showModal(onEsc, focusEl) {
  MODAL.open = true; MODAL.onEsc = onEsc; MODAL.back = document.activeElement;
  const box = $("#modal-body");
  const title = box.querySelector("h3"); if (title) title.id = "modal-title";  // the dialog's name for screen readers
  $("#modal").classList.remove("hidden");
  (focusEl || box.querySelector("button, input"))?.focus();
}
function hideModal() {
  MODAL.open = false; MODAL.onEsc = null;
  $("#modal").classList.add("hidden");
  const back = MODAL.back; MODAL.back = null;
  if (back && back.isConnected && back.offsetParent !== null) back.focus();  // only if it's still on screen
}
// The layer the keyboard has to stay in right now: the dialog, else the run overlay, else nothing
function topLayer() {
  if (MODAL.open) return $("#modal-body");
  const ov = $("#run-overlay");
  return ov.classList.contains("hidden") ? null : ov;
}
// Runs before every other key handler (capture phase), so the page behind never sees Esc or Tab
document.addEventListener("keydown", (e) => {
  const layer = topLayer();
  if (!layer) return;
  if (e.key === "Escape") {
    e.preventDefault(); e.stopImmediatePropagation();
    if (MODAL.open) MODAL.onEsc?.();
    else if (!$("#run-done").classList.contains("hidden")) closeRun();  // a run still in progress ignores Esc
    return;
  }
  if (e.key !== "Tab") return;
  // Everything you can Tab to, including a scrollable list made focusable on purpose (the run's problems)
  const items = [...layer.querySelectorAll("button, input, select, textarea, [tabindex]:not([tabindex='-1'])")]
    .filter((el) => !el.disabled && el.offsetParent !== null);
  if (!items.length) return e.preventDefault();
  const first = items[0], last = items[items.length - 1], at = document.activeElement;
  if (!layer.contains(at) || (e.shiftKey && at === first) || (!e.shiftKey && at === last)) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  }
}, true);

// Ask a yes/no question. The keyboard starts on Cancel, so pressing Enter by accident never
// moves files or deletes anything. Esc also means Cancel.
function confirmModal(title, body, okLabel = "Confirm", danger = false) {
  return new Promise((resolve) => {
    $("#modal-body").innerHTML = `<h3>${esc(title)}</h3><p>${body}</p>
      <div class="modal-actions"><button class="btn ghost" data-r="0">Cancel</button><button class="btn ${danger ? "danger" : "primary"}" data-r="1">${esc(okLabel)}</button></div>`;
    const answer = (yes) => { hideModal(); resolve(yes); };
    $("#modal-body").onclick = (e) => {
      const b = e.target.closest("[data-r]"); if (b) answer(b.dataset.r === "1");
    };
    showModal(() => answer(false), $("#modal-body [data-r='0']"));
  });
}

// Show a file (or folder) in the Finder. Says so if it's gone (moved, deleted, or its drive unplugged).
async function revealPath(path, what = "That file") {
  try {
    if (!(await api("reveal", { path }))) toast(`${what} isn't there any more. It may have been moved or deleted, or its drive unplugged.`, true);
  } catch (e) { toast(e.message, true); }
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
  if (view !== "review") playerStop();  // nothing keeps playing once you leave Review
  S.view = view;
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
  $$(".step").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  $$(".rail-link").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view === "organise") { arriveOrganise(); renderOrganise(); }
  if (view === "settings") renderSettings();
  if (view === "import") refreshCardList();
  if (view === "review") { renderContinue(); maybeShowPreviewHint(); }  // "Skip duplicates" may have changed in Organise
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
    r.map((p) => `<button class="recent" data-path="${esc(p)}">${icon("folder", "sm")}<span>${esc(p)}</span></button>`).join("") : "";
}
$("#recents").addEventListener("click", (e) => { const b = e.target.closest(".recent"); if (b) startScan(b.dataset.path); });
$("#btn-choose-source").addEventListener("click", async () => { const p = await chooseFolder(); if (p) startScan(p); });
$("#btn-show-path").addEventListener("click", () => {
  const show = $("#path-entry").classList.contains("hidden");
  $("#path-entry").classList.toggle("hidden", !show);
  $("#btn-show-path").setAttribute("aria-expanded", String(show));
  $("#btn-show-path").classList.toggle("hidden", show);
  if (show) $("#source-path").focus();
});
$("#btn-scan-path").addEventListener("click", () => { const p = $("#source-path").value.trim(); if (p) startScan(p); });
$("#source-path").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#btn-scan-path").click(); });
$("#btn-cancel-scan").addEventListener("click", () => api("cancel_scan").catch((e) => toast(e.message, true)));

let scanStarting = false;  // a scan is being asked for: a second click (or Enter) doesn't ask again
async function startScan(path) {
  if (scanStarting) return;
  scanStarting = true;
  try {
    const r = await api("scan", { source: path });
    if (!r.ok) return toast(r.message, true);
    if (r.preset) await refreshAfterImportDefault();
    if (r.warning) toast(r.warning, false, true);
    else if (r.preset) presetImportToast(r.preset);
    else if (r.scene_hint && !S.sceneHintShown) {
      S.sceneHintShown = true;  // once per session is enough
      toast("Scene tags (Landscape, Food, Water …) are skipped until you download the scene model in Settings › Auto-tagging. People tags still work.", false, true);
    }
  } catch (e) { return toast(e.message, true); }
  finally { scanStarting = false; }
  show("import");
  importPane("import-scanning");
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

// How many progress checks in a row can fail (about 12 seconds) before the screen gives up and says so
const MAX_POLL_FAILURES = 15;

function pollScan() {
  let failures = 0;
  const tick = async () => {
    let p;
    try { p = await api("scan_progress"); failures = 0; } catch (e) {
      if (++failures < MAX_POLL_FAILURES) return setTimeout(tick, 800);
      $("#import-scanning").classList.add("hidden");
      $("#import-idle").classList.remove("hidden");
      return toast(e.message, true);
    }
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
      await loadResults();
      if (S.clips.length) show("review");
      // Acknowledge the work: what the scan found, in one line (unless the scan sent its own message)
      if (p.message) toast(p.message);
      else if (S.clips.length) {
        // A rescan keeps the exclusions of clips it finds again, so say so rather than surprise anyone
        const kept = S.clips.filter((c) => c.excluded).length;
        toast(`Sorted ${plural(S.clips.length, "clip")} into ${plural(S.sessions.length, "shoot")}` + (kept ? `. ${kept} still excluded from before` : ""));
      }
    } else if (p.state === "error") toast(p.message || "The scan stopped because of a problem. Try scanning again.", true);
    else if (p.state === "cancelled") toast(S.clips.length ? "Scan cancelled. The clips from your last scan are still here." : "Scan cancelled");
  };
  tick();
}

// keepTicks: a regroup or an undone Move reloads the same clips, so the ticks (the scope for
// Organise) stay, minus any clip that's gone. A new scan (or opening clipdump) starts afresh.
async function loadResults(data, keepTicks = false) {
  const r = data || (await api("results"));
  playerUnload();
  S.clips = r.clips; S.sessions = r.sessions;
  S.byId = new Map(S.clips.map((c) => [c.id, c]));
  S.sessById = new Map(S.sessions.map((s) => [s.id, s]));
  S.selected = keepTicks ? new Set([...S.selected].filter((id) => S.byId.has(id))) : new Set();
  if (!keepTicks) { ANCHOR.last = null; gridScroll.scrollTop = 0; }  // a new scan starts at the top
  // The same clips again (a regroup, an undone Move): the clip you were viewing stays active
  S.active = keepTicks && S.byId.has(S.active) ? S.active : null;
  S.filters = {};
  enableSteps(S.clips.length > 0);
  $("#step-review-sub").textContent = S.clips.length ? plural(S.clips.length, "file") : "Check categories";
  renderReview();
}

/* ------------------------------------------------------------------ card offload
   Offload first, sort second: copy a card to a primary drive (and optionally a backup drive),
   check every copy, then scan the copy on the primary drive. The work is all in
   clipsort/offload.py. Import lists the cards plugged in (checked every 2 s while its first screen
   shows); "Offload this card" opens the setup, then the progress, then the result. */
const OFF = { source: null, name: "", cardsKey: null, seq: 0, nameTouched: false, ejected: false, polling: false };
// What a drive's status is called on screen (offload.py: destinations → status)
const DRIVE_STATUS = { verified: "Verified", pending: "Back up later", stopped: "Stopped", cancelled: "Stopped",
  copying: "Not finished", verifying: "Not finished", undone: "Undone" };

// A drive's status in words. A copy recorded as verified whose folder is no longer on the (connected)
// drive says so, instead of still claiming it's there: it was moved or deleted outside clipdump.
function driveStatusText(d) {
  if (d.connected && d.found === false && ["verified", "copying", "verifying"].includes(d.status)) return "Copy not found";
  return DRIVE_STATUS[d.status] || d.status;
}

// Which part of the Import screen shows: the start, a scan, or one of the offload screens
function importPane(id) {
  ["import-idle", "import-scanning", "offload-setup", "offload-running", "offload-done"]
    .forEach((p) => $("#" + p).classList.toggle("hidden", p !== id));
  if (id === "import-idle") refreshCardList();
}

async function refreshCardList() {
  if (S.view !== "import" || $("#import-idle").classList.contains("hidden")) return;
  let cards;
  try { cards = await api("list_cards"); } catch (e) { return; }
  const key = JSON.stringify(cards);
  if (key === OFF.cardsKey) return;  // nothing changed: don't rebuild under the pointer
  OFF.cardsKey = key;
  const meta = (c) => c.files == null ? `Can't read this card in ${APP_NAME} yet`
    : [plural(c.files, "file"), fmtBytes(c.bytes), c.clips ? plural(c.clips, "clip") : ""].filter(Boolean).join(" · ");
  $("#cards").innerHTML = cards.map((c) => `<div class="sd-card">${icon("card")}<span class="sd-text"><span class="sd-name">${esc(c.name)}</span><span class="sd-meta">${esc(meta(c))}</span></span>
        <button class="btn primary" data-offload="${esc(c.path)}" data-name="${esc(c.name)}">Offload this card</button></div>`).join("");
  $("#offload-hint").innerHTML = cards.length
    ? `Or <button class="link" data-offload-folder>offload a folder</button>.`
    : `Put a card in, or <button class="link" data-offload-folder>offload a folder</button>.`;
  // With a card in, offloading it is the first thing to do, so the folder button steps back
  $("#btn-choose-source").classList.toggle("primary", !cards.length);
}
setInterval(refreshCardList, 2000);
$("#import-idle").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-offload]");
  if (b) return openOffload(b.dataset.offload, b.dataset.name);
  if (e.target.closest("[data-offload-folder]")) {
    const p = await chooseFolder();
    if (p) openOffload(p, p.split("/").filter(Boolean).pop());
  }
});

/* setup */
async function openOffload(path, name) {
  OFF.source = path; OFF.name = name; OFF.nameTouched = false;
  $("#off-title").textContent = `Offload “${name}”`;
  $("#off-lead").textContent = "Checking the card…";
  $("#off-primary").value = S.settings.offload_primary || "";
  $("#off-backup").value = S.settings.offload_backup || "";
  $("#off-later").checked = false; OFF.laterAuto = false;
  $("#off-name").value = "";
  showOffName(false);
  importPane("offload-setup");
  await checkOffload();
  ($("#off-primary").value ? $("#btn-off-start") : $("#off-primary")).focus();
}

function setMsg(id, text, kind = "") {
  const el = $("#" + id);
  el.innerHTML = text; el.className = "off-msg" + (kind ? " " + kind : "");
}

// Ask the engine whether this offload can start, and show each problem under its own box
async function checkOffload() {
  const seq = ++OFF.seq;
  const primary = $("#off-primary").value.trim(), backup = $("#off-backup").value.trim(), later = $("#off-later").checked;
  let r;
  try {
    r = await api("offload_preflight", { source: OFF.source, primary, backup: backup || null,
      name: $("#off-name").value.trim() || null, backup_later: later });
  } catch (e) { return toast(e.message, true); }
  if (seq !== OFF.seq) return;  // a newer check is on its way
  // The backup drive isn't plugged in: back it up later instead, and say so. If clipdump turned
  // "Back up later" on itself and the drive is now there, it turns it off again.
  if (!later && r.backup_missing) { $("#off-later").checked = true; OFF.laterAuto = true; return checkOffload(); }
  if (later && OFF.laterAuto && backup && !r.backup_missing) { $("#off-later").checked = false; OFF.laterAuto = false; return checkOffload(); }
  const f = r.fields || {};
  const folderName = (p) => p ? p.split("/").pop() : "";
  $("#off-lead").textContent = f.source ? "" : `${plural(r.files, "file")} · ${fmtBytes(r.bytes)}.`
    + (r.skipped?.length ? ` ${plural(r.skipped.length, "shortcut")} on the card will be skipped.` : "");
  $("#off-source-msg").textContent = f.source || "";
  $("#off-source-msg").classList.toggle("hidden", !f.source);
  if (f.primary && primary) setMsg("off-primary-msg", esc(f.primary), "err");
  else setMsg("off-primary-msg", "");
  if (later) setMsg("off-backup-msg", r.backup_missing && backup ? `“${esc(backup.split("/")[2] || backup)}” isn't connected, so it'll be backed up later.` : "", r.backup_missing ? "warn" : "");
  else if (f.backup && backup) setMsg("off-backup-msg", esc(f.backup), "err");
  else setMsg("off-backup-msg", "");
  $("#off-name").placeholder = r.name || "";
  const made = folderName(r.folders.primary);
  $("#off-name-text").textContent = made || r.name || "";
  // "Back up later" only matters once there's a backup drive (or it was switched on)
  $("#off-later-row").classList.toggle("hidden", !backup && !$("#off-later").checked);
  setMsg("off-folders", made && made !== r.name ? `“${esc(r.name)}” is taken, so the folder will be called “${esc(made)}”.` : "");
  $("#btn-off-start").disabled = !r.ok;
  $("#btn-off-start").textContent = r.ok ? `Start offload · ${fmtBytes(r.bytes)}` : "Start offload";
}
// The folder name is one line with a Change link; the field only shows once you ask for it
function showOffName(edit) {
  $("#off-name-field").classList.toggle("hidden", !edit);
  $("#off-name-line").classList.toggle("hidden", edit);
  if (edit) $("#off-name").focus();
}
$("#btn-off-rename").addEventListener("click", () => showOffName(true));
let offCheckTimer;
const recheckSoon = () => { clearTimeout(offCheckTimer); offCheckTimer = setTimeout(checkOffload, 350); };
["off-primary", "off-backup", "off-name"].forEach((id) => $("#" + id).addEventListener("input", recheckSoon));
$("#off-later").addEventListener("change", () => { OFF.laterAuto = false; checkOffload(); });
$("#offload-setup").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-choose]"); if (!b) return;
  const p = await chooseFolder();
  if (p) { $("#" + b.dataset.choose).value = p; if (b.dataset.choose === "off-backup") $("#off-later").checked = false; checkOffload(); }
});
$("#btn-off-back").addEventListener("click", () => importPane("import-idle"));

$("#btn-off-start").addEventListener("click", async () => {
  const b = $("#btn-off-start");
  if (b.disabled) return;
  b.disabled = true;
  const primary = $("#off-primary").value.trim(), backup = $("#off-backup").value.trim();
  let r;
  try {
    r = await api("start_offload", { source: OFF.source, primary, backup: backup || null,
      name: $("#off-name").value.trim() || null, backup_later: $("#off-later").checked });
  } catch (e) { b.disabled = false; return toast(e.message, true); }
  if (!r.ok) { toast(r.message, true); return checkOffload(); }
  S.settings.offload_primary = primary; S.settings.offload_backup = backup;
  watchOffload();
});

/* progress */
function watchOffload() {
  OFF.ejected = false;
  importPane("offload-running");
  $("#off-drives").innerHTML = "";
  if (OFF.polling) return;
  OFF.polling = true;
  let failures = 0;
  const tick = async () => {
    let p;
    try { p = await api("offload_progress"); failures = 0; } catch (e) {
      if (++failures < MAX_POLL_FAILURES) return setTimeout(tick, 800);
      OFF.polling = false;
      return toast(e.message, true);
    }
    renderOffloadProgress(p);
    if (p.state === "running") return setTimeout(tick, 300);
    OFF.polling = false;
    if (p.result) showOffloadDone(p.result);
    else importPane("import-idle");
  };
  tick();
}

function renderOffloadProgress(p) {
  const verifying = p.phase === "Verifying", checking = p.phase === "Checking earlier copies";
  const drives = Object.entries(p.drives || {});
  const total = verifying ? p.verify_total : p.bytes_total;
  // Copying: what's been read from the card. Verifying: the slowest drive's check.
  const done = verifying ? Math.min(...drives.map(([, d]) => d.verified_bytes || 0)) : p.bytes_done;
  const pct = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
  $("#off-ring").style.strokeDashoffset = 326.7 * (1 - pct / 100);
  $("#off-pct").textContent = checking ? "…" : pct + "%";
  $("#off-count").textContent = verifying ? `${fmtBytes(done)} / ${fmtBytes(total)}` : `${p.files_done} / ${plural(p.files_total, "file")}`;
  $("#off-step").textContent = checking ? "Before copying" : `Step ${verifying ? 2 : 1} of 2`;
  $("#off-phase").textContent = (checking ? "Checking the earlier copies" : verifying ? "Checking every copy" : p.phase === "Copying" ? "Copying the card" : "Getting ready") + "…";
  $("#off-eta").textContent = p.phase === "Starting" ? "" : p.eta == null ? "Working out the time left…" : fmtLeft(p.eta);
  $("#off-elapsed").textContent = p.elapsed != null ? `${fmtDur(p.elapsed)} elapsed` : "";
  $("#off-drives").innerHTML = drives.map(([, d]) => {
    const n = verifying ? d.verified_bytes || 0 : d.copied_bytes || 0;
    const w = total ? Math.min(100, (n / total) * 100) : 0;
    return `<div class="off-drive"><div class="off-drive-h"><b>${esc(d.label)}</b><span>${fmtBytes(n)} ${verifying ? "checked" : "copied"}</span></div>
      <div class="bar"><div class="bar-fg" style="width:${w.toFixed(1)}%"></div></div></div>`;
  }).join("");
  $("#off-current").textContent = [p.speed ? `${fmtBytes(p.speed)}/s` : "", p.current || ""].filter(Boolean).join(" · ");
}
$("#btn-off-cancel").addEventListener("click", async () => {
  if (!(await confirmModal("Stop the offload?", "You can carry on later with Resume.", "Stop offload", true))) return;
  api("cancel_offload").catch((e) => toast(e.message, true));
});

/* result */
function showOffloadDone(res) {
  const s = res.summary;
  importPane("offload-done");
  const ok = res.state === "done";
  const roles = Object.entries(s.drives);
  const verifiedOn = roles.filter(([, d]) => d.status === "verified").map(([, d]) => `“${esc(d.label)}”`);
  const problems = res.problems || [];
  const statusHtml = (d) => d.status === "verified" && d.found !== false ? `<span class="is-ok">${icon("check", "sm")} Verified</span>`
    : d.status === "pending" ? `<span class="is-warn">Back up later</span>`
    : `<span class="is-bad">${icon("warn", "sm")} ${esc(driveStatusText(d))}</span>`;
  const backup = s.drives.backup;
  // The backup drive went away: offer to finish on the primary alone and back up later
  const stoppedBackup = backup && ["stopped", "cancelled"].includes(backup.status) && !backup.connected;
  const d = $("#offload-done");
  d.innerHTML = `<div class="done-icon ${ok ? "" : "has-errors"}">${icon(ok ? "check" : "warn")}</div>
    <h2 class="off-title" id="off-done-title">${ok ? (res.backup_pending ? "Copied and verified" : "Card offloaded") : res.state === "cancelled" ? "Offload stopped" : "The offload stopped"}</h2>
    <p class="${ok ? "muted" : ""}">${ok ? `${plural(s.files, "file")} copied and checked on ${verifiedOn.join(" and ")}.` : esc(res.message)}</p>
    <div class="stats">
      <div class="stat"><b>${s.files}</b><span>${noun(s.files, "file")}</span></div>
      <div class="stat"><b>${esc(fmtBytes(s.bytes))}</b><span>from “${esc(s.source)}”</span></div>
      <div class="stat"><b>${problems.length}</b><span>${noun(problems.length, "problem")}</span></div>
    </div>
    <div class="off-rds">${roles.map(([role, dr]) => `<div class="off-rd"><b>${esc(dr.label || "Backup drive")}</b>${statusHtml(dr)}
      <span class="grow" title="${esc(dr.folder || "")}">${esc(dr.folder || "")}</span>
      ${dr.folder && dr.connected ? `<button class="btn sm" data-reveal="${esc(dr.folder)}">${icon("folder", "sm")}Show</button>` : ""}</div>`).join("")}</div>
    ${res.backup_pending && ok ? `<p class="off-note">Only one copy so far. Keep the card until the backup is synced.</p>` : ""}
    ${problems.length ? `<div class="errs" tabindex="0" aria-label="Problems">${problems.map((x) => `<div class="err-row"><b>${esc(x.path)}</b>: ${x.error === res.message ? "was being copied when the offload stopped" : esc(x.error)}</div>`).join("")}</div>` : ""}
    <div class="done-actions">
      ${ok ? `<button class="btn primary" data-off="scan">${icon("arrow", "sm")}Scan this offload</button>` : `<button class="btn primary" data-off="resume">Resume</button>`}
      ${stoppedBackup ? `<button class="btn" data-off="without">Continue without the backup</button>` : ""}
      ${ok && s.can_sync && backup?.connected ? `<button class="btn" data-off="sync">Sync backup now</button>` : ""}
      ${s.card && s.card_connected && !OFF.ejected && roles.some(([, dr]) => dr.verified === s.files) ? `<button class="btn" data-off="eject">${icon("eject", "sm")}Eject card</button>` : ""}
      <button class="btn ghost" data-off="close">Done</button>
    </div>`;
  d.querySelector("[data-off]").focus();
  d.onclick = async (e) => {
    const r = e.target.closest("[data-reveal]");
    if (r) return revealPath(r.dataset.reveal, "That folder");
    const b = e.target.closest("[data-off]"); if (!b) return;
    const act = b.dataset.off;
    if (act === "close") return importPane("import-idle");
    if (act === "scan") return startScan(s.drives.primary.folder);
    if (act === "eject") {
      let j;
      try { j = await api("eject_card", { manifest: s.manifest }); } catch (err) { return toast(err.message, true); }
      if (!j.ok) return toast(j.message, true);
      OFF.ejected = true; b.remove();
      return toast([j.message, j.warning].filter(Boolean).join(" "), false, !!j.warning);
    }
    offloadAction(act, s.manifest);
  };
}

// Resume, carry on without the backup, or sync the backup: from the result screen or History
async function offloadAction(act, manifest) {
  let r;
  try {
    if (act === "sync") r = await api("sync_backup", { manifest });
    else r = await api("resume_offload", { manifest, backup_later: act === "without" });
  } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  show("import");
  watchOffload();
}

/* Settings › History: the card offloads, with what can be done with each one now */
function offloadHistoryRow(r) {
  const drives = Object.values(r.drives).map((d) => `${esc(d.label || "Backup")}: ${esc(driveStatusText(d).toLowerCase())}`).join(" · ");
  const acts = [
    r.can_resume ? `<button class="btn sm" data-off-hist="resume">Resume</button>` : "",
    r.can_sync ? `<button class="btn sm" data-off-hist="sync">Sync backup</button>` : "",
    r.can_scan ? `<button class="btn sm" data-off-hist="scan">Scan</button>` : "",
    r.can_undo ? `<button class="btn sm" data-off-hist="undo">${icon("undo", "sm")}Undo</button>` : `<span class="muted small">Undone</span>`,
  ].join("");
  return `<div class="hist" data-manifest="${esc(r.manifest)}" data-folder="${esc(r.drives.primary?.folder || "")}">
    <span class="grow">${esc((r.drives.primary?.folder || "").split("/").pop() || r.name)} · ${plural(r.files, "file")} · ${esc(fmtBytes(r.bytes))}<br><span class="muted">${esc(r.created.slice(0, 16).replace("T", " "))} · ${drives}</span></span>
    <span class="hist-acts">${acts}</span></div>`;
}
async function renderOffloadHistory() {
  try {
    const h = await api("offload_history");
    $("#offload-history").innerHTML = h.length ? h.map(offloadHistoryRow).join("") : `<p class="hint">Cards you offload will appear here.</p>`;
  } catch (e) { /* ignore */ }
}
$("#offload-history").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-off-hist]"); if (!b) return;
  const row = b.closest("[data-manifest]"), manifest = row.dataset.manifest, act = b.dataset.offHist;
  if (act === "scan") return startScan(row.dataset.folder);
  if (act !== "undo") return offloadAction(act, manifest);
  if (row.dataset.busy) return;  // already undoing: a second click must not start another
  row.dataset.busy = "1";
  const btns = [...row.querySelectorAll("button")];
  btns.forEach((x) => (x.disabled = true));
  let w;
  try { w = await api("undo_offload", { manifest }); } catch (err) { delete row.dataset.busy; btns.forEach((x) => (x.disabled = false)); return toast(err.message, true); }
  if (!w.needs_confirmation || !(await confirmModal("Undo this offload?", esc(w.message), "Undo offload", true))) {
    delete row.dataset.busy; btns.forEach((x) => (x.disabled = false));
    return w.needs_confirmation ? undefined : toast(w.message, !w.ok);
  }
  // Every copy is re-checked against its checksum before it's removed, which takes a while for a
  // big card (seconds on an SSD, minutes on a hard drive), so say what's happening.
  b.innerHTML = `<span class="spin" aria-hidden="true"></span>Undoing…`;
  row.setAttribute("aria-busy", "true");
  row.querySelector(".grow").insertAdjacentHTML("beforeend", `<br><span class="muted" role="status">Checking each copy is unchanged before removing it. On a hard drive this can take a few minutes.</span>`);
  let u;
  try { u = await api("undo_offload", { manifest, confirm: true }); } catch (err) { renderOffloadHistory(); return toast(err.message, true); }
  if (!u.ok) { renderOffloadHistory(); return toast(u.message, true); }
  const extra = [...(u.problems || []), ...(u.kept?.length ? [`${plural(u.kept.length, "file")} left alone because ${noun(u.kept.length, "it", "they")} changed since the offload.`] : [])];
  toast([u.message, ...extra].join(" "), !u.ok, !!extra.length);
  renderOffloadHistory();
});

/* ------------------------------------------------------------------ review: facets */
const FACETS = [
  { key: "roll", label: "Roll", get: (c) => roll(c), mark: (v) => ({ "A-Roll": '<span class="dot a"></span>', "B-Roll": '<span class="dot b"></span>', Stills: icon("photo", "sm"), Audio: icon("audio", "sm") }[v] || "") },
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
    needsRollCheck(c) && "Check roll",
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

// The facets always shown; every other one waits behind "More filters"
const MAIN_FACETS = ["roll", "shoot"];
// What "Needs attention" stands for: the Flags values that mean clipdump isn't sure, or something looks wrong
const ATTENTION_FLAGS = ["Check roll", "Profile guessed", "Misfire", "Duplicate"];
const MORE_FILTERS = { open: null };
const attentionValues = () => {
  const have = new Set(); S.clips.forEach((c) => FACETS.find((f) => f.key === "flags").multi(c).forEach((v) => have.add(v)));
  return ATTENTION_FLAGS.filter((v) => have.has(v));
};

function renderFacets() {
  const attn = attentionValues();
  const flagSel = S.filters.flags || new Set();
  const attnCount = S.clips.filter((c) => passes(c, "flags") && FACETS.find((f) => f.key === "flags").multi(c).some((v) => attn.includes(v))).length;
  const attnOn = attn.length > 0 && attn.every((v) => flagSel.has(v));
  const attnHtml = attn.length ? `<div class="facet"><button class="fopt attn ${attnOn ? "on" : ""}" data-attn aria-pressed="${attnOn}" title="Clips worth a second look: ${attn.join(", ").toLowerCase()}"><span class="box"></span><span class="lbl">Needs attention</span><span class="cnt">${attnCount}</span></button></div>` : "";
  // Open on its own while a filter hidden inside it is in use, so an active filter is never out of sight
  const hiddenInUse = FACETS.some((f) => !MAIN_FACETS.includes(f.key) && [...(S.filters[f.key] || [])].some((v) => f.key !== "flags" || !ATTENTION_FLAGS.includes(v)));
  const moreOpen = MORE_FILTERS.open ?? hiddenInUse;
  const parts = FACETS.filter(facetOn).map((f) => ({ f, html: facetHtml(f) }));
  const main = parts.filter((p) => MAIN_FACETS.includes(p.f.key)).map((p) => p.html).join("");
  const rest = parts.filter((p) => !MAIN_FACETS.includes(p.f.key)).map((p) => p.html).join("");
  $("#facets").innerHTML = attnHtml + main
    + (rest.trim() ? `<button class="link facets-more" data-more-filters aria-expanded="${moreOpen}">${moreOpen ? "Fewer filters" : "More filters"}</button>${moreOpen ? rest : ""}` : "");
}

function facetHtml(f) {
    const counts = new Map();
    S.clips.forEach((c) => { if (passes(c, f.key)) facetVals(f, c).forEach((v) => counts.set(v, (counts.get(v) || 0) + 1)); });
    const all = new Set(); S.clips.forEach((c) => facetVals(f, c).forEach((v) => all.add(v)));
    if (!all.size) return "";
    const sel = S.filters[f.key] || new Set();
    // Flags has a quick "Excluded" chip in its heading, so excluded clips are one click away
    const quick = f.key === "flags" && all.has("Excluded")
      ? `<button class="qchip" data-quick="Excluded" aria-pressed="${sel.has("Excluded")}" title="Show only the excluded clips">Excluded<b>${counts.get("Excluded") || 0}</b></button>` : "";
    const vals = [...all].sort((a, b) => (counts.get(b) || 0) - (counts.get(a) || 0) || String(a).localeCompare(String(b)));
    return `<div class="facet"><div class="facet-h"><span>${f.label}</span><span class="facet-h-r">${quick}${sel.size ? `<button class="link" data-clear="${f.key}">Clear</button>` : ""}</span></div>
      ${vals.map((v) => `<button class="fopt ${sel.has(v) ? "on" : ""}" data-f="${f.key}" data-v="${esc(v)}"><span class="box"></span>
        ${f.mark ? f.mark(v) : ""}<span class="lbl">${esc(v)}</span><span class="cnt">${counts.get(v) || 0}</span></button>`).join("")}</div>`;
}
$("#facets").addEventListener("click", (e) => {
  if (e.target.closest("[data-more-filters]")) {
    const was = e.target.closest("[data-more-filters]").getAttribute("aria-expanded") === "true";
    MORE_FILTERS.open = !was;
    // Closing means "stop filtering by these", except the Needs attention flags, which have their own chip
    if (was) FACETS.forEach((f) => {
      if (MAIN_FACETS.includes(f.key)) return;
      const set = S.filters[f.key];
      if (!set) return;
      [...set].forEach((v) => { if (f.key !== "flags" || !ATTENTION_FLAGS.includes(v)) set.delete(v); });
    });
    return renderReview();
  }
  if (e.target.closest("[data-attn]")) {
    const attn = attentionValues(), set = S.filters.flags || (S.filters.flags = new Set());
    const on = attn.every((v) => set.has(v));
    attn.forEach((v) => (on ? set.delete(v) : set.add(v)));
    return renderReview();
  }
  const clr = e.target.closest("[data-clear]");
  if (clr) { delete S.filters[clr.dataset.clear]; return renderReview(); }
  const q = e.target.closest("[data-quick]");  // the quick "Excluded" chip: the same filter as Flags › Excluded
  const b = q ? { dataset: { f: "flags", v: q.dataset.quick } } : e.target.closest(".fopt"); if (!b) return;
  const set = S.filters[b.dataset.f] || (S.filters[b.dataset.f] = new Set());
  set.has(b.dataset.v) ? set.delete(b.dataset.v) : set.add(b.dataset.v);
  renderReview();
});
$("#search").addEventListener("input", (e) => { S.search = e.target.value.trim().toLowerCase(); renderReview(); });
// "Clear filters and search" in the empty grid: back to every clip
$("#grid").addEventListener("click", (e) => {
  if (!e.target.closest("[data-clear-all]")) return;
  S.filters = {}; S.search = ""; $("#search").value = "";
  renderReview();
});
$("#zoom").addEventListener("input", (e) => anchored(() => document.documentElement.style.setProperty("--card-w", e.target.value + "px")));

/* ------------------------------------------------------------------ review: grid */
function renderSummary() {
  const pills = [
    // A-Roll, B-Roll and vertical counts already sit next to each filter, so the toolbar keeps just the totals
    [S.clips.length, noun(S.clips.length, "file")], [S.sessions.length, noun(S.sessions.length, "shoot")],
  ];
  $("#summary").innerHTML = pills.map(([v, l]) => `<span class="pill"><b>${v}</b><span>${l}</span></span>`).join("");
}

function cardHtml(c) {
  const t = thumbUrl(c);
  const r = roll(c);
  const spec = c.media_type === "video" ? [c.resolution, c.fps_label, profile(c)].filter((x) => x && x !== "Unknown").join(" · ")
    : c.media_type === "photo" ? [c.resolution, c.profile].filter(Boolean).join(" · ") : `${c.ext.toUpperCase()} audio`;
  const badges = [];
  // Horizontal is the norm, so only vertical and square clips get an orientation chip
  // They all sit top-right, so the tick box keeps the top-left corner to itself.
  if (orientIcon(c.orientation) && c.orientation !== "Horizontal") badges.push(`<span class="badge">${icon(orientIcon(c.orientation), "sm")}${c.orientation === "Vertical" ? "9:16" : c.orientation === "Square" ? "1:1" : "16:9"}</span>`);
  if ((c.fps || 0) >= 48) badges.push(`<span class="badge slow" title="High frame rate">${icon("slowmo", "sm")}Slow-mo</span>`);
  if (c.misfire) badges.push(`<span class="badge warn" title="Shorter than 2 seconds">${icon("warn", "sm")}Misfire</span>`);
  if (needsRollCheck(c)) badges.push(`<span class="badge warn" title="${esc(rollCheckReason(c))}">${icon("warn", "sm")}Check roll</span>`);
  if (c.duplicate_of) badges.push(`<span class="badge dup" title="Identical file found elsewhere">${icon("dup", "sm")}Dup</span>`);
  const manual = c.roll_override ? '<span class="edited" title="Changed by you"></span>' : "";
  const rollCtl = c.media_type === "video"
    ? `<div class="roll-toggle" role="group" data-roll="${r}" data-key="card:${esc(c.id)}" aria-label="Roll for ${esc(c.name)}" title="${c.roll_override ? "Set by you" : `Auto: ${Math.round((c.speech_ratio || 0) * 100)}% speech`}">${manual ? "" : ""}
        <button data-roll="A-Roll" class="${r === "A-Roll" ? "on" : ""}" aria-pressed="${r === "A-Roll"}" aria-label="A-Roll">A</button><button data-roll="B-Roll" class="${r === "B-Roll" ? "on" : ""}" aria-pressed="${r === "B-Roll"}" aria-label="B-Roll">B</button></div>`
    : `<span class="tag ${r}">${icon(r === "Stills" ? "photo" : "audio", "sm")}${r}</span>`;
  const ticked = S.selected.has(c.id);
  // The tick box (top-left of the picture) adds or removes this clip from the selection without
  // touching the others or the inspector. It's a real checkbox, so screen readers say "checked".
  const tickBox = `<label class="cbx card-cbx" title="Tick to add to the selection. Shift-click ticks a range.">
        <input type="checkbox" ${ticked ? "checked" : ""} aria-label="Select ${esc(c.name)}"><span class="box"></span></label>`;
  const active = S.active === c.id;
  return `<div class="card ${ticked ? "sel" : ""} ${active ? "active" : ""} ${c.excluded ? "excluded" : ""}" data-id="${c.id}"${active ? ' aria-current="true"' : ""}>
    <div class="thumb">${t ? `<img loading="lazy" src="${t}" alt="" onerror="this.classList.add('broken')">` : `<span class="ph">${icon(typeIcon(c))}</span>`}
      ${c.strip ? `<div class="skim"></div><div class="skim-line"></div>` : ""}
      ${playable(c) ? `<span class="play-badge" title="Play in the inspector (Space)">${icon("play", "sm")}</span>` : ""}
      <div class="badges">${badges.join("")}</div>${c.duration ? `<span class="dur">${fmtDur(c.duration)}</span>` : ""}
      ${autotagOn() && contentTag(c) ? `<span class="ctag ${tagIsSuggested(c) ? "" : "set"}" title="${esc(tagTitle(c))}">${esc(contentTag(c))}</span>` : ""}
      ${tickBox}</div>
    <div class="card-b"><div class="card-name" title="${esc(c.name)}">${manual}${esc(c.name)}</div>
      <div class="card-sub">${esc(spec)}</div>
      <div class="card-row"><span class="cam">${esc(c.camera || "")} · ${fmtTime(c.created)}</span>${rollCtl}</div></div></div>`;
}

function renderGrid() {
  const vis = visibleClips();
  if (!vis.length) {
    $("#grid").innerHTML = `<div class="empty"><p>No clips match these filters.</p><button class="btn sm" data-clear-all>Clear filters and search</button></div>`;
    return;
  }
  const groups = new Map();
  vis.forEach((c) => { if (!groups.has(c.session_id)) groups.set(c.session_id, []); groups.get(c.session_id).push(c); });
  $("#grid").innerHTML = S.sessions.filter((s) => groups.has(s.id)).map((s) => {
    const items = groups.get(s.id);
    return `<section class="shoot" data-sid="${s.id}">
      <div class="shoot-h">
        <span class="shoot-title-box"><span class="shoot-date">${esc(s.date)}</span>
          <input class="shoot-title" data-title-sid="${s.id}" value="${esc(s.title || "")}" placeholder="Name this shoot" spellcheck="false" autocomplete="off"
            aria-label="Title for the shoot on ${esc(s.date)}" title="${esc(shootTitleTip(s))}"></span>
        <span class="shoot-note${s.name_suffix ? "" : " hidden"}" data-shoot-note="${s.id}">${esc(suffixNote(s))}</span>
        <span class="shoot-loc">${icon("location", "sm")}<input value="${esc(s.location || "")}" placeholder="Add location" data-loc="${s.id}" spellcheck="false"></span>
        <span class="shoot-meta">${fmtTime(s.start)}–${fmtTime(s.end)} · ${items.length !== s.count ? `${items.length} of ${plural(s.count, "file")}` : plural(items.length, "file")}</span>
        <label class="cbx shoot-cbx" title="Tick or untick every clip you can see in this shoot">
          <input type="checkbox" data-selshoot="${s.id}" aria-label="Select all clips in ${esc(s.name)}"><span class="box"></span><span class="cbx-l">Select all</span></label>
      </div>
      <div class="cards">${items.map(cardHtml).join("")}</div></section>`;
  }).join("");
}

// Redraws the whole Review screen: only when the clips shown change (a scan, a filter or search,
// regrouping, turning auto-tagging on). Clicking a clip never comes here; it only updates classes
// and the inspector (renderSelection). Your place in the grid is kept (see anchored()).
function renderReview() {
  anchored(() => { renderSummary(); renderFacets(); renderGrid(); renderSelection(); });
}

function refreshCards(ids) {
  ids.forEach((id) => {
    const el = $(`.card[data-id="${id}"]`);
    if (!el) return;
    const before = rollsBefore(el);
    const focused = el.contains(document.activeElement) ? document.activeElement.closest(".roll-toggle button")?.dataset.roll : null;
    el.outerHTML = cardHtml(S.byId.get(id));
    const card = $(`.card[data-id="${id}"]`);
    slideRolls(card, before);
    // Keep the keyboard on the A or B button you just pressed, rather than losing it with the old card
    if (focused) card?.querySelector(`.roll-toggle button[data-roll="${focused}"]`)?.focus({ preventScroll: true });
  });
  renderSummary(); renderFacets(); renderSelection();
}

// The A | B roll toggles redraw from scratch when a clip changes, so the sliding thumb would just
// jump. These two make it slide: note each toggle's roll before the redraw (by data-key, e.g.
// "card:<id>"), then start the new thumb where the old one was and let the CSS move it across.
function rollsBefore(root) {
  const seen = new Map();
  root?.querySelectorAll(".roll-toggle[data-key]").forEach((t) => seen.set(t.dataset.key, t.dataset.roll));
  return seen;
}
function slideRolls(root, before) {
  if (!root || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  root.querySelectorAll(".roll-toggle[data-key]").forEach((t) => {
    const was = before.get(t.dataset.key);
    if (!was || was === t.dataset.roll || !["A-Roll", "B-Roll"].includes(was)) return;
    t.dataset.from = was;   // the CSS puts the thumb back on the old side, with no transition…
    void t.offsetWidth;     // …the browser draws it there…
    delete t.dataset.from;  // …then it slides to the new side
  });
}

/* selection */
// Greys a selection-bar button out (or back in) and sets the tooltip that says what it does, or why it can't.
// aria-disabled rather than disabled keeps it focusable, so keyboard and screen-reader users still find it.
function setBarButton(b, enabled, title) {
  b.setAttribute("aria-disabled", String(!enabled));
  b.title = title;
}

let lastAnnounced = 0;  // the count screen readers last heard, so they only hear it when it changes

// Which clips the bar, A, B, X and the number keys change: the ticked clips when there are any,
// otherwise the clip you're viewing. Ticked always wins, so a batch is never changed by halves
// and the clip you happen to be previewing is never swept into it by accident.
function targetIds() {
  if (S.selected.size) return [...S.selected];
  return S.active && S.byId.has(S.active) ? [S.active] : [];
}

// Updates everything that depends on the selection: the bar, the cards, the inspector and Continue.
// The bar is always shown. It lights up A-Roll or B-Roll when every clip it acts on has it, says
// "Mixed" when they differ, and greys out what doesn't apply with a tooltip saying why.
function renderSelection() {
  const n = S.selected.size;
  const sel = targetIds().map((id) => S.byId.get(id)).filter(Boolean);
  const t = sel.length;            // how many clips the bar acts on
  const single = !n && t === 1;    // nothing ticked, so it acts on the clip you're viewing
  const videos = sel.filter((c) => c.media_type === "video");
  const vis = visibleClips();
  const bar = $("#selbar");
  bar.classList.toggle("none", t === 0);
  bar.classList.toggle("single", single);
  $("#sel-n").textContent = n;
  $("#sel-word").textContent = single ? "Acting on this clip" : "selected";
  // Ticked clips and a different clip in the inspector: the ticked ones are what change, so say so
  const apart = n > 0 && !!S.active && !S.selected.has(S.active);
  $("#sel-note").classList.toggle("hidden", !apart);
  $("#sel-count").title = single ? "Nothing is ticked, so A, B, X and these buttons change the clip you're viewing"
    : apart ? "A, B, X and these buttons change the ticked clips, not the clip you're viewing" : "";
  const who = n ? `the selected ${noun(t, "clip")}` : "this clip";
  const whoVideo = n ? `the selected ${noun(videos.length, "video clip")}` : "this clip";

  // A-Roll / B-Roll
  const rolls = new Set(videos.map(roll));
  const mixed = rolls.size > 1;
  $$("#sel-roll .roll-btn").forEach((b) => {
    const r = b.dataset.bulk, key = r[0];
    const on = rolls.size === 1 && rolls.has(r);
    b.classList.toggle("on", on);   // not styled: these buttons are actions (see styles.css)
    if (!t) setBarButton(b, false, `Click or tick clips first, then set them to ${r} (shortcut ${key})`);
    else if (!videos.length) setBarButton(b, false, "A-Roll and B-Roll only apply to video clips");
    else setBarButton(b, true, `Set ${whoVideo} to ${r} (${key})`);
  });
  const counts = ["A-Roll", "B-Roll"].map((r) => `${videos.filter((c) => roll(c) === r).length} ${r}`).join(" · ");
  $("#sel-mixed").classList.toggle("hidden", !mixed);
  $("#sel-mixed").title = mixed ? `The selected clips have both: ${counts}` : "";
  $("#sel-roll").setAttribute("aria-label", mixed ? `Roll: mixed, ${counts}` : "Roll");

  // Colour profile (and Content, when auto-tagging is on): video clips only
  const profiles = new Set(videos.map(profile));
  $("#sel-profile").textContent = !videos.length ? "" : profiles.size > 1 ? "Mixed" : [...profiles][0] || "";
  const videoOnly = (b, what) => {
    if (!t) setBarButton(b, false, `Click or tick clips first, then change their ${what}`);
    else if (!videos.length) setBarButton(b, false, `${what[0].toUpperCase() + what.slice(1)} only applies to video clips`);
    else setBarButton(b, true, `Change the ${what} of ${whoVideo}`);
  };
  videoOnly($("#btn-bulk-profile"), "colour profile");
  $("#btn-bulk-content").classList.toggle("hidden", !autotagOn());
  videoOnly($("#btn-bulk-content"), "content tag");

  // Exclude / Include only do something when some of the selection isn't already that way
  const excluded = sel.filter((c) => c.excluded).length;
  const ex = $('#sel-row [data-bulk="exclude"]'), inc = $('#sel-row [data-bulk="include"]');
  if (!t) setBarButton(ex, false, "Click or tick clips first, then leave them out of Organise (shortcut X)");
  else if (excluded === t) setBarButton(ex, false, single ? "This clip is already excluded" : `The selected ${noun(t, "clip is", "clips are")} already excluded`);
  else setBarButton(ex, true, `Leave ${who} out of Organise (X)`);
  if (!t) setBarButton(inc, false, "Click or tick clips first, then bring excluded ones back into Organise");
  else if (!excluded) setBarButton(inc, false, single ? "This clip isn't excluded" : `None of the selected clips ${noun(t, "is", "are")} excluded`);
  else setBarButton(inc, true, single ? "Bring this clip back into Organise (⇧X)" : `Bring ${plural(excluded, "excluded clip")} back into Organise (⇧X)`);

  // Selecting tools
  const allVisibleSelected = vis.length > 0 && vis.every((c) => S.selected.has(c.id));
  const all = $('#sel-row [data-bulk="all"]');
  if (!vis.length) setBarButton(all, false, "No clips match the filters");
  else if (allVisibleSelected) setBarButton(all, false, "Every clip you can see is already selected");
  else setBarButton(all, true, "Select every clip you can see (⌘A)");
  setBarButton($('#sel-row [data-bulk="invert"]'), vis.length > 0,
    vis.length ? "Select the clips you haven't selected, and unselect the rest (⌘I)" : "No clips match the filters");
  setBarButton($('#sel-row [data-bulk="clear"]'), n > 0, n ? "Clear the selection (Esc)" : "Nothing is selected");
  const anyVideo = S.clips.some((c) => c.media_type === "video");
  setBarButton($("#btn-whole-shoot"), anyVideo, anyVideo ? "Set every video clip in one shoot to A-Roll or B-Roll" : "There are no video clips to set");

  // Screen readers hear the new count (only when it changes)
  if (n !== lastAnnounced) {
    $("#sel-live").textContent = n ? `${plural(n, "clip")} selected` + (mixed ? `, mixed: ${counts}` : "") : "Selection cleared";
    lastAnnounced = n;
  }

  renderSkipNote();
  // Select all excluded: only offered while some clips are excluded
  const exclTotal = S.clips.filter((c) => c.excluded).length;
  const selEx = $('#sel-row [data-bulk="excluded"]');
  selEx.classList.toggle("hidden", !exclTotal);
  setBarButton(selEx, true, `Select the ${plural(exclTotal, "excluded clip")}, so you can include them again`);

  renderContinue();
  renderTicks(vis);
  renderInspector();
  fitSelbar();
}

// Puts every tick box in step with the selection: each card's own box, each shoot's "Select all"
// box and the bar's box for every visible clip. The shoot and bar boxes have three states:
// empty (none), a dash (some) or ticked (all). Cards also mark the active clip (the one the
// inspector shows), which can be ticked or not.
function renderTicks(vis) {
  $("#grid").classList.toggle("ticking", S.selected.size > 0);  // once anything is ticked, every card shows its box
  $$(".card").forEach((el) => {
    const on = S.selected.has(el.dataset.id);
    el.classList.toggle("sel", on);
    const active = el.dataset.id === S.active;
    el.classList.toggle("active", active);
    if (active) el.setAttribute("aria-current", "true"); else el.removeAttribute("aria-current");
    el.querySelector(".card-cbx input").checked = on;
  });
  $$("[data-selshoot]").forEach((box) => setTriState(box, vis.filter((c) => c.session_id === box.dataset.selshoot)));
  setTriState($("#sel-master"), vis);
}

// Ticks a three-state box when all of these clips are selected, shows a dash when only some are.
// Screen readers hear "checked", "mixed" or "not checked".
function setTriState(box, clips) {
  const count = clips.filter((c) => S.selected.has(c.id)).length;
  box.checked = clips.length > 0 && count === clips.length;
  box.indeterminate = count > 0 && count < clips.length;
  box.disabled = !clips.length;
}

// A card's tick box: adds or removes just this clip, leaving the rest of the selection and the
// active clip alone. Shift ticks (or unticks) everything from the clip you last ticked to this one.
function tickClip(id, range) {
  const on = !S.selected.has(id);  // the new state of the box you clicked
  let ids = [id];
  if (range && S.anchor) {
    const order = visibleClips().map((c) => c.id);
    const [a, b] = [order.indexOf(S.anchor), order.indexOf(id)].sort((x, y) => x - y);
    if (a >= 0) ids = order.slice(a, b + 1);
  }
  ids.forEach((x) => (on ? S.selected.add(x) : S.selected.delete(x)));
  S.anchor = id;
  renderSelection();
}

// Makes this the active clip: the one the inspector and player show (a plain click, the arrow
// keys, the play badge, the larger preview). The ticked clips stay exactly as they were. Whatever
// was playing stops, because the inspector loads the new clip into the player.
function setActive(id) {
  if (!S.byId.has(id)) return;
  S.active = id; S.anchor = id;
  anchored(renderSelection);
  // Screen readers hear which clip is now showing, and how it relates to the ticked clips
  const n = S.selected.size;
  $("#sel-live").textContent = `Viewing ${S.byId.get(id).name}`
    + (!n ? "" : S.selected.has(id) ? `, one of ${n} selected` : `, not one of the ${n} selected`);
}

// Closes the inspector (its close button, a click on empty space, the first Esc). The ticks stay.
function clearActive() {
  if (!S.active) return;
  anchored(() => { S.active = null; renderSelection(); });
}

// Keeps the bar tidy however narrow the window is. The hint can wrap onto two lines; beyond that
// it takes these steps in order until nothing is cut off:
//   no key hints (the tooltips still give them), a shorter hint, Whole shoot and Invert move into
//   a More menu, no hint, "3 excluded will be skipped" becomes "3 skipped", and then the other
//   buttons move into More too, lowest data-fold first.
// The hint stays as long as it can, because it's what tells new users the actions exist.
// A-Roll / B-Roll never move.
const FIT_STEPS = ["no-kbd", "short-hint", "fold", "fold", "no-hint", "short-skip"];
const SELMENU = { menu: null, trigger: null };  // the selection-bar menu that's open, and the button that opened it
function fitSelbar() {
  const bar = $("#selbar"), row = $("#sel-row"), more = $("#btn-sel-more"), hint = $("#sel-hint");
  if (!bar.offsetParent) return;  // Review isn't on screen, so there's nothing to measure
  // Fits = nothing sticks out of the row, and the hint (if shown) isn't cut off below its two lines
  const fits = () => row.scrollWidth <= row.clientWidth && hint.scrollHeight <= hint.clientHeight;
  const foldable = $$("#sel-row [data-fold]").filter((b) => !b.classList.contains("hidden") && !b.hasAttribute("data-minor"))
    .sort((a, b) => a.dataset.fold - b.dataset.fold);
  // Rarely used tools (Select all, Invert, Whole shoot…) always live in More, so the bar stays calm
  const minor = $$("#sel-row [data-minor]").filter((b) => !b.classList.contains("hidden"));
  // Start from everything showing, then give way one step at a time
  bar.classList.remove("no-kbd", "short-hint", "no-hint", "short-skip", "compact");
  foldable.forEach((b) => b.classList.remove("folded"));
  minor.forEach((b) => b.classList.add("folded"));
  more.classList.toggle("hidden", !minor.length);
  const foldNext = () => {
    const b = foldable.find((x) => !x.classList.contains("folded"));
    if (b) { more.classList.remove("hidden"); b.classList.add("folded"); }
    return !!b;
  };
  for (const step of FIT_STEPS) {
    if (fits()) break;
    if (step === "fold") foldNext(); else bar.classList.add(step);
  }
  while (!fits() && foldNext()) { /* keep folding until it fits or nothing is left */ }
  if (!fits()) bar.classList.add("compact");  // last resort: drop the word "selected" and tighten A-Roll / B-Roll
  if (SELMENU.trigger && SELMENU.trigger.offsetParent === null) closeSelMenu();  // its button just moved into More
}
new ResizeObserver(() => requestAnimationFrame(fitSelbar)).observe($("#selbar"));

// ⌘A and the bar's Select all: every clip you can currently see
function selectAll() {
  visibleClips().forEach((c) => S.selected.add(c.id));
  renderSelection();
}

// The bar's tick box: ticks every visible clip (like ⌘A), or unticks them all when they're all ticked
$("#sel-master").addEventListener("change", () => {
  const vis = visibleClips();
  if (vis.length && vis.every((c) => S.selected.has(c.id))) {
    vis.forEach((c) => S.selected.delete(c.id));
    renderSelection();
  } else selectAll();
});

// The scope: the clips ticked in Review, which are all Organise takes while any are ticked.
// null when nothing is ticked (then every included clip goes). It's sent with each preview and
// run; it never changes a clip's excluded flag, and the active (viewed) clip plays no part in it.
function scopeIds() {
  if (!S.selected.size) return null;
  return [...S.selected].filter((id) => S.byId.has(id));
}

// How many clips Organise will take, counted the same way build_plan() does: of the ticked clips
// (or every clip when none are ticked), those that aren't excluded, less duplicates when
// "Skip duplicates" is on. Misfires still go, into _Review when "Set aside misfires" is on.
function organiseCounts() {
  const total = S.clips.length;
  const scope = scopeIds();
  const pool = scope ? scope.map((id) => S.byId.get(id)) : S.clips;
  const excluded = pool.filter((c) => c.excluded).length;
  const dups = S.settings.skip_duplicates ? pool.filter((c) => !c.excluded && c.duplicate_of).length : 0;
  return { total, scoped: !!scope, ticked: pool.length, excluded, dups, going: pool.length - excluded - dups };
}

// "3 excluded and 2 duplicates": the clips Organise leaves out (of the ticked ones, while ticked)
function leftOutText({ excluded, dups }) {
  return [excluded && `${excluded} excluded`, dups && plural(dups, "duplicate")].filter(Boolean).join(" and ");
}

// The Continue button says what goes to Organise: "Continue with 65 of 71 clips", or with clips
// ticked "Continue with 68 selected". In a narrow window it shortens to "Continue · 68".
// Pressing it never changes which clips are excluded; it just opens Organise.
function renderContinue() {
  const k = organiseCounts();
  const { total, going } = k;
  const left = leftOutText(k);
  let long, short, label;
  if (!total) { long = short = label = "Continue"; }
  else if (k.scoped) {
    long = `Continue with ${going} selected`;
    short = `Continue · ${going}`;
    label = `Continue to Organise with the ${plural(going, "selected clip")}` + (left ? `. ${left} will be skipped.` : "");
  } else {
    long = going === total ? `Continue with ${plural(total, "clip")}` : `Continue with ${going} of ${plural(total, "clip")}`;
    short = going === total ? `Continue · ${total}` : `Continue · ${going} of ${total}`;
    label = `Continue to Organise with ${going} of ${plural(total, "clip")}` + (left ? `. Left out: ${left}.` : "");
  }
  $("#btn-to-organise-label").innerHTML = `<span class="long">${esc(long)}</span><span class="short">${esc(short)}</span>`;
  $("#btn-to-organise").setAttribute("aria-label", label);
  $("#btn-to-organise").title = label;
}

// In the selection bar, while ticked clips include some Organise would skip: "3 excluded will be
// skipped. Include them". Include them brings the ticked excluded clips back (with Undo).
function renderSkipNote() {
  const k = organiseCounts();
  const left = k.scoped ? leftOutText(k) : "";
  const skipped = k.excluded + k.dups;
  $("#sel-skip").classList.toggle("hidden", !left);
  $("#sel-skip").title = left ? `Of the ticked clips, ${left} won't be organised.` : "";
  $("#sel-skip-text").innerHTML = left ? `<span class="long">${esc(left)} will be skipped.</span><span class="short">${skipped} skipped.</span>` : "";
  $("#btn-include-them").classList.toggle("hidden", !(k.scoped && k.excluded));
}
$("#btn-include-them").addEventListener("click", () => {
  setExcluded((scopeIds() || []).filter((id) => S.byId.get(id).excluded), false);
});

// Select all excluded: selects every excluded clip in the scan, so Include brings them all back at once
function selectExcluded() {
  const ids = S.clips.filter((c) => c.excluded).map((c) => c.id);
  if (!ids.length) return;
  S.selected = new Set(ids);
  S.anchor = ids[0];
  renderSelection();
  const visible = new Set(visibleClips().map((c) => c.id));
  const hidden = ids.filter((id) => !visible.has(id)).length;
  if (hidden) toast(`Selected ${plural(ids.length, "excluded clip")}. ${hidden} of them ${noun(hidden, "is", "are")} hidden by your filters or search.`);
}

// Every clip you can currently see becomes selected, and the ones that were selected aren't any more
function invertSelection() {
  const flipped = visibleClips().map((c) => c.id).filter((id) => !S.selected.has(id));
  S.selected = new Set(flipped);
  S.anchor = flipped[0] || null;
  renderSelection();
}

// Unticks every clip. The active clip (and the inspector) stay.
function clearSelection() {
  S.selected.clear();
  renderSelection();
}

// Listens on the scroll area rather than #grid, so the space below the last shoot counts too
$("#grid-scroll").addEventListener("click", async (e) => {
  const card = e.target.closest(".card");
  if (!card) {
    // A plain click on empty space (not a shoot header, input or button) closes the inspector.
    // The ticks stay: clearing those is Esc again, or the bar's Clear.
    const onSomething = e.target.closest(".shoot-h, input, select, textarea, button");
    if (!onSomething && !e.shiftKey && !e.metaKey && !e.ctrlKey) clearActive();
    return;
  }
  const id = card.dataset.id;
  // The tick box: add or remove just this clip (Shift: a range). The checkbox has already
  // flipped itself; renderSelection() then sets every box from S.selected.
  if (e.target.closest(".card-cbx")) return tickClip(id, e.shiftKey);
  // The play badge on a card: make it the active clip and play it in the inspector
  if (e.target.closest(".play-badge")) { setActive(id); return togglePlay(); }
  const rb = e.target.closest(".roll-toggle button");
  if (rb) {
    const ids = S.selected.has(id) && S.selected.size > 1 ? [...S.selected] : [id];
    return setRoll(ids, rb.dataset.roll);
  }
  // Shift-click ticks a range (from the clip you last clicked or ticked), ⌘-click ticks or unticks
  // one clip. Neither changes the active clip. A plain click only makes the clip active: it
  // never ticks it, so the ticks you've built up stay as they are.
  const order = visibleClips().map((c) => c.id);
  if (e.shiftKey && S.anchor) {
    const [a, b] = [order.indexOf(S.anchor), order.indexOf(id)].sort((x, y) => x - y);
    if (!(e.metaKey || e.ctrlKey)) S.selected.clear();
    order.slice(a, b + 1).forEach((x) => S.selected.add(x));
  } else if (e.metaKey || e.ctrlKey) {
    S.selected.has(id) ? S.selected.delete(id) : S.selected.add(id); S.anchor = id;
  } else return setActive(id);
  renderSelection();
});
$("#grid").addEventListener("dblclick", (e) => {
  const card = e.target.closest(".card");
  if (card && !e.target.closest(".roll-toggle, .card-cbx, .play-badge")) openBig(card.dataset.id);
});

$("#grid").addEventListener("change", async (e) => {
  // A shoot's "Select all" box: ticks every clip you can see in that shoot, or unticks them all
  // when they're all ticked already. Like the card boxes, it leaves the active clip alone.
  const shootBox = e.target.closest("[data-selshoot]");
  if (shootBox) {
    const ids = visibleClips().filter((c) => c.session_id === shootBox.dataset.selshoot).map((c) => c.id);
    const all = ids.every((id) => S.selected.has(id));
    ids.forEach((id) => (all ? S.selected.delete(id) : S.selected.add(id)));
    return renderSelection();
  }
  // The shoot's location (its title is saved as you type: see "shoot titles" below)
  const l = e.target.closest("[data-loc]");
  if (!l) return;
  let r;
  try { r = await api("update_session", { id: l.dataset.loc, location: l.value }); }
  catch (err) { return toast(err.message, true); }
  if (!r) return toast("That shoot isn't in the current scan any more. Scan the folder again.", true);
  applySessions(r.sessions);
  l.value = r.session.location || "";
});

/* shoot titles */
// A shoot's folder name is its date (from its first clip, never typed) plus an optional title:
// "2026-11-07 Cars & Coffee". With no title it's the automatic "2026-11-07 Shoot". The engine
// builds the final name (Scanner._name_sessions); the title box is on each shoot's header in
// Review and in Organise › Shoots, and both save to the same shoot as you type.
const suffixNote = (s) => (s.name_suffix ? `Folder ends in “ ${s.name_suffix}”: same name as an earlier shoot` : "");
const shootTitleTip = (s) => `Folder: ${s.name}. The date comes from the clips; type a title to name the shoot.`;

// New shoot data from the engine: every shoot, since one change can add or remove another's " 2".
// Updates the Review headers and Organise › Shoots in place (never the box you're typing in),
// keeps a Shoot filter pointing at a renamed shoot, and refreshes the folder preview.
function applySessions(list) {
  const renamed = new Map();
  list.forEach((n) => {
    const s = S.sessById.get(n.id); if (!s) return;
    if (s.name !== n.name) renamed.set(s.name, n.name);
    Object.assign(s, n);
  });
  const f = S.filters.shoot;
  if (f) renamed.forEach((to, from) => { if (f.delete(from)) f.add(to); });
  S.sessions.forEach((s) => {
    $$(`[data-title-sid="${s.id}"]`).forEach((inp) => {
      if (inp !== document.activeElement) inp.value = s.title || "";
      if (inp.classList.contains("shoot-title")) inp.title = shootTitleTip(s);
    });
    $$(`[data-shoot-note="${s.id}"]`).forEach((el) => { el.textContent = suffixNote(s); el.classList.toggle("hidden", !s.name_suffix); });
  });
  if (renamed.size) renderFacets();
  if (S.view === "organise") { renderShootRows(); schedulePreview(); }
}

// Saves a title a moment after you stop typing, so the folder preview follows along
const titleTimers = new Map();
async function saveTitle(inp) {
  clearTimeout(titleTimers.get(inp));
  titleTimers.delete(inp);
  let r;
  try { r = await api("update_session", { id: inp.dataset.titleSid, title: inp.value }); }
  catch (err) { toast(err.message, true); return null; }
  if (!r) { toast("That shoot isn't in the current scan any more. Scan the folder again.", true); return null; }
  applySessions(r.sessions);
  const row = inp.closest(".shoot-row");
  if (row) setRowNote(row, r.note, r.session);
  return r;
}
document.addEventListener("input", (e) => {
  const inp = e.target.closest("[data-title-sid]"); if (!inp) return;
  clearTimeout(titleTimers.get(inp));
  titleTimers.set(inp, setTimeout(() => saveTitle(inp), 250));
});
// Leaving the box (or Return): save now, show the title as it was saved, and say if it had to change
document.addEventListener("change", async (e) => {
  const inp = e.target.closest("[data-title-sid]"); if (!inp) return;
  const r = await saveTitle(inp); if (!r) return;
  inp.value = r.session.title || "";
  if (r.note) toast(r.note, false, true);
});
document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("[data-title-sid]")) e.target.blur(); });
$("#grid").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("input")) e.target.blur(); });

// A change to one clip has no Undo toast, so a failure (the engine stopped, say) is reported here
const reportFailure = (e) => toast(e.message, true);

async function updateClips(ids, changes) {
  ids = ids.filter((id) => S.byId.has(id));
  if (!ids.length) return;
  const r = await api("update_clips", { ids, changes });
  if (r && typeof r === "object") {
    // A typed colour profile comes back tidied (see clean_profile_name), and joins the "Yours" list
    if ("profile_override" in changes) changes = { ...changes, profile_override: r.profile_override ?? null };
    if (r.profiles) { PROFILE_GROUPS = r.profiles; renderProfileMenu(); }
  }
  ids.forEach((id) => Object.assign(S.byId.get(id), changes));
  refreshCards(ids);
}

// "Other…" in a profile picker: type the name of a profile clipdump doesn't list (a new camera's
// log, say). It's saved like any other choice and offered under "Yours" from then on.
function askCustomProfile(ids) {
  const n = ids.length;
  return promptModal("Other colour profile", `Type the profile name your camera uses, for example <i>H-Log 2</i>. It's used in folder names and the CSVs; characters a folder name can't hold, like / and :, are left out.`,
    "", n > 1 ? `Set ${plural(n, "clip")}` : "Set profile", async (value) => {
      if (!value.trim()) return "Type a name, or press Cancel.";
      const apply = () => updateClips(ids, { profile_override: value });
      try { n < 2 ? await apply() : await undoable(ids, "profile_override", `Set ${plural(n, "clip")} to ${value.trim()}`, apply); }
      catch (e) { return e.message; }
      if (S.active) renderInspector();  // the inspector's picker now shows the new name
      return null;
    }, { placeholder: "e.g. H-Log 2", maxlength: 40 });
}
// Changes to 2 or more clips at once show a toast with Undo. Undo puts `field` back to exactly what
// each clip had before, so a clip that was following the auto-detected value goes back to following it.
// change() makes the change; message is the toast, e.g. "Set 12 clips to B-Roll".
async function undoable(ids, field, message, change) {
  const current = (c) => (field === "excluded" ? !!c.excluded : c[field] ?? null);
  const before = ids.map((id) => [id, current(S.byId.get(id))]);
  try { await change(); } catch (e) { return toast(e.message, true); }
  toast(message, false, false, { label: "Undo", run: async () => {
    const groups = new Map();  // one update_clips call per old value
    before.forEach(([id, v]) => groups.set(v, [...(groups.get(v) || []), id]));
    try { await Promise.all([...groups].map(([v, list]) => updateClips(list, { [field]: v }))); } catch (e) { return toast(e.message, true); }
    toast(`Put ${plural(before.length, "clip")} back as ${noun(before.length, "it was", "they were")}`);
  } });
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
  const apply = () => Promise.all([toAuto.length && updateClips(toAuto, { tag_override: null }),
    ...[...groups].map(([v, list]) => updateClips(list, { tag_override: v }))]);
  if (ids.length < 2) return apply().catch(reportFailure);
  const what = tag === null ? "their suggested content tag" : tag === "" ? NO_TAG : tag;
  return undoable(ids, "tag_override", `Set ${plural(ids.length, "clip")} to ${what}`, apply);
}
function renderContentMenu() {
  // Keys 1-9 cover the first nine tags; any after that are in the menu only.
  const key = (i) => (i < 9 ? `<span class="muted"> · ${i + 1}</span>` : "");
  const item = (t, i) => `<button role="menuitem" data-t="${esc(t)}">${esc(t)}${key(i)}</button>`;
  $("#menu-content").innerHTML = `<div class="menu-h">People</div>` + CONTENT_TAGS.slice(0, PEOPLE_TAGS.length).map(item).join("")
    + `<div class="menu-h">Scene</div>` + CONTENT_TAGS.slice(PEOPLE_TAGS.length).map((t, i) => item(t, i + PEOPLE_TAGS.length)).join("")
    + `<div class="menu-sep"></div><button role="menuitem" data-t="">${NO_TAG}<span class="muted"> · 0</span></button><button role="menuitem" data-t="auto">Back to suggestion</button>`;
  $("#content-keys").innerHTML = CONTENT_TAGS.slice(0, 9).map((t, i) => `<span><kbd>${i + 1}</kbd></span><span>Content: ${esc(t)}</span>`).join("")
    + `<span><kbd>0</kbd></span><span>Content: no tag</span>`;
}

// message (optional): the toast to show. Changes to 2 or more clips always get a toast with Undo.
function setRoll(ids, r, message) {
  ids = ids.filter((id) => S.byId.get(id).media_type === "video");
  if (!ids.length) return;
  // Setting it back to what the detector said clears the manual override. Not when the detector
  // asked for a check, though: then picking the same roll is you confirming it, so it's kept as yours.
  const per = ids.map((id) => { const c = S.byId.get(id); return [id, c.roll_auto === r && !c.roll_needs_check ? null : r]; });
  const toAuto = per.filter(([, v]) => v === null).map(([id]) => id);
  const toManual = per.filter(([, v]) => v !== null).map(([id]) => id);
  const apply = () => Promise.all([
    toAuto.length && updateClips(toAuto, { roll_override: null }),
    toManual.length && updateClips(toManual, { roll_override: r }),
  ]);
  if (ids.length < 2 && !message) return apply().catch(reportFailure);
  return undoable(ids, "roll_override", message || `Set ${plural(ids.length, "clip")} to ${r}`, apply);
}

// Exclude (on = true) or include clips. Only the clips that actually change are touched.
function setExcluded(ids, on) {
  ids = ids.filter((id) => !!S.byId.get(id)?.excluded !== on);
  if (!ids.length) return;
  const apply = () => updateClips(ids, { excluded: on });
  if (ids.length < 2) return apply().catch(reportFailure);
  return undoable(ids, "excluded", `${on ? "Excluded" : "Included"} ${plural(ids.length, "clip")}`, apply);
}

// Every video clip in one shoot, including any the filters are hiding, from the bar's Whole shoot menu
function setShootRoll(sid, r) {
  const s = S.sessById.get(sid); if (!s) return;
  const ids = S.clips.filter((c) => c.session_id === sid && c.media_type === "video").map((c) => c.id);
  return setRoll(ids, r, `Set ${plural(ids.length, "clip")} in “${s.name}” to ${r}`);
}

/* selection bar */
function runBulk(a) {
  const ids = targetIds();
  if (a === "A-Roll" || a === "B-Roll") return setRoll(ids, a);
  if (a === "exclude") return setExcluded(ids, true);
  if (a === "include") return setExcluded(ids, false);
  if (a === "excluded") return selectExcluded();
  if (a === "all") return selectAll();
  if (a === "invert") return invertSelection();
  if (a === "clear") return clearSelection();
}

function renderProfileMenu() {
  $("#menu-profile").innerHTML = Object.entries(PROFILE_GROUPS).map(([g, list]) =>
    `<div class="menu-h">${esc(g)}</div>` + list.map((p) => `<button role="menuitem" data-p="${esc(p)}">${esc(p)}</button>`).join("")).join("")
    + `<div class="menu-sep"></div><button role="menuitem" data-pother="1">Other…</button><button role="menuitem" data-p="">Reset to auto-detected</button>`;
}

// One row per shoot: its name, how many video clips it has, and A / B buttons.
// The button that's lit shows the roll every clip in that shoot already has.
function renderShootMenu() {
  const rows = S.sessions.map((s) => {
    const vids = S.clips.filter((c) => c.session_id === s.id && c.media_type === "video");
    if (!vids.length) return "";
    const btn = (r) => `<button role="menuitem" data-sid="${esc(s.id)}" data-roll="${r}" class="${vids.every((c) => roll(c) === r) ? "on" : ""}"
      title="Set all ${plural(vids.length, "video clip")} in this shoot to ${r}" aria-label="${esc(s.name)}: set ${plural(vids.length, "clip")} to ${r}">${r[0]}</button>`;
    return `<div class="shoot-opt"><span class="nm" title="${esc(s.name)}">${esc(s.name)}</span>
      <span class="cnt">${vids.length}</span><span class="ab">${btn("A-Roll")}${btn("B-Roll")}</span></div>`;
  }).join("");
  $("#menu-shoot").innerHTML = `<div class="menu-h">Set a whole shoot</div>` + rows;
}

// The More menu repeats whichever bar buttons fitSelbar() had to fold away, in bar order
let moreItems = [];
function renderMoreMenu() {
  moreItems = $$("#sel-row [data-fold].folded");
  $("#menu-more").innerHTML = moreItems.map((b, i) =>
    `<button role="menuitem" data-proxy="${i}" aria-disabled="${b.getAttribute("aria-disabled") === "true"}" title="${esc(b.title)}">${esc(b.dataset.label)}</button>`).join("");
}

// Opens a bar menu upwards, lined up with the button that opened it (but kept inside the bar),
// and moves the keyboard to its first item
function openSelMenu(menu, trigger) {
  closeSelMenu();
  if (menu.id === "menu-shoot") renderShootMenu();
  if (menu.id === "menu-more") renderMoreMenu();
  menu.classList.remove("hidden");
  const bar = $("#selbar").getBoundingClientRect(), b = trigger.getBoundingClientRect();
  menu.style.left = Math.max(0, Math.min(b.left - bar.left, bar.width - menu.offsetWidth)) + "px";
  SELMENU.menu = menu; SELMENU.trigger = trigger;
  trigger.setAttribute("aria-expanded", "true");
  menu.querySelector("button")?.focus();
}
function closeSelMenu(focusTrigger = false) {
  if (!SELMENU.menu) return;
  const trigger = SELMENU.trigger;
  SELMENU.menu.classList.add("hidden");
  trigger.setAttribute("aria-expanded", "false");
  SELMENU.menu = SELMENU.trigger = null;
  if (focusTrigger && trigger.offsetParent !== null) trigger.focus();
}
// Up / Down move through the open menu's items, wrapping round at the ends
function moveInSelMenu(dir) {
  const items = $$("button", SELMENU.menu);
  const at = items.indexOf(document.activeElement);
  items[(at + dir + items.length) % items.length]?.focus();
}

// One click handler for the whole bar, including its menus
$("#selbar").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  e.stopPropagation();  // so the page's "click elsewhere closes the menu" doesn't see it
  if (b.getAttribute("aria-disabled") === "true") return;
  if (b.dataset.menu) {
    const menu = $("#" + b.dataset.menu);
    return SELMENU.menu === menu ? closeSelMenu() : openSelMenu(menu, b);
  }
  if (b.dataset.proxy != null) {  // an item in More
    const real = moreItems[+b.dataset.proxy]; if (!real) return;
    if (real.dataset.menu) return openSelMenu($("#" + real.dataset.menu), $("#btn-sel-more"));
    closeSelMenu();
    return runBulk(real.dataset.bulk);
  }
  if (b.dataset.pother) {  // Colour profile menu › Other…
    const ids = targetIds().filter((id) => S.byId.get(id).media_type === "video");
    closeSelMenu(true);
    return askCustomProfile(ids);
  }
  if (b.dataset.p != null) {  // Colour profile menu
    const ids = targetIds().filter((id) => S.byId.get(id).media_type === "video");
    const p = b.dataset.p || null;
    closeSelMenu(true);
    const apply = () => updateClips(ids, { profile_override: p });
    if (ids.length < 2) return apply().catch(reportFailure);
    return undoable(ids, "profile_override", p ? `Set ${plural(ids.length, "clip")} to ${p}` : `Reset ${plural(ids.length, "clip")} to the detected colour profile`, apply);
  }
  if (b.dataset.t != null) {  // Content menu
    closeSelMenu(true);
    return setContent(targetIds(), b.dataset.t === "auto" ? null : b.dataset.t);
  }
  if (b.dataset.sid) {  // Whole shoot menu
    closeSelMenu(true);
    return setShootRoll(b.dataset.sid, b.dataset.roll);
  }
  if (b.dataset.bulk) runBulk(b.dataset.bulk);
});
document.addEventListener("click", (e) => { if (SELMENU.menu && !SELMENU.menu.contains(e.target)) closeSelMenu(); });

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
    <div class="note">${c.tag_override != null ? "Set by you" : why}</div></div>`;
}

// Lets a long name wrap at its natural joins instead of mid-word: <wbr> marks a spot where the
// line may break, after "_" / "-" / "/" and before the "." of an extension.
const breakable = (s) => esc(s).replace(/([_\-/])/g, "$1<wbr>").replace(/\./g, "<wbr>.");

/* The inspector is a permanent column on the right, so the grid keeps its width when you click a
   clip (a changing width would reflow the cards and move the one you clicked). With no clip
   active it shows a short empty state. It can be collapsed to a slim strip (the toggle in its
   header, the strip's button, or I) for more room for the clips; that choice is the
   inspector_collapsed setting.
   In a small window (S.insNarrow: the clips would get less than GRID_ROOM with the column open)
   it's automatic instead: it opens when a clip becomes active and folds back to the strip when
   you close it. The toggle still works there, for as long as the window stays that small.
   While collapsed, the active clip stays loaded in the hidden inspector, so Space and Enter can
   open it in the larger preview. */
const GRID_ROOM = 480;  // px the clips need beside an open inspector: two cards at the standard size
S.insNarrow = false;
S.insNarrowOpen = null;  // small window only: true / false after you toggle, null = automatic

function insCollapsed() {
  if (S.settings.inspector_collapsed) return true;
  if (!S.insNarrow) return false;
  return S.insNarrowOpen != null ? !S.insNarrowOpen : !S.active;
}

// The toggle in the inspector's header, the strip's button and the I key
function toggleInspector() {
  const expand = insCollapsed();
  const hadFocus = !!document.activeElement?.closest("[data-ins-toggle]");
  if (expand && S.settings.inspector_collapsed) saveInspectorCollapsed(false);
  if (S.insNarrow) S.insNarrowOpen = expand;  // only for this small window; the setting stays as it was
  else if (!expand) saveInspectorCollapsed(true);
  if (!expand) { stopShuttle(); video.pause(); }  // nothing plays where you can't see it
  anchored(renderInspector);
  if (hadFocus) $(expand ? "#ins-main [data-ins-toggle]" : "#ins-strip [data-ins-toggle]")?.focus();
  $("#sel-live").textContent = expand ? "Inspector shown" : "Inspector collapsed";
}
function saveInspectorCollapsed(on) {
  S.settings.inspector_collapsed = on;
  api("save_settings", { settings: { inspector_collapsed: on } }).catch(() => {});
}
document.addEventListener("click", (e) => { if (e.target.closest("#inspector [data-ins-toggle]")) toggleInspector(); });

// Is the window too small for an open inspector beside the clips? Checked whenever Review's size changes.
function updateInsNarrow() {
  const body = $("#view-review .review-body").getBoundingClientRect().width;
  if (!body) return;  // Review isn't on screen
  const narrow = body - $("#view-review .facets").getBoundingClientRect().width - INS_MIN < GRID_ROOM;
  if (narrow === S.insNarrow) return;
  S.insNarrow = narrow;
  S.insNarrowOpen = null;  // a new window size starts automatic again
  renderInspector();
}

// The button that collapses the inspector, in its header (the strip has the one that opens it)
const insCollapseButton = () => `<button class="btn ghost icon-only sm" data-ins-toggle aria-controls="inspector" aria-expanded="true"
  aria-label="Collapse the inspector" title="Collapse the inspector (I)">${icon("panel", "sm")}</button>`;

// No clip active: a calm note saying what the column is for. Nothing is loaded in the player.
function renderInsEmpty() {
  const ins = $("#inspector");
  if (ins.contains(document.activeElement) && !document.activeElement.closest("[data-ins-toggle]")) document.activeElement.blur();
  if (PL.id) playerUnload();  // the clip that was showing stops
  if (ins.dataset.id === "empty") return;
  ins.dataset.id = "empty";
  $("#ins-main").innerHTML = `<div class="ins-body ins-empty">
    <div class="ins-top"><h4>Inspector</h4>${insCollapseButton()}</div>
    <div class="ins-empty-msg">
      <span class="ins-empty-icon">${icon("play")}</span>
      <p class="ins-empty-t">Select a clip to preview</p>
      <p class="hint">Click a clip to see it here. <kbd>Space</kbd> plays it, and <kbd>←</kbd> <kbd>→</kbd> move to the next one.</p>
    </div></div>`;
}

function renderInspector() {
  const ins = $("#inspector");
  const collapsed = insCollapsed();
  ins.classList.toggle("collapsed", collapsed);
  $("#ins-strip [data-ins-toggle]").setAttribute("aria-expanded", "false");
  placeInsResize();
  const c = S.active && S.byId.get(S.active); if (!c) return renderInsEmpty();
  const s = S.sessById.get(c.session_id) || {};
  const r = roll(c), sp = Math.round((c.speech_ratio || 0) * 100);
  const kv = [
    ["Captured", c.created?.replace("T", " ")], ["Shoot", s.name], ["Location", s.location ? s.location + (c.gps ? "" : s.gps ? " (from shoot)" : "") : "—"],
    ["Camera", c.camera], ["Resolution", c.width ? `${c.resolution} · ${c.width}×${c.height}` : c.resolution],
    ["Frame rate", c.fps ? `${c.fps_label} (${(+c.fps).toFixed(3).replace(/\.?0+$/, "")})` : null], ["Codec", [c.codec, c.bit_depth && c.bit_depth + "-bit", c.chroma].filter(Boolean).join(" · ")],
    ["Duration", c.duration ? fmtDur(c.duration) : null], ["Size", fmtBytes(c.size)],
  ].filter(([, v]) => v);
  // The player at the top is only rebuilt when a different clip is selected, so changing the roll
  // or profile of the clip that's playing doesn't interrupt it. Everything under it is redrawn.
  if (ins.dataset.id !== c.id || PL.id !== c.id) {
    $("#ins-main").innerHTML = `<div class="ins-body">
      <div class="ins-top"><h4 id="ins-title">Selected clip</h4>
        <span class="ins-top-r">${insCollapseButton()}<button class="btn ghost icon-only sm" id="ins-close">${icon("x", "sm")}</button></span></div>
      ${inspectorPlayerHtml(c)}
      <div id="ins-info"></div></div>`;
    ins.dataset.id = c.id;
    $("#ins-close").addEventListener("click", clearActive);  // the ticks stay
    bindInspectorPlayer();
    playerLoad(c.id);
  }
  // The title says how this clip relates to the ticked ones, since the bar acts on those
  const n = S.selected.size;
  $("#ins-title").textContent = !n ? "This clip" : S.selected.has(c.id) ? `1 of ${n} selected` : "Viewing (not selected)";
  $("#ins-close").title = n ? "Close this clip (Esc). Your ticked clips stay ticked" : "Close this clip (Esc)";
  $("#ins-close").setAttribute("aria-label", "Close this clip");
  const rollWas = rollsBefore($("#ins-info"));
  $("#ins-info").innerHTML = `
    <div class="ins-name" title="${esc(c.name)}">${breakable(c.name)}</div><div class="ins-path" title="${esc(c.folder)}">${breakable(c.folder)}</div>
    ${c.error ? `<p class="hint is-err">Couldn't fully read this file: ${esc(c.error)}</p>` : ""}
    ${c.media_type === "video" ? `
    <div class="ins-sec"><h4>Roll</h4>
      <div class="roll-toggle" id="ins-roll" role="group" data-roll="${r}" data-key="ins:${esc(c.id)}" aria-label="Roll"><button data-roll="A-Roll" class="${r === "A-Roll" ? "on" : ""}" aria-pressed="${r === "A-Roll"}">A-Roll</button><button data-roll="B-Roll" class="${r === "B-Roll" ? "on" : ""}" aria-pressed="${r === "B-Roll"}">B-Roll</button></div>
      <div class="meter"><div class="meter-fg" style="width:${sp}%"></div><div class="meter-th" style="left:30%" title="A-Roll threshold"></div></div>
      <div class="muted small">${sp}% sustained speech · ${c.roll_override ? "set by you" : "auto-detected"}</div>
      ${needsRollCheck(c) ? `<div class="note is-warn">${icon("warn", "sm")} ${esc(rollCheckReason(c))}. Pick A-Roll or B-Roll to confirm.</div>` : ""}
      ${!c.roll_override && c.roll_note === "ambient" ? `<div class="muted small">Lots of speech, but it sounds like background noise</div>` : ""}</div>
    <div class="ins-sec"><h4>Colour profile</h4>
      <select class="select" id="ins-profile"><option value="">Auto (${esc(c.profile)})</option>
        ${Object.entries(PROFILE_GROUPS).map(([g, list]) => `<optgroup label="${esc(g)}">${list.map((p) =>
          `<option value="${esc(p)}" ${c.profile_override === p ? "selected" : ""}>${esc(p)}</option>`).join("")}</optgroup>`).join("")}
        <option value="__other__">Other…</option></select>
      <div class="note">${c.profile_override ? "Set by you" : esc(PROFILE_SOURCE[c.profile_source] || "")}</div></div>` : ""}
    ${c.media_type === "video" && autotagOn() ? inspectorContent(c) : ""}
    <div class="ins-sec"><h4>Details</h4><dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>
    <div class="ins-actions">
      <button class="btn sm" id="ins-reveal">${icon("folder", "sm")}Show in Finder</button>
      <button class="btn sm" id="ins-open">${icon("open", "sm")}Open in default app</button>
      <button class="btn sm" id="ins-exclude">${icon("exclude", "sm")}${c.excluded ? "Include" : "Exclude"}</button>
    </div>`;
  slideRolls($("#ins-info"), rollWas);
  renderPlayerInfo();
  $("#ins-open").addEventListener("click", () => openExternally(c.id));
  $("#ins-roll")?.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setRoll([c.id], b.dataset.roll); });
  $("#ins-profile")?.addEventListener("change", (e) => {
    if (e.target.value !== "__other__") return updateClips([c.id], { profile_override: e.target.value || null }).catch(reportFailure);
    e.target.value = c.profile_override || "";  // put the picker back until a name is typed
    askCustomProfile([c.id]);
  });
  $("#ins-content")?.addEventListener("change", (e) => setContent([c.id], e.target.value === "auto" ? null : e.target.value));
  $("#ins-reveal").addEventListener("click", () => revealPath(c.path));
  $("#ins-exclude").addEventListener("click", () => updateClips([c.id], { excluded: !c.excluded }).catch(reportFailure));
}

/* inspector width */
// The inspector's left edge can be dragged to make it wider (a bigger player) or narrower. The width
// is remembered in the inspector_width setting. Until you drag it, the inspector keeps its standard
// size (320px, or 280px in a smaller window). Double-click the edge, or press Return on it, to go back.
const INS_MIN = 280, INS_MAX = 560;  // the same limits as INSPECTOR_WIDTH_RANGE in server.py
const GRID_MIN = 320;                // never squeeze the clips narrower than about one card
const insResize = $("#ins-resize");
let insSaveTimer = null;

// The widest the inspector can be in this window: up to INS_MAX, as long as the clips keep GRID_MIN
function insMaxNow() {
  const body = $("#view-review .review-body").getBoundingClientRect().width;
  if (!body) return INS_MAX;  // Review isn't on screen, so there's nothing to measure yet
  const facets = $("#view-review .facets").getBoundingClientRect().width;
  return Math.max(INS_MIN, Math.min(INS_MAX, body - facets - GRID_MIN));
}

// Puts the saved width on the page, or takes it off for the standard size. In a window too small
// for the saved width the inspector just shows less; the saved number stays, so it comes back.
function applyInspectorWidth() {
  const px = S.settings.inspector_width;
  if (px == null) $("#view-review").style.removeProperty("--ins-w-user");
  else $("#view-review").style.setProperty("--ins-w-user", `${Math.round(Math.min(insMaxNow(), Math.max(INS_MIN, px)))}px`);
  placeInsResize();
}

// Keeps the handle over the inspector's left edge, and only shows it while the inspector is open
function placeInsResize() {
  const ins = $("#inspector");
  const open = !ins.classList.contains("collapsed") && ins.offsetWidth > 0;
  insResize.classList.toggle("hidden", !open);
  if (!open) return;
  insResize.style.left = `${ins.offsetLeft - insResize.offsetWidth / 2}px`;
  insResize.setAttribute("aria-valuenow", String(ins.offsetWidth));
  insResize.setAttribute("aria-valuemin", String(INS_MIN));
  insResize.setAttribute("aria-valuemax", String(Math.round(insMaxNow())));
}

// A new width (null = the standard size): shown at once, saved a moment later so dragging or
// holding an arrow key doesn't write the settings file on every step
function setInspectorWidth(px) {
  S.settings.inspector_width = px == null ? null : Math.round(px);
  applyInspectorWidth();
  clearTimeout(insSaveTimer);
  insSaveTimer = setTimeout(() => api("save_settings", { settings: { inspector_width: S.settings.inspector_width } }).catch(() => {}), 400);
}

insResize.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  insResize.setPointerCapture(e.pointerId);
  const body = $("#view-review .review-body");
  const right = body.getBoundingClientRect().right;  // the inspector's right edge doesn't move
  body.classList.add("resizing");
  insResize.classList.add("dragging");
  const move = (ev) => {
    setInspectorWidth(Math.max(INS_MIN, Math.min(insMaxNow(), right - ev.clientX)));
  };
  const end = () => {
    insResize.removeEventListener("pointermove", move);
    insResize.removeEventListener("pointerup", end);
    insResize.removeEventListener("pointercancel", end);
    body.classList.remove("resizing");
    insResize.classList.remove("dragging");
  };
  insResize.addEventListener("pointermove", move);
  insResize.addEventListener("pointerup", end);
  insResize.addEventListener("pointercancel", end);
});
insResize.addEventListener("dblclick", () => setInspectorWidth(null));
// ← makes it wider (the edge moves left), → narrower; Shift for bigger steps. Return: standard size.
// These keys stop here, so ← → don't also move to another clip.
insResize.addEventListener("keydown", (e) => {
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    e.preventDefault(); e.stopPropagation();
    const step = (e.shiftKey ? 64 : 16) * (e.key === "ArrowLeft" ? 1 : -1);
    // Step from the width it's heading for, not the one on screen, which is still sliding after the last key
    const from = S.settings.inspector_width ?? $("#inspector").offsetWidth;
    setInspectorWidth(Math.max(INS_MIN, Math.min(insMaxNow(), from + step)));
  } else if (e.key === "Enter") {
    e.preventDefault(); e.stopPropagation();
    setInspectorWidth(null);
  }
});
new ResizeObserver(() => placeInsResize()).observe($("#inspector"));
new ResizeObserver(() => { applyInspectorWidth(); updateInsNarrow(); }).observe($("#view-review .review-body"));

/* keeping your place in the grid */
// WebKit (the engine in the Mac app) has no CSS scroll anchoring, so when the grid's layout changes
// (the inspector collapsing or opening, the thumbnail slider, a window resize, a filter, a regroup)
// the cards reflow and the one you were looking at would slide away. clipdump keeps it still itself:
//   ANCHOR.last is the card to hold still and how far it was from the top of the scroll area.
//   It's the active clip's card while that's on screen, otherwise the first card you can see.
//   It's taken again whenever you scroll, and kept while the layout changes.
//   anchored(change) takes it fresh, makes a change that's done at once (a redraw), and puts the
//   card back in the same frame, before anything is painted, so nothing flickers.
//   Changes that take a while (the inspector sliding, a window being resized, the selection bar
//   growing) are caught by ResizeObservers on the scroll area and the grid, which put it back
//   on every frame of the change.
//   If the card can't go back to the same place (near the top or bottom of the list), the active
//   clip is at least kept fully in view (scrollIntoView, block "nearest").
const gridScroll = $("#grid-scroll");
// ours: the scroll position clipdump itself just set. activeOffset: where the active clip's card
// last was, so it can go back there if a filter hides it and then shows it again.
const ANCHOR = { last: null, ours: null, activeOffset: null };

const cardEl = (id) => gridScroll.querySelector(`.card[data-id="${CSS.escape(id)}"]`);

// The first card whose bottom edge is below the top of the scroll area. The cards are in reading
// order, so their bottoms only ever go down the list: a binary search finds it in a few steps,
// even with thousands of clips.
function firstVisibleCard(top) {
  const cards = gridScroll.querySelectorAll(".card");
  let lo = 0, hi = cards.length - 1, found = null;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (cards[mid].getBoundingClientRect().bottom > top) { found = cards[mid]; hi = mid - 1; } else lo = mid + 1;
  }
  return found;
}

function captureAnchor() {
  if (!gridScroll.clientHeight) return ANCHOR.last;  // Review isn't on screen: keep what we had
  const box = gridScroll.getBoundingClientRect();
  const act = S.active ? cardEl(S.active) : null;
  const r = act?.getBoundingClientRect();
  const actOnScreen = r && r.bottom > box.top && r.top < box.bottom;
  const el = actOnScreen ? act : firstVisibleCard(box.top);
  if (!el) return null;
  const offset = el.getBoundingClientRect().top - box.top;
  if (actOnScreen) ANCHOR.activeOffset = offset;
  return { id: el.dataset.id, offset, active: !!actOnScreen };
}

// The card to hold still once the anchor's own card has gone (a filter hid it): the next clip
// after it, in grid order, that's still shown. Clips are in grid order in S.clips (shoots are
// consecutive runs of time-sorted clips).
function nextShownCard(id) {
  const shown = new Set([...gridScroll.querySelectorAll(".card")].map((el) => el.dataset.id));
  const from = S.clips.findIndex((c) => c.id === id);
  if (from < 0) return null;
  for (let i = from; i < S.clips.length; i++) if (shown.has(S.clips[i].id)) return cardEl(S.clips[i].id);
  for (let i = from - 1; i >= 0; i--) if (shown.has(S.clips[i].id)) return cardEl(S.clips[i].id);
  return null;
}

function restoreAnchor(a) {
  if (!a || !gridScroll.clientHeight) return;
  let el = cardEl(a.id);
  if (!el) {  // a filter hid it: hold the next clip that's still shown in its place instead
    el = nextShownCard(a.id);
    if (!el) return;
    a = { id: el.dataset.id, offset: a.offset, active: false };
    ANCHOR.last = a;
  }
  const box = gridScroll.getBoundingClientRect();
  const drift = el.getBoundingClientRect().top - box.top - a.offset;
  if (Math.abs(drift) >= 1) gridScroll.scrollTop += drift;
  if (a.active) {
    const r = el.getBoundingClientRect();
    const header = el.closest(".shoot")?.querySelector(".shoot-h")?.offsetHeight || 0;  // sticks to the top, over the cards
    if (r.top < box.top + header - 1 || r.bottom > box.bottom + 1) revealCard(el);
  }
  ANCHOR.ours = gridScroll.scrollTop;
}

// Scrolls just enough to show the whole card (block "nearest"), below its shoot's sticky header.
// The header's height changes when it wraps onto two lines, so it's measured each time.
function revealCard(el) {
  if (!el) return;
  gridScroll.style.scrollPaddingTop = `${el.closest(".shoot")?.querySelector(".shoot-h")?.offsetHeight || 0}px`;
  el.scrollIntoView({ block: "nearest" });
}

function anchored(change) {
  ANCHOR.last = captureAnchor();
  const activeShown = !!(S.active && cardEl(S.active));
  change();
  // The active clip has just come back (a filter that hid it was cleared): put it back where it was
  if (!activeShown && S.active && cardEl(S.active) && ANCHOR.activeOffset != null) {
    ANCHOR.last = { id: S.active, offset: ANCHOR.activeOffset, active: true };
  }
  restoreAnchor(ANCHOR.last);
}

gridScroll.addEventListener("scroll", () => {
  if (gridScroll.scrollTop === ANCHOR.ours) return;  // our own correction, not you scrolling
  ANCHOR.ours = null;
  ANCHOR.last = captureAnchor();
}, { passive: true });
const keepPlace = new ResizeObserver(() => restoreAnchor(ANCHOR.last));
keepPlace.observe(gridScroll);
keepPlace.observe($("#grid"));

/* keyboard */
document.addEventListener("keydown", (e) => {
  if (S.view !== "review" || topLayer()) return;  // a dialog or the run overlay is open: leave its keys alone
  if (PL.big) return viewerKeyDown(e);  // the larger preview gets every key while it's open
  const k = e.key.toLowerCase();
  // While a selection-bar menu is open: Esc closes it, Up / Down move through it, other keys are left alone
  if (SELMENU.menu) {
    if (k === "escape") { e.preventDefault(); return closeSelMenu(true); }
    if (k === "arrowdown" || k === "arrowup") { e.preventDefault(); return moveInSelMenu(k === "arrowdown" ? 1 : -1); }
    return;
  }
  // Space or Enter on a focused button presses it (rather than opening the preview). On a focused
  // tick box, Space ticks it (the browser does that) instead of playing, and Enter does nothing.
  if ((k === " " || k === "enter") && e.target.matches("button, input[type=checkbox]")) return;
  // Esc while typing in a text field (search, shoot name, location): the first Esc just leaves
  // the field, and the next ones work as below. Leaving a shoot field saves it, like Enter.
  if (k === "escape" && e.target.matches("input:not([type=checkbox]), textarea")) { e.target.blur(); return; }
  // Esc steps back one thing at a time: first it closes the inspector (the active clip), then a
  // second Esc unticks everything. This includes Esc in a menu-style select like the colour profile.
  if (k === "escape") { e.preventDefault(); return S.active ? clearActive() : clearSelection(); }
  if (e.target.matches("input:not([type=checkbox]), select, textarea")) return;  // tick boxes still take A, B, X, ⌘A…
  const ids = targetIds();  // the ticked clips, or the clip you're viewing when nothing is ticked
  // The clip Space and Enter preview: the active one, or the only ticked clip when none is active
  const previewId = S.active || (S.selected.size === 1 ? [...S.selected][0] : null);
  if ((e.metaKey || e.ctrlKey) && k === "a") { e.preventDefault(); return selectAll(); }
  if ((e.metaKey || e.ctrlKey) && k === "i") { e.preventDefault(); return invertSelection(); }
  if ((e.metaKey || e.ctrlKey) && k === "z" && !e.shiftKey) { if (undoFromKeyboard()) e.preventDefault(); return; }
  if (e.metaKey || e.ctrlKey) return;
  if (k === "i" && !e.altKey) { e.preventDefault(); return toggleInspector(); }
  // Space plays or pauses the clip in the inspector; Enter opens the larger preview.
  // With the inspector collapsed there's nowhere to play it, so Space opens the larger preview too.
  if (k === " ") {
    e.preventDefault();  // never scroll the grid
    if (previewId && insCollapsed()) return openBig(previewId);
    if (previewId && previewId !== S.active) setActive(previewId);
    if (previewId) return togglePlay();
    if (S.selected.size) toast("Click a clip to play it.");
    return;
  }
  if (k === "enter" && previewId) { e.preventDefault(); return openBig(previewId); }
  if (k === "a" && ids.length) return setRoll(ids, "A-Roll");
  if (k === "b" && ids.length) return setRoll(ids, "B-Roll");
  // Shift-X includes the whole selection (only the excluded clips in it change).
  // X excludes the whole selection together (or the clip you're viewing when nothing is ticked).
  // Only when every one of them is already excluded
  // does it include them all again, so a mixed selection never ends up half and half.
  if (k === "x" && e.shiftKey && ids.length) return setExcluded(ids, false);
  if (k === "x" && ids.length) {
    const allExcluded = ids.every((id) => S.byId.get(id).excluded);
    return setExcluded(ids, !allExcluded);
  }
  // 1-9 pick a content tag (in CONTENT_TAGS order), 0 = no tag. Only while auto-tagging is on.
  if (autotagOn() && ids.length && /^[0-9]$/.test(k)) {
    const n = +k;
    if (n === 0) return setContent(ids, "");
    if (n <= CONTENT_TAGS.length) return setContent(ids, CONTENT_TAGS[n - 1]);
  }
  // J K L shuttle, , and . step a frame, M mutes: for the clip in the inspector
  if (S.active && !insCollapsed() && playerKey(e, k)) return;
  // ← → move the active clip through the clips you can see, without touching the ticks.
  // Shift-← → also ticks the clip you leave and the one you arrive at, to grow a run of ticks.
  if (k === "arrowright" || k === "arrowleft") {
    e.preventDefault();
    const order = visibleClips().map((c) => c.id);
    const from = S.active || S.anchor;
    const cur = from ? order.indexOf(from) : -1;
    const next = order[Math.max(0, Math.min(order.length - 1, cur + (k === "arrowright" ? 1 : -1)))];
    if (!next) return;
    if (e.shiftKey) { if (cur >= 0) S.selected.add(order[cur]); S.selected.add(next); }
    setActive(next);
    revealCard(cardEl(next));
  }
});

/* ------------------------------------------------------------------ player */
// One player for the whole app, so only one clip can ever play at a time. It shows the clip
// selected in Review: small in the inspector, or large in the preview overlay (double-click a card).
// The same <video> element (inside #pl-stage) simply moves between the two places.
//
// It plays the original file when this Mac can decode it. Otherwise it plays a 720p preview copy
// (a "proxy") that the engine makes with ffmpeg, kept in clipdump's own folder in Application
// Support, never next to the footage. Clips are fetched by id only: GET /media/<id>?t=<token>.
const PL = {
  id: null,           // clip loaded in the player (null = nothing selected)
  big: false,         // the large preview overlay is open
  started: false,     // a file has been loaded for this clip (the poster shows until then)
  fps: 25,
  source: null,       // "original" or "proxy"
  needsProxy: false,  // the engine says this format can't play directly
  making: null,       // id of the clip whose proxy we're waiting for, so leaving it can cancel it
  rate: 0,            // shuttle speed: 0 off, 1/2/4/8 forwards, -1/-2/-4/-8 backwards
  kHeld: false,       // K held down: J / L step a single frame
  ticket: 0,          // bumped whenever playback restarts, so stale async work can tell it's stale
  reverseTimer: null,
  watchdog: null,
  stallTimer: null,
  scrubbing: false,
  looping: false,
};
const video = $("#pl-video");
const stage = $("#pl-stage");
// The stage's own parts. Looked up inside the stage, because it's briefly out of the page while
// the inspector is rebuilt for a new clip.
const inStage = (sel) => stage.querySelector(sel);
const STRIP_FRAMES = 20;           // must match STRIP_FRAMES in clipsort/preview.py
const NO_FRAME_TIMEOUT_MS = 6000;  // no picture after this long = this Mac can't decode it
const STALL_CHECK_MS = 4000;       // stuck "loading" this long while playing = check the file is still there
const SHUTTLE_SPEEDS = [1, 2, 4, 8];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const mediaUrl = (id, proxy) => `/media/${id}?t=${encodeURIComponent(TOKEN)}${proxy ? "&proxy=1" : ""}`;
// Log footage looks flat and grey. The player shows it as it is (no colour transform), and says so.
// A name you typed yourself counts as log when it says so ("H-Log 2").
const isLog = (c) => c.media_type === "video" && ((PROFILE_GROUPS.Log || []).includes(profile(c)) || (!!c.profile_override && /log/i.test(c.profile_override)));
const playable = (c) => c && (c.media_type === "video" || c.media_type === "audio");

function timecode(seconds, fps) {
  const perSec = Math.round(fps);
  const frame = Math.max(0, Math.floor(seconds * fps + 1e-3));
  const s = Math.floor(frame / perSec);
  const two = (n) => String(n).padStart(2, "0");
  return `${two(Math.floor(s / 3600))}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}:${two(frame % perSec)}`;
}

// Volume and mute are remembered in settings, so the next clip (and the next launch) sounds the same.
function applyVolume() {
  video.volume = Math.min(1, Math.max(0, S.settings.player_volume ?? 1));
  video.muted = !!S.settings.player_muted;
}
let volumeSaveTimer;
function setVolume(volume, muted) {
  S.settings.player_volume = volume; S.settings.player_muted = muted;
  applyVolume();
  clearTimeout(volumeSaveTimer);
  volumeSaveTimer = setTimeout(() => api("save_settings", { settings: { player_volume: volume, player_muted: muted } }).catch(() => {}), 400);
}
function toggleMute() {
  const muted = !!S.settings.player_muted || (S.settings.player_volume ?? 1) === 0;
  setVolume(muted && !(S.settings.player_volume > 0) ? 1 : S.settings.player_volume ?? 1, !muted);
}

// The stage (picture, video and messages) always lives in the inspector. For the larger preview it
// isn't moved: it's pinned over the overlay's picture area instead (.pl-stage.big). Moving a <video>
// to another place in the page makes WebKit lose its position with some clips (HEVC 4:2:2 10-bit
// went back to 0:00 in testing), and that's the S1IIE's format.
function mountStage() {
  const slot = $("#ins-stage");
  if (slot && stage.parentElement !== slot) slot.append(stage);  // only ever before a clip is loaded
  stage.classList.toggle("big", PL.big);
  if (PL.big) placeBigStage();
  else for (const k of ["top", "left", "width", "height"]) stage.style[k] = "";
}
function placeBigStage() {
  if (!PL.big) return;
  const r = $("#vw-stage").getBoundingClientRect();
  Object.assign(stage.style, { top: `${r.top}px`, left: `${r.left}px`, width: `${r.width}px`, height: `${r.height}px` });
}
new ResizeObserver(placeBigStage).observe($("#vw-stage"));

// A new clip in the player: whatever was playing stops, and its poster (the thumbnail) shows.
function playerLoad(id) {
  stopPlayback();
  cancelMaking();
  const c = S.byId.get(id);
  PL.id = id; PL.started = false; PL.source = null; PL.needsProxy = false; PL.fps = c.fps || 25;
  stage.dataset.kind = c.media_type;
  const poster = inStage("#pl-poster");
  const t = thumbUrl(c);
  poster.onerror = null;
  if (PL.big && c.media_type === "photo") {
    // The full photo; if this browser can't draw it (some RAW files), fall back to the thumbnail
    poster.onerror = () => { poster.onerror = null; if (t) poster.src = t; else poster.removeAttribute("src"); };
    poster.src = mediaUrl(id);
  } else if (t) poster.src = t;
  else poster.removeAttribute("src");
  inStage("#pl-ph").innerHTML = t ? "" : icon(typeIcon(c));
  mountStage();
  renderPlayerInfo();
  updatePlayerUI();
  if (!PL.looping) { PL.looping = true; requestAnimationFrame(tickPlayer); }
}

// Leaving Review (or starting a new scan): stop, and close the overlay. The clip stays loaded.
function playerStop() {
  if (PL.big) closeBig(false);
  stopPlayback();
  cancelMaking();
  PL.started = false;
}
// Nothing (or several clips) selected: stop, and forget the clip.
function playerUnload() {
  playerStop();
  PL.id = null;
  $("#inspector").dataset.id = "";  // the next selection builds the inspector afresh
}

// The parts of the player that depend on the clip's details (they can change while it plays)
function renderPlayerInfo() {
  const c = S.byId.get(PL.id); if (!c) return;
  $$(".pl-lognote").forEach((el) => el.classList.toggle("hidden", !isLog(c)));
  if (PL.big) renderBigInfo(c);
}

async function playerStart(autoplay = true, at = 0) {
  const id = PL.id, c = S.byId.get(id);
  if (!playable(c)) return;
  stopPlayback();
  const ticket = PL.ticket;
  PL.started = true;
  let info;
  try { info = await api("preview_info", { id }); } catch (e) { return showError("Can't play this clip", e.message); }
  if (ticket !== PL.ticket) return;  // the user moved on while we were asking
  if (!info.ok) return showError("Can't play this clip", info.message);
  PL.needsProxy = info.needs_proxy;
  if (info.proxy.state === "ready") return playSource("proxy", at, autoplay);  // made earlier, plays even with the drive unplugged
  if (info.problem) return showProblem(info.problem);
  if (info.needs_proxy) return useProxy(`This format can't play directly, so ${APP_NAME} is making a small preview copy. It's kept for next time.`, at);
  playSource("original", at, autoplay);
}

function stopPlayback() {
  PL.ticket++;
  clearTimeout(PL.watchdog); clearTimeout(PL.stallTimer);
  stopShuttle();
  video.pause();
  if (video.getAttribute("src")) {
    video.removeAttribute("src");
    video.load();  // lets go of the file and the open HTTP request
  }
  hideWait();
}

// Stops making a proxy for a clip we've left (or when Cancel is pressed). The half-made copy is deleted.
function cancelMaking() {
  if (PL.making) api("cancel_proxy", { id: PL.making }).catch(() => {});
  PL.making = null;
}

function playSource(source, startAt = 0, autoplay = true) {
  const ticket = PL.ticket, id = PL.id;
  PL.source = source;
  renderSourceToggle();
  hideWait();
  applyVolume();
  video.src = mediaUrl(id, source === "proxy");
  if (startAt) video.addEventListener("loadedmetadata", () => { video.currentTime = startAt; }, { once: true });
  if (autoplay) video.play().catch(() => {});

  // Watchdog: if the original never shows a single frame, this Mac can't decode it -> use a proxy.
  if (source !== "original" || S.byId.get(id).media_type !== "video" || !autoplay) return;
  let frames = 0;
  if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(() => frames++);
  else video.addEventListener("loadeddata", () => frames++, { once: true });
  clearTimeout(PL.watchdog);
  PL.watchdog = setTimeout(() => {
    if (ticket === PL.ticket && frames === 0 && !video.paused) {
      useProxy(`This clip didn't play directly on this Mac, so ${APP_NAME} is making a small preview copy. It's kept for next time.`);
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
    if (ticket !== PL.ticket || touched || start === null) return;  // user seeked/paused/shuttled: no fair test
    const ratio = (video.currentTime - start.t) / ((performance.now() - start.wall) / 1000);
    if (ratio < MIN_REALTIME) {
      useProxy(`This clip is too heavy to play smoothly on this Mac, so ${APP_NAME} is making a 720p preview copy. It's kept for next time.`);
    }
  }, SMOOTH_CHECK_MS);
}

// The file went away or can't be read: say why in plain English, rather than spinning forever.
async function explainFailure(fallback) {
  const ticket = PL.ticket;
  let info = null;
  try { info = await api("preview_info", { id: PL.id }); } catch (e) { /* the message below will do */ }
  if (ticket !== PL.ticket) return true;
  if (info && !info.ok) { showError("Can't play this clip", info.message); return true; }
  if (info?.problem) { stopPlayback(); showProblem(info.problem); return true; }
  if (fallback) fallback();
  return false;
}

video.addEventListener("error", () => {
  if (!PL.id || !video.getAttribute("src")) return;
  const original = PL.source === "original" && S.byId.get(PL.id)?.media_type === "video";
  explainFailure(() => {
    if (original) useProxy(`This clip can't play directly on this Mac, so ${APP_NAME} is making a small preview copy. It's kept for next time.`);
    else showError("Can't play this clip", S.byId.get(PL.id)?.media_type === "audio"
      ? `This audio format can't play inside ${APP_NAME}. Open it in its default app instead.` : "The preview copy wouldn't play either.");
  });
});
// Stuck waiting for data while playing (e.g. the T7 was unplugged mid-clip): check the file.
const watchStall = () => {
  clearTimeout(PL.stallTimer);
  const ticket = PL.ticket;
  PL.stallTimer = setTimeout(() => { if (ticket === PL.ticket && !video.paused && video.readyState < 3) explainFailure(); }, STALL_CHECK_MS);
};
video.addEventListener("waiting", watchStall);
video.addEventListener("stalled", watchStall);
video.addEventListener("playing", () => clearTimeout(PL.stallTimer));

async function useProxy(why, at = video.currentTime || 0) {
  stopPlayback();
  const ticket = PL.ticket, id = PL.id;
  PL.source = "proxy"; PL.started = true;
  renderSourceToggle();
  showMaking(why, 0);
  let st;
  try {
    st = await api("make_proxy", { id });
    PL.making = st.state === "making" ? id : null;
    while (st.state === "making" && ticket === PL.ticket) {
      showMaking(why, st.progress);
      await sleep(400);
      st = await api("proxy_status", { id });
    }
  } catch (e) { st = { state: "error", message: e.message }; }
  if (ticket !== PL.ticket) return;  // cancelled, or another clip was chosen (that cancels it too)
  PL.making = null;
  if (st.state === "ready") playSource("proxy", at);
  else if (st.reason) showProblem(st);
  else showError("Can't preview this clip", st.message || "Couldn't make a preview copy of this clip.", st.detail);
}

/* What the stage shows instead of the picture: "Preparing preview…" with progress, or a problem. */
function showMaking(why, progress) {
  const pct = Math.round((progress || 0) * 100);
  stage.classList.add("waiting");
  inStage("#pl-wait").className = "pl-wait making";
  inStage("#pl-wait-title").textContent = "Preparing preview…";
  inStage("#pl-wait-pct").textContent = `${pct}%`;
  inStage("#pl-wait-bar").style.width = `${pct}%`;
  inStage("#pl-wait-why").textContent = why || "";
  inStage("#pl-wait-why").title = "";
}
function showProblem(problem) {
  const titles = { offline: "Drive not connected", missing: "File not found", unreadable: "Can't read this file" };
  showError(titles[problem.reason] || "Can't play this clip", problem.message, "", problem.reason);
}
function showError(title, text, detail = "", reason = "") {
  stage.classList.add("waiting");
  // The file isn't there: offer Try again (e.g. after plugging the drive back in) rather than opening it elsewhere
  inStage("#pl-wait").className = "pl-wait error" + (reason === "offline" || reason === "missing" ? " retry" : "");
  inStage("#pl-wait-title").textContent = title;
  inStage("#pl-wait-why").textContent = text || "";
  inStage("#pl-wait-why").title = detail || "";  // the technical reason, on hover
}
function hideWait() {
  stage.classList.remove("waiting");
  inStage("#pl-wait").className = "pl-wait hidden";
}

inStage("#pl-cancel").addEventListener("click", () => {
  cancelMaking();
  stopPlayback();
  PL.started = false;  // back to the poster; pressing play starts again
  updatePlayerUI();
});
inStage("#pl-retry").addEventListener("click", () => playerStart());
inStage("#pl-open").addEventListener("click", () => openExternally(PL.id));
// Clicking the picture plays or pauses (the big play badge does the same before the first play)
stage.addEventListener("click", (e) => {
  if (e.target.closest("#pl-wait")) return;
  togglePlay();
});
stage.addEventListener("dblclick", (e) => {
  if (e.target.closest("#pl-wait") || PL.big) return;
  openBig(PL.id);
});

function openExternally(id) {
  const c = S.byId.get(id); if (!c) return;
  api("open_file", { id: c.id }).then((ok) => { if (!ok) toast("That file isn't where it was when you scanned.", true); }).catch((e) => toast(e.message, true));
}

/* playback controls */
function togglePlay() {
  const c = S.byId.get(PL.id);
  if (!playable(c)) return;
  if (!PL.started) return playerStart(true);
  if (stage.classList.contains("waiting")) return;  // preparing a preview, or showing a problem
  stopShuttle();
  if (video.paused) video.play().catch(() => {}); else video.pause();
}

function stopShuttle() {
  PL.rate = 0;
  clearInterval(PL.reverseTimer);
  video.playbackRate = 1;
}

// J / L: each press in the same direction doubles the speed (1x, 2x, 4x, 8x).
function shuttle(dir) {
  if (!playable(S.byId.get(PL.id))) return;
  if (!PL.started) { if (dir > 0) playerStart(true); return; }
  const sameWay = Math.sign(PL.rate) === dir;
  const speed = sameWay ? SHUTTLE_SPEEDS[Math.min(SHUTTLE_SPEEDS.indexOf(Math.abs(PL.rate)) + 1, SHUTTLE_SPEEDS.length - 1)] : 1;
  clearInterval(PL.reverseTimer);
  PL.rate = speed * dir;
  if (dir > 0) {
    video.playbackRate = speed;
    video.play().catch(() => {});
  } else {
    // Browsers can't play backwards, so keep jumping back instead. Each jump covers the time
    // that has really passed, so the speed holds even when 4K seeks are slow.
    video.pause();
    let last = performance.now();
    PL.reverseTimer = setInterval(() => {
      if (video.seeking) return;  // wait for the last jump to land
      const now = performance.now();
      const t = video.currentTime - ((now - last) / 1000) * speed;
      last = now;
      video.currentTime = Math.max(0, t);
      if (t <= 0) stopShuttle();
    }, 100);
  }
}

// , and . step one frame back or forward (and pause). Before the first play, the first press loads the clip.
function stepFrame(dir) {
  if (!playable(S.byId.get(PL.id))) return;
  if (!PL.started) return playerStart(false);
  stopShuttle();
  video.pause();
  const frame = Math.floor(video.currentTime * PL.fps + 1e-3) + dir;
  const last = Math.floor((video.duration || 0) * PL.fps) - 1;
  // Aim for the middle of the frame so rounding can't land on its neighbour
  video.currentTime = (Math.max(0, Math.min(frame, last)) + 0.5) / PL.fps;
}

// Seeks from a scrub bar (0-1000)
function scrubTo(value) {
  const dur = video.duration || S.byId.get(PL.id)?.duration || 0;
  if (!PL.started) return playerStart(false, (value / 1000) * dur);  // first touch loads the clip there
  PL.scrubbing = true;
  stopShuttle();
  video.currentTime = (value / 1000) * dur;
}

// Keeps the times, scrub bars, play buttons and mute buttons in step with the video: every frame
// while the player is on screen (smooth playhead), and on the video's own events as well.
function tickPlayer() {
  if (!PL.id) { PL.looping = false; return; }
  updatePlayerUI();
  requestAnimationFrame(tickPlayer);
}
for (const ev of ["timeupdate", "play", "pause", "seeked", "loadeddata", "volumechange", "emptied"]) video.addEventListener(ev, () => updatePlayerUI());
function updatePlayerUI() {
  if (!PL.id) return;
  const c = S.byId.get(PL.id);
  const dur = video.duration || c?.duration || 0;
  const now = PL.started ? video.currentTime : 0;
  const playing = PL.started && (!video.paused || PL.rate < 0);
  stage.classList.toggle("started", PL.started);
  stage.classList.toggle("has-frame", PL.started && video.readyState >= 2 && c?.media_type === "video");
  const value = dur ? Math.round((now / dur) * 1000) : 0;
  if (!PL.scrubbing) $$(".pl-scrub").forEach((r) => { if (+r.value !== value) r.value = value; });
  $$(".pl-play use").forEach((u) => { const h = playing ? "#i-pause" : "#i-play"; if (u.getAttribute("href") !== h) u.setAttribute("href", h); });
  $$(".pl-play").forEach((b) => b.setAttribute("aria-label", playing ? "Pause" : "Play"));
  const muted = !!S.settings.player_muted || (S.settings.player_volume ?? 1) === 0;
  $$(".pl-mute use").forEach((u) => { const h = muted ? "#i-mute" : "#i-sound"; if (u.getAttribute("href") !== h) u.setAttribute("href", h); });
  $$(".pl-mute").forEach((b) => { b.setAttribute("aria-pressed", String(muted)); b.title = muted ? "Sound off. Turn it on (M)" : "Sound on. Mute (M)"; });
  const ipTime = $("#ip-time");
  if (ipTime) ipTime.textContent = `${fmtClock(now)} / ${fmtClock(dur)}`;
  if (PL.big) {
    $("#vw-tc").textContent = timecode(now, PL.fps);
    $("#vw-rate").textContent = PL.rate && PL.rate !== 1 ? `${PL.rate < 0 ? "−" : ""}${Math.abs(PL.rate)}×` : "";
    const vol = $("#vw-volume"); if (document.activeElement !== vol) vol.value = Math.round((S.settings.player_muted ? 0 : S.settings.player_volume ?? 1) * 100);
  }
}
// 0:07 or 12:34 (or 1:02:03 for very long clips), for the inspector's "current / total"
function fmtClock(s) {
  s = Math.max(0, Math.floor(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, two = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
}

document.addEventListener("keyup", (e) => { if (e.key.toLowerCase() === "k") PL.kHeld = false; });

/* the inspector's player */
// The HTML for the player at the top of the inspector. Photos only get the picture.
function inspectorPlayerHtml(c) {
  const controls = playable(c) ? `
    <input type="range" class="pl-scrub" id="ip-scrub" min="0" max="1000" step="1" value="0" aria-label="Playhead">
    <div class="pl-row">
      <button class="pl-btn pl-play" id="ip-play" title="Play / pause (Space)" aria-label="Play">${icon("play")}</button>
      <span class="mono pl-time" id="ip-time">0:00 / ${fmtClock(c.duration)}</span>
      <span class="sp"></span>
      <button class="pl-btn pl-mute" id="ip-mute" aria-pressed="false">${icon("sound")}</button>
      <button class="pl-btn" id="ip-big" title="Larger preview (Enter, or double-click the card)" aria-label="Larger preview">${icon("expand")}</button>
    </div>` : `
    <div class="pl-row"><span class="sp"></span>
      <button class="pl-btn" id="ip-big" title="Larger preview (Enter, or double-click the card)" aria-label="Larger preview">${icon("expand")}</button></div>`;
  return `<div class="ins-player"><div class="ins-stage" id="ins-stage"></div>${controls}
    <p class="note pl-lognote hidden">Preview shows the original log image</p></div>`;
}
function bindInspectorPlayer() {
  $("#ip-play")?.addEventListener("click", togglePlay);
  $("#ip-mute")?.addEventListener("click", toggleMute);
  $("#ip-big").addEventListener("click", () => openBig(PL.id));
  $("#ip-scrub")?.addEventListener("input", (e) => scrubTo(e.target.value));
  $("#ip-scrub")?.addEventListener("change", () => { PL.scrubbing = false; });
}

/* the larger preview (Quick Look style) */
// Double-click a card, press Enter, or use the button under the inspector's player. Esc or Space closes it.
function openBig(id) {
  const c = S.byId.get(id); if (!c) return;
  if (PL.id !== id || S.active !== id) setActive(id);  // make it the active clip first (the ticks stay)
  const wasPlaying = PL.started && !video.paused;
  PL.big = true;
  $("#viewer").classList.remove("hidden");
  $("#viewer").dataset.kind = c.media_type;
  if (c.media_type === "photo") playerLoad(id);  // reloads the stage with the full photo
  mountStage();
  renderBigInfo(c);
  revealCard(cardEl(id));
  // Like Quick Look, it plays straight away
  if (playable(c) && !PL.started) playerStart(true);
  else if (playable(c) && !wasPlaying && !stage.classList.contains("waiting")) video.play().catch(() => {});
}

function closeBig(pause = true) {
  if (!PL.big) return;
  PL.big = false;
  if (pause) { stopShuttle(); video.pause(); }
  $("#viewer").classList.add("hidden");
  const c = S.byId.get(PL.id);
  if (c?.media_type === "photo") playerLoad(PL.id);  // back to the thumbnail
  mountStage();
}

function renderBigInfo(c) {
  $("#vw-name").textContent = c.name;
  $("#vw-name").title = c.name;
  $("#vw-spec").textContent = [c.resolution, c.fps_label, c.media_type === "video" ? profile(c) : null,
    [c.codec, c.bit_depth && c.bit_depth + "-bit", c.chroma].filter(Boolean).join(" "), c.camera]
    .filter((x) => x && x !== "Unknown").join(" · ");
  $("#vw-dur").textContent = c.duration ? timecode(c.duration, PL.fps) : "";
  $("#vw-marks").classList.toggle("hidden", false);
  $$("#vw-marks button").forEach((b) => {
    const m = b.dataset.mark;
    b.classList.toggle("on", m === "exclude" ? !!c.excluded : c.media_type === "video" && roll(c) === m);
    b.setAttribute("aria-pressed", String(b.classList.contains("on")));
    b.disabled = m !== "exclude" && c.media_type !== "video";
  });
  renderSourceToggle();
}

function renderSourceToggle() {
  const c = S.byId.get(PL.id);
  $$("#vw-src button").forEach((b) => {
    b.classList.toggle("on", b.dataset.src === PL.source);
    if (b.dataset.src === "original") b.disabled = PL.needsProxy;
  });
  $("#vw-src").classList.toggle("hidden", c?.media_type !== "video");
}

// ← → (and ↑ ↓) in the overlay: the previous or next clip you can see, which plays straight away
function nextClip(dir) {
  const order = visibleClips().map((c) => c.id);
  const next = order[order.indexOf(PL.id) + dir];
  if (!next) return;
  setActive(next);  // loads it into the player
  revealCard(cardEl(next));
  if (playable(S.byId.get(next))) playerStart(true);
}

async function markClip(key) {
  const c = S.byId.get(PL.id);
  if (key === "x") await updateClips([c.id], { excluded: !c.excluded }).catch(reportFailure);
  else if (c.media_type === "video") await setRoll([c.id], key === "a" ? "A-Roll" : "B-Roll");
  renderBigInfo(S.byId.get(PL.id));
}

// Keys shared by the inspector and the overlay. Returns true when the key was used.
function playerKey(e, k) {
  if (k === "k") { e.preventDefault(); PL.kHeld = true; stopShuttle(); video.pause(); return true; }
  if (k === "j" || k === "l") { e.preventDefault(); const dir = k === "l" ? 1 : -1; PL.kHeld && PL.started ? stepFrame(dir) : shuttle(dir); return true; }
  if (k === "," || k === ".") { e.preventDefault(); stepFrame(k === "." ? 1 : -1); return true; }
  if (k === "m") { e.preventDefault(); toggleMute(); return true; }
  return false;
}

function viewerKeyDown(e) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (e.target.matches("input[type=range]") && k.startsWith("arrow")) return;  // the volume slider uses its arrows
  if (k === "escape" || k === " ") { e.preventDefault(); return closeBig(); }
  if (playerKey(e, k)) return;
  if (k === "arrowleft" || k === "arrowup") { e.preventDefault(); return nextClip(-1); }
  if (k === "arrowright" || k === "arrowdown") { e.preventDefault(); return nextClip(1); }
  if (k === "a" || k === "b" || k === "x") { e.preventDefault(); if (!e.repeat) markClip(k); }
}

$("#vw-play").addEventListener("click", togglePlay);
$("#vw-mute").addEventListener("click", toggleMute);
$("#vw-volume").addEventListener("input", (e) => setVolume(e.target.value / 100, +e.target.value === 0));
$("#vw-close").addEventListener("click", () => closeBig());
$("#vw-finder").addEventListener("click", () => revealPath(S.byId.get(PL.id).path));
$("#vw-open").addEventListener("click", () => openExternally(PL.id));
$("#vw-marks").addEventListener("click", (e) => { const b = e.target.closest("[data-mark]"); if (b && !b.disabled) markClip({ "A-Roll": "a", "B-Roll": "b", exclude: "x" }[b.dataset.mark]); });
$("#vw-src").addEventListener("click", (e) => {
  const b = e.target.closest("[data-src]");
  if (!b || b.disabled || b.dataset.src === PL.source) return;
  if (b.dataset.src === "proxy") useProxy("Making a smaller copy that's quicker to scrub. It's kept for next time.");
  else { const at = video.currentTime; stopPlayback(); playSource("original", at); }
});
$("#vw-scrub").addEventListener("input", (e) => scrubTo(e.target.value));
$("#vw-scrub").addEventListener("change", () => { PL.scrubbing = false; });

/* A one-time tip the first time Review shows clips that can play */
function maybeShowPreviewHint() {
  if (S.settings.preview_hint_seen || !S.clips.some(playable)) return;
  S.settings.preview_hint_seen = true;
  api("save_settings", { settings: { preview_hint_seen: true } }).catch(() => {});
  toast("Hover to scrub · Space to play", false, false, { label: "Got it", run: () => {} });
}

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

// Continue goes to Organise with whatever is included. It never changes which clips are excluded:
// the selection is only for bulk actions, and exclusion is what decides what gets organised.
$("#btn-to-organise").addEventListener("click", () => show("organise"));

/* ------------------------------------------------------------------ organise */
// Client and Project come first but are skipped while their fields are empty (same list as server.py)
const DEFAULT_LEVELS = ["client", "project", "shoot", "roll", "orientation"];
const OPTIONS = ["skip_duplicates", "separate_misfires", "keep_proxies", "tag_filenames", "verify", "export_csv", "rename_files", "remember_destination"];
const JOB_FIELDS = ["client", "project", "job_ref"];  // the job fields a preset can show or hide
const JOB_FIELD_LABELS = { client: "Client", project: "Project", job_ref: "Reference" };
// Common file-name templates. "Camera name + specs" is the template version of the "Add specs to the camera's name" switch.
const NAME_PRESETS = [
  ["{client}_{project}_{date}_{original}", "Client, project, date, camera name"],
  ["{date}_{client}_{project}_{seq}", "Date, client, project, number"],
  ["{project}_{shoot}_{roll}_{seq}", "Project, shoot, A/B roll, number"],
  ["{original}_{resolution}_{fps}_{profile}", "Camera name + specs"],
  ["{original}", "Camera name only"],
];
// The job fields and naming choices sent with every preview, so typing updates it straight away
const JOB_KEYS = ["client", "project", "job_ref", "root_folder", "rename_files", "name_template", "seq_scope"];
const jobConfig = () => Object.fromEntries(JOB_KEYS.map((k) => [k, S.settings[k]]));
let previewTimer, jobSaveTimer, templateCaret = null;

const jobFieldShown = (k) => (S.settings.job_fields || JOB_FIELDS).includes(k);
function exampleFor(level) {
  if (level === "client" || level === "project") {
    if (!jobFieldShown(level)) return "field hidden, so skipped";
    return (S.settings[level] || "").trim() || "skipped while empty";
  }
  const c = S.clips.find((x) => x.media_type === "video") || S.clips[0];
  if (!c) return "";
  const s = S.sessById.get(c.session_id) || {};
  return { shoot: s.name, date: c.created?.slice(0, 10), month: c.created?.slice(0, 7), roll: roll(c), orientation: c.orientation, camera: c.camera,
    resolution: c.resolution, fps: c.fps_label, profile: profile(c), location: s.location || "Unknown location",
    type: { video: "Video", photo: "Photos", audio: "Audio" }[c.media_type], content: contentTag(c) || "Untagged" }[level] || "";
}

// The folder levels in use. The "Content" level only exists while auto-tagging is on.
const orgLevels = () => (S.settings.levels && S.settings.levels.length ? S.settings.levels : DEFAULT_LEVELS).filter((k) => k !== "content" || autotagOn());

function renderOrganise() {
  const st = S.settings;
  $("#dest-path").value = st.destination || "";
  const lv = orgLevels();
  $("#levels").innerHTML = lv.map((k, i) => `<div class="level" draggable="true" data-i="${i}" data-k="${k}">
      <span class="grip">${icon("grip", "sm")}</span><span class="depth">${i + 1}</span><span class="name">${esc(S.levelsMeta[k] || k)}</span>
      <span class="ex">${esc(exampleFor(k))}</span><button class="rm" data-rm="${i}" title="Remove">${icon("x", "sm")}</button></div>`).join("")
    || `<div class="hint">No levels — every file would land in one folder. Add one below.</div>`;
  $("#add-levels").innerHTML = Object.entries(S.levelsMeta).filter(([k]) => !lv.includes(k) && (k !== "content" || autotagOn()))
    .map(([k, l]) => `<button class="chip" data-add="${k}">+ ${esc(l)}</button>`).join("");
  $$("#seg-action button").forEach((b) => b.classList.toggle("on", b.dataset.action === (st.action || "copy")));
  OPTIONS.forEach((k) => ($("#opt-" + k).checked = !!st[k]));
  renderJob();
  renderShootRows();
  renderPresetBar();
  renderOrgSummary();
  renderSections();
  schedulePreview(0);
}

/* Organise › the six settings sections fold open and shut (an accordion). A closed section's header
   says what it's set to. Opening or closing one never changes a setting: the fields are only
   hidden, never rebuilt, so anything typed stays.
   Which sections are open:
   - ORG.open: the ones you left open, saved as the organise_open setting. On the very first visit
     (the setting is still None) that's Shoots and Folder structure.
   - ORG.auto: opened for you on this visit and not saved: What to do with files while Move is
     chosen, and Destination when it's missing or its drive can't be used. If you close one, it
     stays closed (its header still shows the warning). */
const SECTIONS = ["shoots", "folders", "job", "names", "destination", "action"];  // ORGANISE_SECTIONS in server.py, in screen order
const ORG = { open: null, auto: new Set(), destProblem: undefined, preview: null, previewKey: "" };

function orgOpenSet() {
  if (!ORG.open) {
    const saved = S.settings.organise_open;
    ORG.open = new Set(Array.isArray(saved) ? saved : ["shoots", "folders"]);
  }
  return ORG.open;
}

// Coming to Organise (from Review, say): Move and a missing destination open their sections
function arriveOrganise() {
  ORG.auto = new Set();
  if (S.settings.action === "move") ORG.auto.add("action");
  if (!(S.settings.destination || "").trim()) ORG.auto.add("destination");
  ORG.destProblem = undefined;  // so a drive problem found by the first preview opens Destination too
}

function renderSections() {
  const open = orgOpenSet();
  // Project and client only shows while the preset has job fields (General shoot has none);
  // otherwise a "+ Add project and client" line stands in for it
  const hasJob = JOB_FIELDS.some(jobFieldShown);
  $('.sec[data-sec="job"]').classList.toggle("hidden", !hasJob);
  $("#job-add-row").classList.toggle("hidden", hasJob);
  $$(".org-config .sec").forEach((sec) => {
    const on = open.has(sec.dataset.sec) || ORG.auto.has(sec.dataset.sec);
    sec.classList.toggle("open", on);
    sec.querySelector(".sec-btn").setAttribute("aria-expanded", String(on));
    sec.querySelector(".sec-body").inert = !on;  // a closed section's fields can't be tabbed into
  });
  renderMore();
  renderSummaries();
}

// "More options" (folders, job, file names, extras, presets) stays shut unless this setup already uses
// something from it: a project/client, renamed files, or a preset you changed
function renderMore() {
  if (ORG.more === undefined) {
    ORG.more = JOB_FIELDS.some(jobFieldShown) || !!S.settings.rename_files;
  }
  $(".org-config").classList.toggle("more", ORG.more);
  $("#org-more").setAttribute("aria-expanded", String(ORG.more));
}
$("#org-more").addEventListener("click", () => {
  ORG.more = !ORG.more;
  renderMore();
  // In a short window the new rows land below the fold, so bring them into view
  if (ORG.more) {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $(".org-more-row").scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
  }
});

function toggleSection(key, show = null) {
  const open = orgOpenSet();
  const wasOpen = open.has(key) || ORG.auto.has(key);
  ORG.auto.delete(key);
  if (show ?? !wasOpen) open.add(key); else open.delete(key);
  renderSections();
  // Saved on its own, without redrawing the screen or touching any other setting
  S.settings.organise_open = SECTIONS.filter((k) => open.has(k));
  api("save_settings", { settings: { organise_open: S.settings.organise_open } }).catch((e) => toast(e.message, true));
}
$(".org-config").addEventListener("click", (e) => {
  const b = e.target.closest(".sec-btn"); if (b) toggleSection(b.closest(".sec").dataset.sec);
});
// "+ Add project and client": shows those two fields for this job (the picker then reads "Custom"),
// opens the section and puts the cursor in Project
$("#btn-add-job").addEventListener("click", async () => {
  const on = new Set([...JOB_FIELDS.filter(jobFieldShown), "client", "project"]);
  await saveSettings({ job_fields: JOB_FIELDS.filter((k) => on.has(k)) });
  toggleSection("job", true);
  $("#job-project").focus();
});

// A path cut short in the middle: the start gives way first, so the last folder's name stays readable
function midPath(path) {
  const p = String(path).replace(/\/+$/, "") || "/";
  const cut = p.lastIndexOf("/") + 1;
  return `<span class="mid"><span class="mid-head">${esc(p.slice(0, cut))}</span><span class="mid-tail">${esc(p.slice(cut))}</span></span>`;
}

// The preview's example file, but only while the preview matches what's on screen now
// (between a change and the next preview, the old example would name the wrong rule)
const previewKey = () => JSON.stringify([jobConfig(), S.settings.tag_filenames, S.settings.destination, orgLevels(), scopeIds()]);
function currentExample() {
  const p = ORG.preview;
  return p && ORG.previewKey === previewKey() ? exampleFile(p) : null;
}

/* One line per section, shown while it's closed. Names come from the engine: shoot names are the
   scanner's, level names are organiser.LEVELS, and example file names come from build_plan()
   through the preview. Nothing here rebuilds a naming rule. */
function renderSummaries() {
  const st = S.settings;
  const set = (key, html, warn = false) => {
    const el = $("#sum-" + key);
    el.innerHTML = html.startsWith("<") ? html : `<span>${html}</span>`;  // plain text in a span, so it can end in "…"
    el.classList.toggle("is-warn", warn);
    el.title = el.textContent.trim();
  };
  const job = ["project", "client", "job_ref"].filter(jobFieldShown).map((k) => (st[k] || "").trim()).filter(Boolean);
  set("job", job.length ? esc(job.join(" · ")) : "Not set");

  const counts = shootCounts();
  const going = S.sessions.filter((s) => counts.get(s.id));
  set("shoots", going.length === 1 ? esc(going[0].name) : going.length ? plural(going.length, "shoot") : "No clips going");

  const dest = (st.destination || "").trim();
  if (!dest) set("destination", `${icon("warn", "sm")}<span>Choose a destination</span>`, true);
  else if (ORG.destProblem) set("destination", `${icon("warn", "sm")}<span>${esc(ORG.destProblem)}</span>`, true);
  else set("destination", midPath(dest));

  // The outer folder's real name comes from the engine (build_plan), so this never rebuilds the rule
  const rootEl = $("#root-example"), p = ORG.preview;
  const rootName = p && ORG.previewKey === previewKey() ? p.root_folder : "";
  rootEl.hidden = !(st.root_folder || "").trim();
  const fresh = p && ORG.previewKey === previewKey();   // out of date: say nothing rather than something wrong
  rootEl.textContent = rootName ? `Example: ${rootName}` : fresh ? "Empty so far: fill in Project and client to name it." : "";
  const folders = [...((st.root_folder || "").trim() ? ["One outer folder"] : []), ...orgLevels().map((k) => S.levelsMeta[k] || k)];
  set("folders", folders.length ? esc(folders.join(" › ")) : "Everything in one folder");

  // File names. The specs switch adds resolution, frame rate and profile (organiser.tagged_filename);
  // project and client are added only when the template really puts them in the names
  if (!st.rename_files) set("names", st.tag_filenames ? "Tagged: resolution, frame rate, profile" : "Keep original names");
  else {
    const ex = currentExample();
    const used = [["project", "project"], ["client", "client"], ["job", "job_ref"]]
      .filter(([tok, k]) => (st.name_template || "").includes(`{${tok}}`) && jobFieldShown(k) && (st[k] || "").trim())
      .map(([, k]) => st[k].trim());
    // "Renamed · Spring Launch · Acme" when the names carry the job, else the engine's example name
    set("names", ["Renamed", ...(used.length ? used : ex ? [ex.name] : [])].map(esc).join(" · "));
  }

  if (st.action === "move") set("action", `${icon("warn", "sm")}<span>Move · originals leave their folders</span>`, true);
  else set("action", "Copy · originals stay put");
}

// The line beside the Organise button: what will happen, or why it can't run yet
function setRunLine(html, warn = false) {
  const el = $("#run-line");
  el.innerHTML = html;
  el.classList.toggle("is-warn", warn);
  el.title = el.textContent.trim();
}

// A destination problem (missing, drive unplugged …) opens Destination when it first appears
function noteDestProblem(message) {
  if (message && !ORG.destProblem) ORG.auto.add("destination");
  ORG.destProblem = message || null;
  renderSections();
}

/* Organise › Shoots: every shoot with clips going, its date, a title box and how many clips go.
   The counts follow the same rule as the Continue button (organiseCounts): the ticked clips when
   any are ticked, less excluded clips and duplicates. */
function shootCounts() {
  const scope = scopeIds();
  const pool = scope ? scope.map((id) => S.byId.get(id)) : S.clips;
  const counts = new Map();
  pool.forEach((c) => {
    if (c.excluded || (S.settings.skip_duplicates && c.duplicate_of)) return;
    counts.set(c.session_id, (counts.get(c.session_id) || 0) + 1);
  });
  return counts;
}

function renderShootRows() {
  const box = $("#shoot-rows"); if (!box) return;
  const counts = shootCounts();
  const shown = S.sessions.filter((s) => counts.get(s.id));
  const idle = S.sessions.length - shown.length;
  const ids = shown.map((s) => s.id).join();
  // While you're typing in a row, only its numbers and notes change, so the cursor stays put
  if (box.dataset.ids === ids && box.contains(document.activeElement)) {
    shown.forEach((s) => { const row = box.querySelector(`[data-row="${s.id}"]`); if (row) row.querySelector(".sr-count").textContent = counts.get(s.id); });
    $("#shoots-idle").textContent = idleText(idle);
    return;
  }
  box.dataset.ids = ids;
  box.innerHTML = shown.map((s) => `<div class="shoot-row" data-row="${s.id}">
      <span class="sr-date">${esc(s.date)}</span>
      <input class="input sr-title" data-title-sid="${s.id}" value="${esc(s.title || "")}" placeholder="${esc(s.auto_name || "Shoot")}"
        spellcheck="false" autocomplete="off" aria-label="Title for the shoot on ${esc(s.date)}, ${plural(counts.get(s.id), "clip")}">
      <span class="sr-count" title="Clips going from this shoot">${counts.get(s.id)}</span>
      <button class="btn sm ghost sr-all" data-all-title="${s.id}" title="Use this title for all shoots">Use for all</button>
      <p class="sr-note" data-shoot-note="${s.id}">${esc(suffixNote(s))}</p>
    </div>`).join("") || `<p class="hint">No clips are going, so there are no shoots to name.</p>`;
  $("#shoots-idle").textContent = idleText(idle);
}
const idleText = (n) => (n ? `${plural(n, "other shoot")} ${noun(n, "has", "have")} no clips going, so ${noun(n, "isn't", "aren't")} listed.` : "");

// The note under a row: why the title changed as it was saved, or why the folder gets " 2"
function setRowNote(row, note, s) {
  const el = row.querySelector(".sr-note");
  el.textContent = [note, suffixNote(s)].filter(Boolean).join(" ");
}

// "Use for all": every shoot gets this title (dates stay, and shoots on one date get " 2", " 3").
// Asks first when other shoots have titles of their own; the message afterwards has Undo.
$("#shoot-rows").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-all-title]"); if (!b) return;
  const inp = b.closest(".shoot-row").querySelector("[data-title-sid]");
  const title = inp.value.trim();
  if (!title) return toast("Type a title in this row first.");
  const others = S.sessions.filter((s) => s.id !== b.dataset.allTitle && s.title && s.title !== title);
  if (others.length && !(await confirmModal(`Use “${title}” for all ${plural(S.sessions.length, "shoot")}?`,
    `${plural(others.length, "shoot")} already ${noun(others.length, "has", "have")} a different title, which will be replaced. `
    + "Each shoot keeps its own date, and shoots on the same date get “ 2”, “ 3” so their folders stay apart.", "Use for all"))) return;
  const before = S.sessions.map((s) => [s.id, s.title || ""]);
  let r;
  try { r = await api("set_all_titles", { title }); } catch (err) { return toast(err.message, true); }
  applySessions(r.sessions);
  toast(`Named ${plural(S.sessions.length, "shoot")} “${title}”` + (r.note ? `. ${r.note}` : ""), false, false, { label: "Undo", run: async () => {
    try { for (const [id, t] of before) await api("update_session", { id, title: t }); } catch (err) { return toast(err.message, true); }
    const res = await api("results"); applySessions(res.sessions);
    toast("Put the shoot titles back");
  } });
});

// "Organising 65 of 71 clips. 6 excluded" at the top of the screen (duplicates too, when there are any).
// Before there's a preview (no destination yet) it counts the clips itself, the same way
// build_plan() does; once the preview arrives it uses the preview's numbers, which match the run.
function renderOrgSummary(p = null) {
  let { total, scoped, excluded: exc, dups: dup, going } = organiseCounts();
  let other = 0;
  if (p) {
    const count = (r) => p.skipped.filter((s) => s.reason === r).length;
    going = p.count; exc = count("Excluded"); dup = count("Duplicate");
    other = p.skipped.length - exc - dup;  // e.g. "Path too long", already shown under the preview
  }
  const parts = [exc && `${exc} excluded`, dup && plural(dup, "duplicate"), other && `${other} other`].filter(Boolean);
  const box = $("#org-summary");
  box.classList.toggle("scoped", scoped);
  if (scoped) {
    // Only the ticked clips go: say so plainly, with the way back to every included clip
    box.innerHTML = `<span class="org-sum">Organising <b>${going}</b> selected ${noun(going, "clip")} of <b>${total}</b>.`
      + `${parts.length ? ` ${parts.join(", ")} skipped.` : ""}</span>`
      + `<button class="link" id="btn-use-all">Use all included clips instead</button>`;
    return;
  }
  box.innerHTML = `<span class="org-sum">Organising <b>${going}</b> of <b>${total}</b> ${noun(total, "clip")}.${parts.length ? " " + parts.join(", ") : ""}</span>`
    + (exc ? `<button class="link" id="btn-review-excluded">Review excluded</button>` : "");
}

// Use all included clips: unticks every clip, so Organise takes every included clip again.
// Unticking is the whole scope, so there's no hidden state left behind. The message has Undo.
function useAllIncluded() {
  const before = [...S.selected];
  S.selected.clear();
  renderSelection();
  renderOrganise();
  toast(`Organising every included clip. Unticked ${plural(before.length, "clip")}.`, false, false, { label: "Undo", run: () => {
    S.selected = new Set(before.filter((id) => S.byId.has(id)));
    renderSelection();
    if (S.view === "organise") renderOrganise();
  } });
}

// Back to Review, showing only the excluded clips, so they're easy to check or include again
$("#org-summary").addEventListener("click", (e) => {
  if (e.target.closest("#btn-use-all")) return useAllIncluded();
  if (!e.target.closest("#btn-review-excluded")) return;  // only offered with nothing ticked
  S.filters = { flags: new Set(["Excluded"]) };
  S.active = null;
  show("review");
  renderReview();
});

async function saveSettings(patch) {
  Object.assign(S.settings, patch);
  const send = { ...takeJobPending(), ...patch };  // include any job-field typing that's still waiting to be saved
  try { adoptSettings(await api("save_settings", { settings: send })); } catch (e) { toast(e.message, true); }
  renderOrganise();
}
function setLevels(lv) { saveSettings({ levels: lv }); }

/* Job fields and file naming. Text fields update the preview as you type and are saved a moment
   later, without redrawing the screen (that would move the cursor). */
function renderJob() {
  const st = S.settings;
  // Which job fields this preset shows. A hidden field isn't used (the engine treats it as empty).
  const shown = JOB_FIELDS.filter(jobFieldShown);
  // Shown: the field with a × to remove it. Hidden: a "+ Client" chip, like the folder levels.
  $$("#job-grid [data-job]").forEach((f) => f.classList.toggle("hidden", !shown.includes(f.dataset.job)));
  $("#job-grid").classList.toggle("hidden", !shown.length);
  // Client and Project share a row; if only one of them is shown, it takes the whole row
  const pair = ["client", "project"].filter((k) => shown.includes(k));
  $$('#job-grid [data-job="client"], #job-grid [data-job="project"]').forEach((f) => f.classList.toggle("wide", pair.length === 1));
  $("#add-job").innerHTML = JOB_FIELDS.filter((k) => !shown.includes(k))
    .map((k) => `<button class="chip" data-show="${k}">+ ${JOB_FIELD_LABELS[k]}</button>`).join("");
  const fill = (sel, v) => { const el = $(sel); if (document.activeElement !== el) el.value = v || ""; };
  fill("#job-client", st.client); fill("#job-project", st.project); fill("#job-ref", st.job_ref);
  fill("#root-folder", st.root_folder); syncRootChoice(); fill("#name-template", st.name_template || S.defaultTemplate);
  const opts = (list) => (list || []).map((v) => `<option value="${esc(v)}"></option>`).join("");
  $("#recent-clients").innerHTML = opts(st.recent_clients);
  $("#recent-projects").innerHTML = opts(st.recent_projects);
  $("#name-tokens").innerHTML = Object.entries(S.nameTokens).map(([k, label]) =>
    `<button class="chip token" data-token="${k}" title="Insert ${esc(label)}" aria-label="Insert ${esc(label)}">{${k}}</button>`).join("");
  $("#name-preset").innerHTML = `<option value="">Templates</option>` +
    NAME_PRESETS.map(([t, label]) => `<option value="${esc(t)}">${esc(label)}</option>`).join("");
  const on = !!st.rename_files;
  $("#naming").classList.toggle("hidden", !on);
  $("#rename-sub").textContent = on ? "On: names are built from the template below" : "Off: files keep the camera's name";
  // Specs on the camera's name only apply without a template (the engine ignores them while renaming),
  // so the switch goes away rather than sitting there greyed out
  $("#spec-tgl").classList.toggle("hidden", on);
  $$("#seg-seq button").forEach((b) => b.classList.toggle("on", b.dataset.scope === (st.seq_scope || "folder")));
  renderNameWarnings();
}

function renderNameWarnings() {
  const t = S.settings.name_template || "";
  const used = [...t.matchAll(/\{(\w+)\}/g)].map((m) => m[1]);
  const unknown = used.filter((k) => !(k in S.nameTokens));
  const warns = [];
  if (!used.includes("original"))
    warns.push("The camera's original file name (for example P1000101) won't be in the new names. It's kept in the catalogue CSV and the undo log instead.");
  if (!used.includes("original") && !used.includes("seq"))
    warns.push("Without {original} or {seq}, files can end up with the same name. -1, -2 … are then added, so nothing is overwritten.");
  if (unknown.length) warns.push(`${unknown.map((k) => `{${k}}`).join(", ")} isn't a token, so it stays in the name as typed.`);
  const w = $("#name-warn");
  w.innerHTML = warns.map((x) => `<span>${icon("warn", "sm")} ${esc(x)}</span>`).join("");
  w.classList.toggle("hidden", !warns.length || !S.settings.rename_files);
  $("#seq-scope-wrap").classList.toggle("hidden", !used.includes("seq"));
}

function setJob(patch) {
  Object.assign(S.settings, patch);
  renderNameWarnings();
  renderPresetBar();
  $$("#levels .level").forEach((l) => { if (l.dataset.k in patch) l.querySelector(".ex").textContent = exampleFor(l.dataset.k); });
  schedulePreview(150);
  Object.assign(jobPending, patch);  // keep every field typed since the last save, not just this one
  clearTimeout(jobSaveTimer);
  jobSaveTimer = setTimeout(flushJob, 500);
}

/* Job-field typing that hasn't been sent yet. setJob waits half a second before saving, so for that
   half-second the server's copy of the settings is older than what's on screen. Two rules keep typing
   from being lost:
   - anything that saves settings sends the waiting typing along with it (takeJobPending), and
   - anything that replaces S.settings with the server's copy puts the waiting typing back on top
     (adoptSettings), so the redraw doesn't fill the field with the old value. */
let jobPending = {};
function takeJobPending() {
  clearTimeout(jobSaveTimer);
  const p = jobPending; jobPending = {};
  return p;
}
function adoptSettings(s) {
  S.settings = Object.assign(s, jobPending);
}
// Save the waiting typing now (before a preset is saved or applied, say)
async function flushJob() {
  const p = takeJobPending();
  if (!Object.keys(p).length) return;
  try { await api("save_settings", { settings: p }); } catch (e) { toast(e.message, true); }
}
[["#job-client", "client"], ["#job-project", "project"], ["#job-ref", "job_ref"], ["#root-folder", "root_folder"], ["#name-template", "name_template"]]
  .forEach(([sel, key]) => $(sel).addEventListener("input", (e) => setJob({ [key]: e.target.value })));
// Remember where the cursor was in the template, so a token chip inserts there
["keyup", "click", "input", "select"].forEach((ev) =>
  $("#name-template").addEventListener(ev, (e) => (templateCaret = e.target.selectionStart)));
$("#name-tokens").addEventListener("click", (e) => {
  const b = e.target.closest("[data-token]"); if (!b) return;
  const el = $("#name-template"), v = el.value, tok = `{${b.dataset.token}}`;
  const at = Math.min(templateCaret ?? v.length, v.length);
  // Add an underscore between tokens, unless there's already a separator there
  const before = v.slice(0, at), after = v.slice(at);
  const sep = before && !/[ _.\-]$/.test(before) ? "_" : "";
  el.value = before + sep + tok + after;
  templateCaret = at + sep.length + tok.length;
  setJob({ name_template: el.value });
});
// Outer folder: a menu of plain choices. "Custom…" shows the text field for any other pattern
// (it takes {client}, {project} and {job}). The setting stays the same pattern text as before.
let rootCustom = false;
function syncRootChoice() {
  const v = (S.settings.root_folder || "").trim(), sel = $("#root-choice");
  const known = [...sel.options].some((o) => o.value === v && o.value !== "custom");
  const custom = rootCustom || (v && !known);
  sel.value = custom ? "custom" : v;
  $("#root-folder").classList.toggle("hidden", !custom);
}
$("#root-choice").addEventListener("change", (e) => {
  rootCustom = e.target.value === "custom";
  if (rootCustom) { $("#root-folder").classList.remove("hidden"); $("#root-folder").focus(); }
  else { setJob({ root_folder: e.target.value }); $("#root-folder").value = e.target.value; syncRootChoice(); }
});
$("#name-preset").addEventListener("change", (e) => {
  if (!e.target.value) return;
  $("#name-template").value = e.target.value;
  templateCaret = null;
  setJob({ name_template: e.target.value });
  e.target.value = "";
});
$("#seg-seq").addEventListener("click", (e) => { const b = e.target.closest("[data-scope]"); if (b) saveSettings({ seq_scope: b.dataset.scope }); });

$("#levels").addEventListener("click", (e) => {
  const rm = e.target.closest("[data-rm]"); if (!rm) return;
  const lv = [...S.settings.levels]; lv.splice(+rm.dataset.rm, 1); setLevels(lv);
});
$("#add-levels").addEventListener("click", (e) => { const b = e.target.closest("[data-add]"); if (b) setLevels([...(S.settings.levels || []), b.dataset.add]); });
// Reset puts back the folder levels of the preset in use
$("#btn-reset-levels").addEventListener("click", () => setLevels([...(currentPreset()?.config.levels || DEFAULT_LEVELS)]));
// Job fields: × removes a field, "+ Client" adds it back. Removing keeps what you typed, so
// adding the field again brings it back (while removed, the engine treats it as empty).
async function setJobFieldShown(key, show) {
  const on = new Set(JOB_FIELDS.filter(jobFieldShown));
  if (show) on.add(key); else on.delete(key);
  await saveSettings({ job_fields: JOB_FIELDS.filter((k) => on.has(k)) });
  // Keep keyboard focus somewhere sensible: on the field just added, or on its "+" chip
  const target = show ? $(`#job-grid [data-job="${key}"] input`) : $(`#add-job [data-show="${key}"]`);
  if (target && target.offsetParent) target.focus();
  else $("#btn-add-job").focus();  // the last field went, so the whole section did too
}
$("#job-grid").addEventListener("click", (e) => { const b = e.target.closest("[data-hide]"); if (b) setJobFieldShown(b.dataset.hide, false); });
$("#add-job").addEventListener("click", (e) => { const b = e.target.closest("[data-show]"); if (b) setJobFieldShown(b.dataset.show, true); });
let dragIdx = null;
$("#levels").addEventListener("dragstart", (e) => { const l = e.target.closest(".level"); if (!l) return; dragIdx = +l.dataset.i; l.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; });
$("#levels").addEventListener("dragend", () => $$(".level").forEach((l) => l.classList.remove("dragging", "over")));
$("#levels").addEventListener("dragover", (e) => { e.preventDefault(); const l = e.target.closest(".level"); $$(".level").forEach((x) => x.classList.toggle("over", x === l)); });
$("#levels").addEventListener("drop", (e) => {
  e.preventDefault(); const l = e.target.closest(".level"); if (!l || dragIdx === null) return;
  const lv = [...S.settings.levels]; const [m] = lv.splice(dragIdx, 1); lv.splice(+l.dataset.i, 0, m); dragIdx = null; setLevels(lv);
});
$("#seg-action").addEventListener("click", (e) => { const b = e.target.closest("[data-action]"); if (b) saveSettings({ action: b.dataset.action }); });
OPTIONS.forEach((k) =>
  $("#opt-" + k).addEventListener("change", (e) => saveSettings({ [k]: e.target.checked })));
$("#btn-choose-dest").addEventListener("click", async () => { const p = await chooseFolder(); if (p) saveSettings({ destination: p }); });

// Link in the Preview pane's empty state: opens the Destination section and focuses the Choose button
function openDestinationSection() {
  const section = "destination";
  const open = orgOpenSet();
  if (!open.has(section)) {
    // Open the section if it's closed
    toggleSection(section, true);
  }
  // Scroll the section into view
  const secElement = $(`[data-sec="${section}"]`);
  const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  secElement.scrollIntoView({ block: "nearest", behavior });
  // Focus the first interactive control after the section finishes opening
  requestAnimationFrame(() => {
    $("#btn-choose-dest").focus();
  });
}
$("#dest-path").addEventListener("change", (e) => saveSettings({ destination: e.target.value.trim() }));

// Event delegation for the dynamically created destination link in the Preview pane
$("#tree").addEventListener("click", (e) => {
  if (e.target.id === "link-choose-dest") {
    e.preventDefault();
    openDestinationSection();
  }
});

function schedulePreview(ms = 200) { clearTimeout(previewTimer); previewTimer = setTimeout(renderPreview, ms); }

function treeRows(node, depth, rows) {
  const total = (n) => (n.__files__ || 0) + Object.entries(n).filter(([k]) => k !== "__files__").reduce((a, [, v]) => a + total(v), 0);
  const keys = Object.keys(node).filter((k) => k !== "__files__").sort((a, b) => (a.startsWith("_") - b.startsWith("_")) || a.localeCompare(b));
  for (const k of keys) {
    if (rows.length > 400) return;
    rows.push(`<div class="trow ${depth === 1 ? "top" : ""}" style="--depth:${depth}">${icon("folder", "sm")}<span class="tn">${esc(k)}</span><span class="tc">${total(node[k])}</span></div>`);
    treeRows(node[k], depth + 1, rows);
  }
}

async function renderPreview() {
  const btn = $("#btn-run");
  if (!S.settings.destination) {
    $("#tree").innerHTML = `<div class="empty"><button type="button" class="btn-link" id="link-choose-dest">Choose a destination</button> to preview the folders.</div>`;
    $("#preview-stats").textContent = ""; $("#skipped").innerHTML = ""; btn.disabled = true;
    $("#btn-run-label").textContent = "Organise";  // not a count left over from an earlier preview
    ORG.preview = null;
    setRunLine(`${icon("warn", "sm")}<span>Choose a destination first</span>`, true);  // never a grey button with no reason
    noteDestProblem("Choose a destination");
    return;
  }
  let p;
  const key = previewKey();
  try { p = await api("preview", { config: jobConfig(), scope: scopeIds() }); } catch (e) { return toast(e.message, true); }
  if (!p.ok) {
    // e.g. the destination's drive is unplugged: say why, and clear the figures from the last preview
    $("#tree").innerHTML = `<div class="empty">${esc(p.message)}</div>`;
    $("#preview-stats").textContent = ""; $("#skipped").innerHTML = ""; $("#name-example").innerHTML = "";
    btn.disabled = true;
    $("#btn-run-label").textContent = "Organise";
    ORG.preview = null;
    setRunLine(`${icon("warn", "sm")}<span>${esc(p.message)}</span>`, true);
    noteDestProblem(p.message);
    return;
  }
  ORG.preview = p; ORG.previewKey = key;
  const rows = [`<div class="trow root">${icon("folder", "sm")}<span class="tn">${esc(p.destination)}</span><span class="tc">${p.count}</span></div>`];
  treeRows(p.tree, 1, rows);
  $("#tree").innerHTML = rows.join("");
  // The headline figures: what the library will hold. The size's unit is set smaller than its number.
  const folders = (n) => Object.entries(n).filter(([k]) => k !== "__files__").reduce((a, [, v]) => a + 1 + folders(v), 0);
  const [size, unit = ""] = fmtBytes(p.total_bytes).split(" ");
  const stat = (figure, label) => `<div class="pf-stat"><b>${figure}</b><span>${esc(label)}</span></div>`;
  $("#preview-stats").innerHTML = stat(p.count, p.count === 1 ? "File" : "Files")
    + stat(`${esc(size)}<small>${esc(unit)}</small>`, "Size")
    + stat(p.shoots, p.shoots === 1 ? "Shoot" : "Shoots")
    + stat(folders(p.tree), "Folders");
  renderOrgSummary(p);
  const count = (r) => p.skipped.filter((s) => s.reason === r).length;
  const long = count("Path too long");
  // Excluded and duplicate counts are in the summary above the settings; only the path warning lives here
  $("#skipped").innerHTML = "";
  if (long) $("#skipped").innerHTML = `<span class="is-warn">${icon("warn", "sm")} ${plural(long, "file")} would have a path too long for macOS. Shorten the destination or the template.</span>`;
  renderNameExample(p);
  renderSummaries();   // the outer folder's example and the closed sections' summaries use this preview
  const verb = S.settings.action === "move" ? "Move" : "Copy";
  $("#btn-run-label").textContent = verb;  // the line beside it gives the count and where they go
  btn.disabled = p.count === 0;
  // "Copy 65 clips to …": p.count is the number build_plan() gives the run (ticks, exclusions and duplicates applied)
  if (!p.count) setRunLine(`${icon("warn", "sm")}<span>No clips to organise: every one is excluded or skipped</span>`, true);
  else setRunLine(`<span class="${verb === "Move" ? "run-move" : ""}">${verb}</span><span>${plural(p.count, "clip")} to</span>${midPath(p.destination)}`);
  noteDestProblem(null);
}

// The example file the preview shows: the first video, else the first file
const exampleFile = (p) => p.examples.find((e) => /\.(mov|mp4|mxf|m4v|avi|mts)$/i.test(e.name)) || p.examples[0];

function renderNameExample(p) {
  const box = $("#name-example");
  const ex = exampleFile(p);
  if (!ex || !S.settings.rename_files) { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="ex-label">Example</div><div class="ex-name">${esc(ex.name)}</div>
    <div class="ex-was">was ${esc(ex.original)} · in ${esc(ex.rel || "the destination")}</div>`;
}

/* ------------------------------------------------------------------ organise: presets */
// A preset is a saved folder and naming setup (clipsort/presets.py). Built-in ones can be applied
// and duplicated; your own can also be updated, renamed and deleted. Applying a preset changes the
// controls and the preview, never starts a run, and always sets Copy.
const currentPreset = () => S.presets?.presets.find((p) => p.id === S.presets.current) || null;
const PRESET_LABELS = {
  levels: "folder structure", job_fields: "job fields shown", root_folder: "outer folder", rename_files: "Rename files",
  name_template: "file-name template", seq_scope: "numbering", tag_filenames: "Add specs to the camera's name",
  skip_duplicates: "Skip duplicates", separate_misfires: "Set aside misfires", keep_proxies: "Bring camera proxy files along", verify: "Verify copies",
  export_csv: "CSV export", remember_destination: "Remember with preset", destination: "destination",
};
// Which settings on screen differ from the preset in use. Same rule as presets.differences() in Python:
// the destination only counts when the preset remembers one.
function presetChanges() {
  const p = currentPreset(); if (!p) return [];
  return S.presets.keys.filter((k) => {
    if (k === "destination" && !p.config.remember_destination) return false;
    return JSON.stringify(S.settings[k] ?? null) !== JSON.stringify(p.config[k] ?? null);
  });
}

function renderPresetBar() {
  const p = currentPreset(); if (!p) return;
  const changed = presetChanges();
  // Once anything differs from the preset, the picker says "Custom". The preset it came from is
  // still the one Update would overwrite, so the tooltip and the Update button name it.
  const what = changed.map((k) => PRESET_LABELS[k] || k).join(", ");
  $("#preset-name").textContent = changed.length ? "Custom" : p.name;
  $("#btn-preset").title = changed.length ? `Custom: changed from “${p.name}” (${what})` : p.about || p.name;
  $("#btn-preset").setAttribute("aria-label", changed.length
    ? `Preset: Custom, changed from ${p.name}. Choose a preset` : `Preset: ${p.name}. Choose a preset`);
  // Built-in presets can't be overwritten, so they only offer Save as new
  const update = $("#btn-preset-update");
  update.textContent = `Update “${p.name}”`;
  update.title = `Save these settings into “${p.name}”`;
  update.classList.toggle("hidden", !changed.length || p.builtin);
  $("#btn-preset-save").classList.toggle("hidden", !changed.length);
}

function renderPresetMenu() {
  const list = S.presets.presets, cur = S.presets.current, p = currentPreset();
  const edited = presetChanges().length > 0;  // the picker says "Custom"
  const item = (x) => `<button role="menuitemradio" aria-checked="${x.id === cur}" data-preset-id="${esc(x.id)}" title="${esc(x.about || x.name)}">
      <span class="pm-check">${x.id === cur ? icon("check", "sm") : ""}</span><span class="pm-name">${esc(x.name)}</span>
      ${x.id === cur && edited ? `<span class="pm-tag">Changed</span>` : x.id === S.presets.default_id ? `<span class="pm-tag">New imports</span>` : ""}</button>`;
  const mine = list.filter((x) => !x.builtin);
  const isDefault = p && p.id === S.presets.default_id;
  $("#menu-preset").innerHTML = `<div class="menu-h">Built in</div>${list.filter((x) => x.builtin).map(item).join("")}
    <div class="menu-h">Yours</div>${mine.length ? mine.map(item).join("")
      : `<p class="menu-note">No presets of your own yet. Change the folders or naming, then choose Save as new.</p>`}
    <div class="menu-sep"></div>
    <button role="menuitem" data-pact="save">Save as new…</button>
    <button role="menuitem" data-pact="duplicate">Duplicate…</button>
    ${p.builtin ? `<p class="menu-note">Built-in presets can't be renamed or deleted. Duplicate one to make it your own.</p>`
      : `<button role="menuitem" data-pact="rename">Rename…</button><button role="menuitem" data-pact="delete" class="pm-danger">Delete…</button>`}
    <button role="menuitemcheckbox" aria-checked="${isDefault}" data-pact="default"><span class="pm-check">${isDefault ? icon("check", "sm") : ""}</span>Use for new imports</button>
    <div class="menu-sep"></div>
    <button role="menuitem" data-pact="export">Export…</button>
    <button role="menuitem" data-pact="import">Import a preset…</button>`;
}

const presetMenuItems = () => $$("#menu-preset button");
function openPresetMenu() {
  renderPresetMenu();
  $("#menu-preset").classList.remove("hidden");
  $("#btn-preset").setAttribute("aria-expanded", "true");
  ($("#menu-preset [aria-checked='true'][data-preset-id]") || presetMenuItems()[0]).focus();
}
function closePresetMenu(focusButton = false) {
  if ($("#menu-preset").classList.contains("hidden")) return;
  $("#menu-preset").classList.add("hidden");
  $("#btn-preset").setAttribute("aria-expanded", "false");
  if (focusButton) $("#btn-preset").focus();
}
$("#btn-preset").addEventListener("click", (e) => {
  e.stopPropagation();
  if ($("#menu-preset").classList.contains("hidden")) openPresetMenu(); else closePresetMenu();
});
$("#btn-preset").addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") { e.preventDefault(); openPresetMenu(); }
});
document.addEventListener("click", (e) => { if (!e.target.closest("#menu-preset")) closePresetMenu(); });
// Arrow keys move through the menu, Esc closes it and goes back to the button, Tab leaves it
$("#menu-preset").addEventListener("keydown", (e) => {
  const items = presetMenuItems(), i = items.indexOf(document.activeElement);
  const go = (n) => { e.preventDefault(); items[(n + items.length) % items.length].focus(); };
  if (e.key === "ArrowDown") go(i + 1);
  else if (e.key === "ArrowUp") go(i - 1);
  else if (e.key === "Home") go(0);
  else if (e.key === "End") go(items.length - 1);
  else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closePresetMenu(true); }
  else if (e.key === "Tab") closePresetMenu();
});
$("#menu-preset").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  e.stopPropagation();
  closePresetMenu(true);
  if (b.dataset.presetId) choosePreset(b.dataset.presetId);
  else presetAction(b.dataset.pact);
});
$("#btn-preset-update").addEventListener("click", () => presetAction("update"));
$("#btn-preset-save").addEventListener("click", () => presetAction("save"));

// Ask for a name in a small dialog. submit(name) returns an error message to show, or nothing when done.
// opts (optional): { placeholder, maxlength } for uses other than naming a preset
function promptModal(title, text, value, okLabel, submit, opts = {}) {
  return new Promise((resolve) => {
    $("#modal-body").innerHTML = `<h3>${esc(title)}</h3>${text ? `<p>${text}</p>` : ""}
      <div class="field"><label for="modal-input">Name</label>
        <input id="modal-input" class="input" maxlength="${opts.maxlength || S.presets.max_name}" spellcheck="false" autocomplete="off" placeholder="${esc(opts.placeholder || "e.g. Wedding films")}"></div>
      <p class="modal-err is-err hidden" id="modal-err" role="alert"></p>
      <div class="modal-actions"><button class="btn ghost" data-r="0">Cancel</button><button class="btn primary" data-r="1">${esc(okLabel)}</button></div>`;
    const input = $("#modal-input");
    input.value = value || "";
    const close = (ok) => { hideModal(); $("#modal-body").onkeydown = null; resolve(ok); };
    showModal(() => close(false), input);
    input.select();
    const ok = async () => {
      const problem = await submit(input.value);
      if (!problem) return close(true);
      $("#modal-err").textContent = problem;
      $("#modal-err").classList.remove("hidden");
      input.focus();
    };
    $("#modal-body").onclick = (e) => { const b = e.target.closest("[data-r]"); if (b) (b.dataset.r === "1" ? ok() : close(false)); };
    $("#modal-body").onkeydown = (e) => {
      // Enter in the name field saves (Esc is handled by showModal)
      if (e.key === "Enter" && e.target === input) { e.preventDefault(); ok(); }
    };
  });
}

// After any preset call: keep the new list and redraw the bar (and the controls, if settings changed)
function presetsUpdated(r) {
  if (r.presets) S.presets = r.presets;
  if (r.settings) adoptSettings(r.settings);
  renderOrganise();
}

async function choosePreset(id) {
  const cur = currentPreset(), changed = presetChanges();
  if (id === cur?.id && !changed.length) return;
  const target = S.presets.presets.find((p) => p.id === id);
  if (changed.length) {
    // Switching replaces what's on screen, so unsaved changes are never dropped without asking
    const ok = await confirmModal(`Switch to “${target.name}”?`,
      `Your changes since choosing “${esc(cur.name)}” (${esc(changed.map((k) => PRESET_LABELS[k] || k).join(", "))}) aren't saved. `
      + `Switching puts back the settings saved in “${esc(target.name)}”. To keep your changes, cancel and choose Save as new.`, "Switch");
    if (!ok) return;
  }
  let r;
  await flushJob();  // save the last typing first, so the preset is applied on top of it (as the question above said)
  try { r = await api("apply_preset", { id }); } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  presetsUpdated(r);
}

async function presetAction(act) {
  const p = currentPreset(); if (!p) return;
  await flushJob();  // so Save as new / Update store what's on screen, including the last half-second of typing
  const call = async (name, args) => {
    try { return await api(name, args); } catch (e) { return { ok: false, message: e.message }; }
  };
  const restore = async (snapshot, msg) => {
    const r = await call("restore_preset", { deleted: snapshot });
    if (!r.ok) return toast(r.message, true);
    presetsUpdated(r); toast(msg);
  };
  if (act === "save") {
    await promptModal("Save as a new preset",
      "Saves the folder structure, file naming and switches. Copy or Move, and the Client, Project and reference you typed, are never saved in a preset.",
      "", "Save preset", async (name) => {
        const r = await call("save_preset_as_new", { name });
        if (!r.ok) return r.message;
        presetsUpdated(r); toast(`Saved “${currentPreset().name}”`);
      });
  } else if (act === "update") {
    const r = await call("update_preset", { id: p.id });
    if (!r.ok) return toast(r.message, true);
    presetsUpdated(r);
    toast(`Updated “${p.name}” with these settings`, false, false,
      { label: "Undo", run: () => restore({ preset: r.previous }, `“${p.name}” is back as it was`) });
  } else if (act === "duplicate") {
    const taken = new Set(S.presets.presets.map((x) => x.name.toLowerCase()));
    let name = `${p.name} copy`, n = 2;
    while (taken.has(name.toLowerCase())) name = `${p.name} copy ${n++}`;
    await promptModal(`Duplicate “${p.name}”`, "The copy is yours to change, and becomes the preset in use.", name, "Duplicate", async (nm) => {
      const r = await call("duplicate_preset", { id: p.id, name: nm });
      if (!r.ok) return r.message;
      presetsUpdated(r); toast(`Made “${currentPreset().name}”`);
    });
  } else if (act === "rename") {
    await promptModal(`Rename “${p.name}”`, "", p.name, "Rename", async (name) => {
      const r = await call("rename_preset", { id: p.id, name });
      if (!r.ok) return r.message;
      presetsUpdated(r);
    });
  } else if (act === "delete") {
    const r = await call("delete_preset", { id: p.id });
    if (!r.ok) return toast(r.message, true);
    presetsUpdated(r);
    toast(`Deleted “${p.name}”. Your footage and settings are unchanged.`, false, false,
      { label: "Undo", run: () => restore(r.deleted, `“${p.name}” is back`) });
  } else if (act === "default") {
    const on = S.presets.default_id !== p.id;
    const r = await call("set_default_preset", { id: on ? p.id : null });
    if (!r.ok) return toast(r.message, true);
    presetsUpdated(r);
    toast(on ? `New imports will start with “${p.name}”` : "New imports keep whichever preset is in use");
  } else if (act === "export") {
    exportPreset(p);
  } else if (act === "import") {
    importPreset();
  }
}

async function exportPreset(p) {
  const bridge = window.pywebview?.api;
  let r;
  if (bridge?.choose_save_file) {
    let path;
    try { path = await bridge.choose_save_file(`${p.name}.${APP_NAME}-preset.json`); } catch (e) { path = null; }
    if (!path) return;
    try { r = await api("export_preset", { id: p.id, path }); } catch (e) { return toast(e.message, true); }
    return r.ok ? toast(`Exported “${p.name}”`) : toast(r.message, true);
  }
  // Browser mode: hand the file to the browser as a download
  try { r = await api("export_preset", { id: p.id }); } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([r.text], { type: "application/json" }));
  a.download = r.filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

async function importPreset() {
  const bridge = window.pywebview?.api;
  let args;
  if (bridge?.choose_open_file) {
    let path;
    try { path = await bridge.choose_open_file(); } catch (e) { path = null; }
    if (!path) return;
    args = { path };
  } else {
    // Browser mode: the browser's own file picker; the file is read here and checked by the engine
    const file = await new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file"; input.accept = ".json,application/json";
      input.addEventListener("change", () => resolve(input.files[0] || null));
      input.click();
    });
    if (!file) return;
    if (file.size > 64000) return toast(`That file is too big to be a ${APP_NAME} preset.`, true);
    args = { text: await file.text() };
  }
  let r;
  try { r = await api("import_preset", args); } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  presetsUpdated(r);
  const notes = r.notes.length ? " " + r.notes.join(" ") : "";
  toast(`Imported “${r.name}”.${notes}`, false, !!r.notes.length, { label: "Use it", run: () => choosePreset(r.id) });
}

// A new scan with a "default for new imports" preset: the engine switches to it before scanning
async function refreshAfterImportDefault() {
  try { const st = await api("state"); presetsUpdated({ presets: st.presets, settings: st.settings }); } catch (e) { /* the next screen redraw catches up */ }
}
function presetImportToast(info) {
  if (info.applied) toast(`Using your “${info.name}” preset for this import`);
  else toast(`Kept your unsaved changes to “${info.current}”, so your default preset for new imports (“${info.name}”) wasn't applied.`, false, true);
}

// "1 excluded", "2 duplicates and 1 excluded": what a preview leaves out, by reason
function skippedText(skipped) {
  const count = (r) => skipped.filter((s) => s.reason === r).length;
  const dup = count("Duplicate"), exc = count("Excluded"), other = skipped.length - dup - exc;
  return [dup && plural(dup, "duplicate"), exc && `${exc} excluded`, other && `${other} that can't be placed`].filter(Boolean).join(" and ");
}

let runStarting = false;  // the Organise button was pressed and the run hasn't started yet
$("#btn-run").addEventListener("click", async () => {
  if (runStarting) return;
  runStarting = true;
  try { await startRun(); } finally { runStarting = false; }
});
async function startRun() {
  if (S.settings.action === "move") {
    // Ask the engine for a fresh count first, so the number in the question is the one that runs
    let p;
    try { p = await api("preview", { config: jobConfig(), scope: scopeIds() }); } catch (e) { return toast(e.message, true); }
    if (!p.ok) return toast(p.message, true);
    const files = plural(p.count, "file");
    const left = p.skipped.length;
    // With clips ticked, only those go: the question says so, and that the rest aren't touched
    const unticked = p.scope ? p.scope.of - p.scope.ticked : 0;
    const ok = await confirmModal(p.scope ? `Move ${p.count} selected ${noun(p.count, "file")}?` : `Move ${files}?`,
      `<b>${p.scope ? `${p.count} selected ${noun(p.count, "file")}` : files}</b> will be moved out of where they are now and into ${esc(p.destination)}.`
      + (unticked ? ` The ${plural(unticked, "clip")} you haven't ticked stay where they are.` : "")
      + (left ? ` ${p.scope ? "Of the ticked clips, " : ""}${skippedText(p.skipped)} ${noun(left, "stays where it is", "stay where they are")}.` : "")
      + " You can undo this afterwards from the results screen or Settings › History.", `Move ${files}`);
    if (!ok) return;
  }
  let r;
  takeJobPending();  // organise saves the job fields itself (jobConfig already has the latest typing)
  try { r = await api("organise", { config: jobConfig(), scope: scopeIds() }); } catch (e) { return toast(e.message, true); }
  if (!r.ok) return toast(r.message, true);
  $("#run-overlay").classList.remove("hidden");
  $("#run-overlay").setAttribute("aria-labelledby", "run-title");
  $("#run-progress").classList.remove("hidden");
  $("#run-done").classList.add("hidden");
  $("#run-title").textContent = S.settings.action === "move" ? "Moving files…" : "Copying files…";
  $("#run-progress").focus();  // bring the keyboard into the overlay, away from the page behind it
  pollRun();
}

// Close the run overlay and put the keyboard back on the Organise button
function closeRun() {
  $("#run-overlay").classList.add("hidden");
  $("#btn-run").focus();
}
$("#btn-cancel-run").addEventListener("click", () => api("cancel_organise").catch((e) => toast(e.message, true)));

function pollRun() {
  let failures = 0;
  const tick = async () => {
    let p;
    try { p = await api("organise_progress"); failures = 0; } catch (e) {
      if (++failures < MAX_POLL_FAILURES) return setTimeout(tick, 800);
      // The engine has gone: don't leave the window stuck behind the overlay
      closeRun();
      return toast(`The engine stopped responding during the run. Quit ${APP_NAME} and open it again. Anything already `
        + "copied or moved is in the destination, and the run can be undone from Settings › History.", true);
    }
    const pct = p.bytes_total ? (p.bytes_done / p.bytes_total) * 100 : p.total ? (p.done / p.total) * 100 : 0;
    $("#run-bar").style.width = pct.toFixed(1) + "%";
    $("#run-files").textContent = `${p.done} / ${plural(p.total, "file")}`;
    $("#run-bytes").textContent = `${fmtBytes(p.bytes_done)} of ${fmtBytes(p.bytes_total)}`;
    $("#run-current").textContent = p.current || "";
    // Time left, worked out the same way as the scan and card offload (from this drive's real speed)
    $("#run-eta").textContent = p.state !== "running" ? "" : p.eta == null ? "Working out the time left…" : fmtLeft(p.eta);
    $("#run-elapsed").textContent = p.elapsed != null ? `${fmtDur(p.elapsed)} elapsed` : "";
    if (p.state === "running") return setTimeout(tick, 300);
    if (p.state === "error") {
      closeRun();
      // The run may have stopped part-way (a full or unplugged drive): say where to undo what was done
      const partWay = p.done > 0 ? " Files done before it stopped can be undone from Settings › History." : "";
      return toast((p.message || "The run stopped because of a problem.") + partWay, true);
    }
    showDone(p.result);
  };
  tick();
}

// The done screen's list of problems. When many files failed for the same reason (an unplugged
// drive, say) the reason is shown once with how many files it affected, rather than hundreds of lines.
function errorsHtml(errors) {
  const byReason = new Map();
  errors.forEach((e) => byReason.set(e.error, [...(byReason.get(e.error) || []), e.name]));
  return [...byReason].map(([reason, names]) => names.length > 3
    ? `<div class="err-row"><b>${esc(plural(names.length, "file"))}:</b> ${esc(reason)}</div>`
    : names.map((n) => `<div class="err-row"><b>${esc(n)}:</b> ${esc(reason)}</div>`).join("")).join("");
}

function showDone(res) {
  S.lastResult = res;
  // A scope is only for the next run: once a run finishes (not stopped early), the ticks go,
  // so the next Organise takes every included clip unless you tick clips again.
  if (res.scope && !res.cancelled) { S.selected.clear(); renderSelection(); renderOrgSummary(); renderShootRows(); schedulePreview(0); }
  const skipped = res.skipped.length;
  const moved = res.action === "move";
  $("#run-progress").classList.add("hidden");
  const d = $("#run-done");
  d.classList.remove("hidden");
  d.innerHTML = `<div class="done-icon ${res.errors.length ? "has-errors" : ""}">${icon(res.errors.length ? "warn" : "check")}</div>
    <h2 id="run-done-title">${res.cancelled ? "Stopped early" : res.errors.length ? "Done, with a few problems" : "Library organised"}</h2>
    <p class="muted">${res.scope ? `${esc(plural(res.scope.organised, "selected clip"))} · ` : ""}${moved ? "Moved" : "Copied"} into ${esc(res.destination)}${res.preset ? (res.preset.modified ? ` with custom settings (from “${esc(res.preset.name)}”)` : ` with the “${esc(res.preset.name)}” preset`) : ""}</p>
    <div class="stats">
      <div class="stat"><b>${res.processed}</b><span>${moved ? "moved" : "copied"}</span></div>
      <div class="stat"><b>${skipped + res.already_there}</b><span>skipped${res.already_there ? ` (${res.already_there} already there)` : ""}</span></div>
      <div class="stat"><b>${res.errors.length}</b><span>${noun(res.errors.length, "error")}</span></div>
    </div>
    ${res.errors.length ? `<div class="errs" tabindex="0" aria-label="Problems">${errorsHtml(res.errors)}</div>` : ""}
    <div class="done-actions">
      <button class="btn primary" data-act="reveal">${icon("folder", "sm")}Show in Finder</button>
      ${res.exports.resolve ? `<button class="btn" data-act="csv">Resolve CSV</button>` : ""}
      ${res.processed ? `<button class="btn" data-act="undo">${icon("undo", "sm")}Undo</button>` : ""}
      <button class="btn ghost" data-act="close">Close</button>
    </div>`;
  $("#run-overlay").setAttribute("aria-labelledby", "run-done-title");
  d.querySelector("[data-act='reveal']").focus();
  d.onclick = async (e) => {
    const b = e.target.closest("[data-act]"); if (!b) return;
    const a = b.dataset.act;
    if (a === "reveal") revealPath(res.destination, "The destination folder");
    if (a === "csv") revealPath(res.exports.resolve, "The CSV file");
    if (a === "close") { closeRun(); if (moved) await loadResults(); }
    if (a === "undo") {
      const ok = await confirmModal("Undo this run?", moved ? "Every file will be moved back to where it was." : "The copies will be deleted. Your original files are not affected.", "Undo", !moved);
      if (!ok) return;
      let u;
      try { u = await api("undo", { manifest: res.manifest }); } catch (err) { return toast(err.message, true); }
      closeRun();
      if (moved) await loadResults();
      toast(u.ok ? (moved ? `Restored ${plural(u.restored, "file")}` : `Removed ${plural(u.removed, "copy", "copies")}`) + (u.problems.length ? ` · ${u.problems.length} ${noun(u.problems.length, "needs", "need")} attention` : "") : u.message, !u.ok);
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
    : `Auto-tagging isn't available in this copy of ${APP_NAME}: the face detector is missing.`;
  renderLicences();
  renderPreviewCache();
  const ex = S.exif || {};
  $("#exif-status").innerHTML = ex.available
    ? `<span class="is-ok">${icon("check", "sm")} ExifTool ${esc(ex.version || "")} ${ex.bundled ? "built in" : "(system copy)"}</span> — reads camera models, maker notes (where log profiles hide), GPS, photo orientation and offline place names. Nothing to install.`
    : `<span class="is-warn">ExifTool couldn't start.</span> It needs the Perl that ships with macOS (/usr/bin/perl). You can still use ${APP_NAME}, with less detail.`;
  try {
    const h = await api("history", {});
    $("#history").innerHTML = h.length ? h.map((r) => `<div class="hist"><span class="grow">${esc(r.created.replace("T", " "))} · ${r.action === "move" ? "Moved" : "Copied"} ${plural(r.count, "file")}${r.scope ? ` · ${plural(r.scope.organised, "selected clip")}` : ""}${r.shoots?.length === 1 ? ` · ${esc(r.shoots[0])}` : r.shoots?.length > 1 ? ` · <span title="${esc(r.shoots.join("\n"))}">${plural(r.shoots.length, "shoot")}</span>` : ""}${r.preset ? ` · ${r.preset_modified ? `Custom (from ${esc(r.preset)})` : esc(r.preset)}` : ""}</span>
      ${r.undone ? `<span class="muted small">Undone</span>` : `<button class="btn sm" data-undo="${esc(r.manifest)}" data-action="${r.action}">${icon("undo", "sm")}Undo</button>`}</div>`).join("")
      : `<p class="hint">No runs yet in ${st.destination ? `${esc(st.destination)}` : "your destination"}.</p>`;
  } catch (e) { /* ignore */ }
  renderOffloadHistory();
}
/* Settings › Previews: the 720p preview copies made for clips that can't play directly */
async function renderPreviewCache() {
  let u;
  try { u = await api("preview_cache"); } catch (e) { return; }
  $("#preview-cache").innerHTML = u.count
    ? `Using <b class="num">${esc(fmtBytes(u.bytes))}</b> for ${esc(plural(u.count, "preview copy", "preview copies"))}. The limit is ${esc(fmtBytes(u.limit))}; above it, the copies used longest ago are removed.`
    : "No preview copies yet.";
  $("#btn-clear-previews").disabled = !u.count;
}
$("#btn-clear-previews").addEventListener("click", async () => {
  let before, after;
  try { before = await api("preview_cache"); after = await api("clear_previews"); } catch (e) { return toast(e.message, true); }
  toast(`Cleared ${fmtBytes(before.bytes - after.bytes)} of preview copies. They're made again when needed.`);
  renderPreviewCache();
});
$("#gap").addEventListener("input", (e) => ($("#gap-val").textContent = `${e.target.value} h`));
$("#gap").addEventListener("change", async (e) => {
  S.settings.gap_hours = +e.target.value;
  try {
    if (S.clips.length) {
      const r = await api("regroup", { gap_hours: +e.target.value });
      await loadResults(r, true);
      // A title only stays with a shoot that still starts with the same clip; say which ones didn't
      const lost = r.dropped_titles || [];
      if (lost.length) toast(`Regrouped into ${plural(S.sessions.length, "shoot")}. ${lost.length === 1 ? "This title no longer matches" : "These titles no longer match"} a shoot, so ${noun(lost.length, "it was", "they were")} dropped: ${lost.join(", ")}.`, false, true);
      else toast(`Regrouped into ${plural(S.sessions.length, "shoot")}`);
    }
    else await api("save_settings", { settings: { gap_hours: +e.target.value } });
  } catch (err) { toast(err.message, true); }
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
      ${m.message ? `<p class="hint ${m.state === "error" ? "is-err" : ""}">${esc(m.message)}</p>` : ""}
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
  try {
    if (b.id === "btn-scene-download") S.sceneModel = await api("download_scene_model");
    if (b.id === "btn-scene-pause") S.sceneModel = await api("pause_scene_model_download");
    if (b.id === "btn-scene-remove") {
      if (!(await confirmModal("Remove the scene model?", "Scene tags won't be suggested until you download it again. People tags, your own tag choices and everything else stay as they are.", "Remove", true))) return;
      S.sceneModel = await api("remove_scene_model");
      toast("Scene model removed. Scan again to update suggestions.");
    }
  } catch (err) { toast(err.message, true); }
  renderSceneModel();
});

$("#opt-autotag").addEventListener("change", async (e) => {
  try { adoptSettings(await api("save_settings", { settings: { autotag: e.target.checked } })); }
  catch (err) { e.target.checked = autotagOn(); return toast(err.message, true); }
  $("#content-keys").classList.toggle("hidden", !autotagOn());
  $("#scene-model").classList.toggle("hidden", !autotagOn());
  $("#autotag-status").classList.toggle("hidden", !autotagOn());
  if (!S.clips.length) return;
  renderReview();
  const missing = S.clips.filter((c) => c.media_type === "video" && !c.error && !analysed(c)).length;
  if (autotagOn() && missing) toast(`Scan again to get content suggestions for ${plural(missing, "clip")}. Only the new analysis runs; everything else is cached.`, false, true);
});
$("#opt-geocode").addEventListener("change", (e) => api("save_settings", { settings: { geocode: e.target.checked } }).then(adoptSettings)
  .catch((err) => { e.target.checked = !!S.settings.geocode; toast(err.message, true); }));
$("#history").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-undo]"); if (!b) return;
  const moved = b.dataset.action === "move";
  if (!(await confirmModal("Undo this run?", moved ? "Every file will be moved back to where it was." : "The copies will be deleted. Your originals are not affected.", "Undo", !moved))) return;
  let u;
  try { u = await api("undo", { manifest: b.dataset.undo }); } catch (err) { return toast(err.message, true); }
  toast(u.ok ? (moved ? `Restored ${plural(u.restored, "file")}` : `Removed ${plural(u.removed, "copy", "copies")}`)
    + (u.problems?.length ? ` · ${u.problems.length} ${noun(u.problems.length, "needs", "need")} attention` : "") : u.message, !u.ok);
  if (moved && S.clips.length) await loadResults(null, true);
  renderSettings();
});

/* ------------------------------------------------------------------ licences (Settings) */
let LICENCES = [];
async function renderLicences() {
  if (!LICENCES.length) {
    try { LICENCES = await api("licences"); } catch (e) { $("#licences").innerHTML = `<p class="hint">Licence files are missing from this copy of ${APP_NAME}.</p>`; return; }
  }
  $("#licences").innerHTML = LICENCES.map((l, i) => `<button class="lic" data-lic="${i}">
      <span><b>${esc(l.name)}</b> <span class="ver">${esc(l.version)}</span></span>
      <span class="kind">${esc(l.licence)}</span>
      <span class="use">${esc(l.use)}</span></button>`).join("");
}
async function showLicence(l) {
  if (l.text == null) {
    try { l.text = await api("licence_text", { file: l.file }); } catch (e) { return toast(e.message, true); }
  }
  const box = $("#modal-body");
  box.classList.add("wide");
  box.innerHTML = `<h3>${esc(l.name)} ${l.version ? `<span class="ver num muted">${esc(l.version)}</span>` : ""}</h3>
    <div class="lic-meta"><span>${esc(l.licence)}</span><a data-link="${esc(l.url)}">${esc(l.url.replace(/^https?:\/\//, ""))}</a>
      ${l.source ? `<a data-link="${esc(l.source)}">Source code</a>` : ""}</div>
    <pre class="lic-text">${esc(l.text)}</pre>
    <div class="modal-actions"><button class="btn primary" data-close>Close</button></div>`;
  const close = () => { hideModal(); box.classList.remove("wide"); };
  showModal(close);
  box.onclick = (e) => {
    const a = e.target.closest("[data-link]");
    if (a) return api("open_link", { url: a.dataset.link });
    if (e.target.closest("[data-close]")) close();
  };
}
$("#licences").addEventListener("click", (e) => { const b = e.target.closest("[data-lic]"); if (b) showLicence(LICENCES[+b.dataset.lic]); });
$("#btn-licence-files").addEventListener("click", () => api("reveal_licences").then((ok) => { if (!ok) toast(`The licence files are missing from this copy of ${APP_NAME}.`, true); })
  .catch((e) => toast(e.message, true)));

/* ------------------------------------------------------------------ boot */
(async function boot() {
  try {
    const st = await api("state");
    S.settings = st.settings; S.levelsMeta = st.levels; S.exif = st.exiftool;
    applyInspectorWidth();
    S.nameTokens = st.name_tokens; S.defaultTemplate = st.default_template;
    S.presets = st.presets;
    if (st.presets.notes.length) toast(st.presets.notes.join(" "), false, true);
    S.autotagAvailable = !!st.autotag_available;
    if (st.content_tags) CONTENT_TAGS = st.content_tags;
    if (st.people_tags) PEOPLE_TAGS = st.people_tags;
    S.sceneModel = st.scene_model;
    renderContentMenu();
    $("#content-keys").classList.toggle("hidden", !autotagOn());
    $("#scene-model").classList.toggle("hidden", !autotagOn());
    $("#autotag-status").classList.toggle("hidden", !autotagOn());
    if (st.profiles) PROFILE_GROUPS = st.profiles;
    renderProfileMenu();
    applyTheme(S.settings.theme || document.documentElement.dataset.theme);
    $("#rail-foot").innerHTML = `${APP_NAME} v${esc(st.version)}${st.exiftool?.available ? ` · ExifTool ${esc(st.exiftool.version)}` : ""}`;
    renderRecents();
    if (st.has_results) { await loadResults(); show("review"); }
    else refreshCardList();
    // An offload still running (the page was reloaded): show its progress again
    if ((await api("offload_progress")).state === "running") { show("import"); watchOffload(); }
  } catch (e) {
    toast(e.message, true);
  }
})();

// Settings: "About and advanced" holds the engine status, shortcuts, previews and licences
$("#btn-settings-more").addEventListener("click", () => {
  const open = $("#settings-adv").classList.toggle("hidden") === false;
  $("#btn-settings-more").setAttribute("aria-expanded", String(open));
});
