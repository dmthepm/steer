// Issue #4: Settings bottom sheet behind the header gear. One rare job, one place:
//   Notifications (push toggle + status, Quiet FYIs + hours + scope) · Appearance (3 themes) · About.
// The header bell only reappears as a quiet nudge while push is off or failing (syncPushUi).

// HS72 (D93): Appearance switcher. Every key and label is a fixed literal; storage only picks among them.
// HS328: Dither (default) leads; retired keys are aliased in theme_boot.js (STEER_THEME_ALIASES).
const THEME_CHOICES = [
  ["dither", "Dither", "Dither Carbon & Riso"],
  ["kyoto", "Kyoto", "Kyoto Twilight"],
  ["paper", "Paper", "Studio Paper"],
];
const DEFAULT_THEME_KEY = "dither";
// Themes whose palette follows the OS scheme (server: steer_config.SCHEME_PAIRED_THEME_KEYS).
const SCHEME_PAIRED_THEME_KEYS = ["dither", "paper"];

// Allowlisted key for any input, retired aliases included (theme_boot.js owns the map when it has loaded).
function themeChoiceKey(value) {
  const key = typeof steerThemeKey === "function" ? steerThemeKey(value) : value;
  return THEME_CHOICES.some(([k]) => k === key) ? key : DEFAULT_THEME_KEY;
}

// "unsupported" (no service worker / PushManager here) · "off" · "on" · "failed" (last attempt errored).
let pushUiState = "unsupported";

// HS327: Quiet FYIs. Server-owned {enabled, start_hour, end_hour, timezone, scope}; null (controls disabled) until
// loaded. scope "fyi" holds plain FYIs only; "non_urgent" holds every push except urgent. Cards land on the deck either way.
let quietFyiPrefs = null;
let quietFyiSaving = false;
const QUIET_FYI_DEFAULT = { enabled: true, start_hour: 18, end_hour: 7, timezone: "America/Los_Angeles", scope: "fyi" };
const QUIET_SCOPE_CHOICES = [
  ["fyi", "FYIs only"],
  ["non_urgent", "Everything except urgent"],
];
const quietHourLabel = n => `${n % 12 || 12} ${n < 12 ? "AM" : "PM"}`;
const quietAll = p => (p || QUIET_FYI_DEFAULT).scope === "non_urgent";
const quietName = () => (quietAll(quietFyiPrefs) ? "Quiet hours" : "Quiet FYIs");

function quietFyiTitle() {
  const p = quietFyiPrefs || QUIET_FYI_DEFAULT;
  const hours = `${quietHourLabel(p.start_hour)} – ${quietHourLabel(p.end_hour)}`;
  return quietAll(p) ? `Quiet hours (${hours})` : `Quiet FYIs (${hours})`;
}

// Native selects: iOS opens its wheel picker, no custom widget.
function quietHourSelectHtml(id, label) {
  const opts = Array.from({ length: 24 }, (_, n) => `<option value="${n}">${quietHourLabel(n)}</option>`).join("");
  return `<select class="set-hour" id="${id}" aria-label="${label}" onchange="updateQuietFyiHours()">${opts}</select>`;
}

function quietScopeSelectHtml() {
  const opts = QUIET_SCOPE_CHOICES.map(([k, label]) => `<option value="${k}">${label}</option>`).join("");
  return `<select class="set-hour" id="setQuietScope" aria-label="What quiet hours hold" onchange="updateQuietFyiScope()">${opts}</select>`;
}

function renderQuietFyiRowHtml() {
  return `<div class="set-row" id="setQuietRow">
      <div class="set-row-main">
        <span class="set-row-title" id="setQuietTitle"></span>
        <span class="set-row-sub" id="setQuietSub">FYIs wait on the deck · urgent still rings</span>
      </div>
      <button class="set-switch" type="button" role="switch" onclick="toggleQuietFyis()"><span class="set-switch-knob"></span></button>
    </div>
    <div class="set-hours" id="setQuietHoursRow" role="group" aria-label="Quiet FYIs hours">
      ${quietHourSelectHtml("setQuietStart", "Quiet FYIs start hour")}<span class="set-hours-sep">to</span>${quietHourSelectHtml("setQuietEnd", "Quiet FYIs end hour")}
    </div>
    <div class="set-hours" id="setQuietScopeRow">${quietScopeSelectHtml()}</div>`;
}

// Fills the rows in place, so keyboard focus and the knob transition survive a save.
// The hours and scope rows hide only once the switch is known to be off; each hour select greys out the other's hour.
function syncQuietFyiRow() {
  const sw = document.querySelector("#setQuietRow .set-switch");
  const t = document.getElementById("setQuietTitle");
  if (!sw || !t) return;
  const p = quietFyiPrefs || QUIET_FYI_DEFAULT;
  const off = !!quietFyiPrefs && !quietFyiPrefs.enabled;
  t.textContent = quietFyiTitle();
  sw.setAttribute("aria-label", t.textContent);
  sw.setAttribute("aria-checked", String(!quietFyiPrefs || quietFyiPrefs.enabled));
  sw.disabled = !quietFyiPrefs;
  const sub = document.getElementById("setQuietSub");
  if (sub) sub.textContent = quietAll(p) ? "Only urgent rings · cards wait on the deck" : "FYIs wait on the deck · urgent still rings";
  const scopeRow = document.getElementById("setQuietScopeRow");
  if (scopeRow) scopeRow.hidden = off;
  const scope = document.getElementById("setQuietScope");
  if (scope) {
    scope.value = quietAll(p) ? "non_urgent" : "fyi";
    scope.disabled = !quietFyiPrefs || quietFyiSaving || off;
  }
  const row = document.getElementById("setQuietHoursRow");
  if (!row) return;
  row.hidden = off;
  for (const [id, own, other] of [["setQuietStart", "start_hour", "end_hour"], ["setQuietEnd", "end_hour", "start_hour"]]) {
    const sel = document.getElementById(id);
    if (!sel) continue;
    for (const o of sel.options) o.disabled = Number(o.value) === p[other];
    sel.value = String(p[own]);
    sel.disabled = !quietFyiPrefs || quietFyiSaving;
  }
}

async function quietFyiRequest(init) {
  const res = await fetch("/api/preferences", init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.fyi_quiet_hours) throw new Error(data.error || `HTTP ${res.status}`);
  quietFyiPrefs = data.fyi_quiet_hours;
  syncQuietFyiRow();
}

// Apply optimistically, save with this device's timezone, revert on failure.
async function saveQuietFyis(patch, okMsg) {
  const prev = quietFyiPrefs;
  quietFyiPrefs = { ...prev, ...patch };
  quietFyiSaving = true;
  syncQuietFyiRow();
  try {
    patch.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch (_) {}
  try {
    await quietFyiRequest({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fyi_quiet_hours: patch }),
    });
    toast(okMsg);
  } catch (e) {
    quietFyiPrefs = prev;
    toast(`${quietName()} not saved: ` + e.message, null, 4000);
  } finally {
    quietFyiSaving = false;
    syncQuietFyiRow();
  }
}

async function toggleQuietFyis() {
  if (!quietFyiPrefs || quietFyiSaving) return;
  triggerHaptic();
  const enabled = !quietFyiPrefs.enabled;
  const what = quietAll(quietFyiPrefs) ? ["Non-urgent evening pushes", "Every push"] : ["Evening FYIs", "FYIs"];
  await saveQuietFyis({ enabled }, enabled ? `${what[0]} will wait on the deck` : `${what[1]} will ring any time`);
}

// The scope select: hold plain FYIs only, or every push except urgent. Disabled while quiet hours are off.
async function updateQuietFyiScope() {
  const sel = document.getElementById("setQuietScope");
  if (!sel || !quietFyiPrefs || quietFyiSaving || !quietFyiPrefs.enabled) return;
  const scope = QUIET_SCOPE_CHOICES.some(([k]) => k === sel.value) ? sel.value : "fyi";
  if (scope === quietFyiPrefs.scope) return;
  const focused = document.activeElement;
  await saveQuietFyis(
    { scope },
    scope === "non_urgent" ? "In quiet hours only urgent pushes ring" : "In quiet hours only FYIs wait",
  );
  const now = document.activeElement;
  if (focused && focused !== now && focused.isConnected && (!now || now === document.body)) focused.focus();
}

// Either hour select. Matching hours are disabled in the UI and rejected by the server; guard anyway.
async function updateQuietFyiHours() {
  const s = document.getElementById("setQuietStart");
  const e = document.getElementById("setQuietEnd");
  if (!s || !e || !quietFyiPrefs || quietFyiSaving) return;
  const patch = { start_hour: Number(s.value), end_hour: Number(e.value) };
  if (patch.start_hour === patch.end_hour) {
    syncQuietFyiRow();
    toast("Quiet FYIs need different start and end hours");
    return;
  }
  const focused = document.activeElement;
  await saveQuietFyis(patch, `${quietName()} set to ${quietHourLabel(patch.start_hour)} – ${quietHourLabel(patch.end_hour)}`);
  // Disabling the select mid-save drops keyboard focus; hand it back unless it moved on.
  const now = document.activeElement;
  if (focused && focused !== now && focused.isConnected && (!now || now === document.body)) focused.focus();
}

function activeThemeKey() {
  const root = document.documentElement;
  const attr = root && typeof root.getAttribute === "function" ? root.getAttribute("data-theme") : null;
  return themeChoiceKey(attr);
}

function osColorScheme() {
  try {
    return typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  } catch (_) {
    return "dark";
  }
}

// Dither and Paper follow the OS scheme (Paper turns espresso after dark); Kyoto is always dark.
function resolvedThemeScheme(key) {
  return SCHEME_PAIRED_THEME_KEYS.includes(themeChoiceKey(key)) ? osColorScheme() : "dark";
}

// HS658b: only the operator's own installed app, in the foreground, may report what it renders. iOS flips the
// appearance while it snapshots a backgrounded app, and browser tabs (agents' headless or CDP Chrome, a laptop
// tab) render with their own OS scheme, so either would overwrite the stored scheme with one the operator never saw.
function canReportRenderedTheme() {
  try {
    if (typeof document === "undefined" || document.visibilityState !== "visible") return false;
    if (typeof navigator !== "undefined" && navigator) {
      if (navigator.webdriver) return false;
      if (/HeadlessChrome/.test(String(navigator.userAgent || ""))) return false;
      if (navigator.standalone === true) return true;
    }
    return typeof matchMedia === "function" && matchMedia("(display-mode: standalone)").matches;
  } catch (_) {
    return false;
  }
}

// Which installed client is reporting. The server keeps one report per surface and lets the phone's win,
// so a light-mode desktop app never flips the dark phone's agent visuals. iOS Home Screen apps set
// navigator.standalone; any other installed app counts as the phone only on a coarse (touch-first) pointer.
function themeReportSurface() {
  try {
    if (typeof navigator !== "undefined" && navigator && navigator.standalone === true) return "phone";
    if (typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches) return "phone";
  } catch (_) {}
  return "desktop";
}

// The report sent or accepted in this foreground interval. Going hidden clears it, so every return to the
// foreground reports again (another installed client may have written meanwhile); a failed PUT clears it too.
let themeForegroundReport = "";

// D234: tell the server which theme the operator sees so agents' visuals match it. Silent and best-effort.
// The scheme is the resolved palette (Kyoto is always dark). Unforced, a repeat within one foreground is skipped.
function syncThemePreference(key, force = true) {
  cancelThemeSchemeSync();
  if (STEER_CONFIG && STEER_CONFIG.demo_mode) return;
  if (typeof fetch !== "function") return;
  if (!canReportRenderedTheme()) return;
  const theme = themeChoiceKey(key);
  const body = JSON.stringify({ theme, scheme: resolvedThemeScheme(theme), surface: themeReportSurface() });
  if (!force && body === themeForegroundReport) return;
  themeForegroundReport = body;
  const failed = () => { if (themeForegroundReport === body) themeForegroundReport = ""; };
  try {
    fetch("/api/preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body,
    }).then(res => { if (!res || !res.ok) failed(); }, failed);
  } catch (_) {
    failed();
  }
}

// D721: iOS flips prefers-color-scheme while it snapshots the app for the app switcher, a moment before the page
// reports hidden. An OS scheme change is reported only once it has settled with the app still visible and focused;
// leaving (hidden, pagehide, blur) or any direct report drops the pending one.
const THEME_SCHEME_SETTLE_MS = 450;
let themeSchemeSyncTimer = null;

function cancelThemeSchemeSync() {
  if (themeSchemeSyncTimer === null) return;
  clearTimeout(themeSchemeSyncTimer);
  themeSchemeSyncTimer = null;
}

function scheduleThemeSchemeSync(delayMs = THEME_SCHEME_SETTLE_MS) {
  cancelThemeSchemeSync();
  themeSchemeSyncTimer = setTimeout(() => {
    themeSchemeSyncTimer = null;
    if (!canReportRenderedTheme()) return;
    if (typeof document.hasFocus === "function" && !document.hasFocus()) return;
    syncThemePreference(activeThemeKey());
  }, delayMs);
}

// HS658b: report what the app renders on each return to the foreground; flips seen while hidden are dropped.
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") syncThemePreference(activeThemeKey(), false);
    else {
      cancelThemeSchemeSync();
      themeForegroundReport = "";
    }
  });
}
if (typeof window !== "undefined" && window && typeof window.addEventListener === "function") {
  window.addEventListener("pagehide", cancelThemeSchemeSync);
  window.addEventListener("blur", cancelThemeSchemeSync);
  // A scheme change dropped while unfocused (a visible desktop window behind another) is reported on refocus.
  window.addEventListener("focus", () => syncThemePreference(activeThemeKey(), false));
}

function setPushUiState(state) {
  pushUiState = ["unsupported", "off", "on", "failed"].includes(state) ? state : "off";
  syncPushUi();
}

// Header nudge: visible only when push could be on but is not (off) or the last attempt failed.
function syncPushUi() {
  const btn = document.getElementById("pushBtn");
  if (btn) {
    const nudge = pushUiState === "off" || pushUiState === "failed";
    btn.hidden = !nudge;
    btn.classList.toggle("on", pushUiState === "on");
    btn.classList.toggle("is-failed", pushUiState === "failed");
    btn.setAttribute("aria-label", pushUiState === "failed" ? "Notifications failed — tap to retry" : "Turn on notifications");
  }
  const row = document.getElementById("setPushRow");
  if (row) row.outerHTML = renderPushRowHtml();
}

// iOS / iPadOS Safari only gets Web Push from a Home Screen app; everywhere else it is a browser setting.
function pushPlatform() {
  const nav = typeof navigator !== "undefined" && navigator ? navigator : {};
  const ua = String(nav.userAgent || "");
  const ios = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && Number(nav.maxTouchPoints) > 1);
  const standalone = nav.standalone === true
    || (typeof matchMedia === "function" && matchMedia("(display-mode: standalone)").matches);
  return { ios, standalone };
}

function pushStatusText() {
  if (pushUiState === "on") return "On · this device";
  if (pushUiState === "failed") return "Couldn't turn on · tap to retry";
  const { ios, standalone } = pushPlatform();
  const denied = typeof Notification !== "undefined" && Notification && Notification.permission === "denied";
  if (denied) {
    return ios ? "Blocked · allow Steer in iOS Settings › Notifications"
      : "Blocked · allow notifications for this site in your browser settings";
  }
  if (pushUiState === "unsupported") {
    return ios && !standalone ? "Add Steer to your Home Screen to enable push" : "This browser can't receive push";
  }
  return "Off";
}

function renderPushRowHtml() {
  const on = pushUiState === "on";
  const disabled = pushUiState === "unsupported" && !(STEER_CONFIG && STEER_CONFIG.demo_mode);
  return `<div class="set-row" id="setPushRow">
      <div class="set-row-main">
        <span class="set-row-title">Push notifications</span>
        <span class="set-row-sub${pushUiState === "failed" ? " is-warn" : ""}">${esc(pushStatusText())}</span>
      </div>
      <button class="set-switch" type="button" role="switch" aria-checked="${on ? "true" : "false"}"
        aria-label="Push notifications"${disabled ? " disabled" : ""} onclick="togglePush()"><span class="set-switch-knob"></span></button>
    </div>`;
}

function renderThemeChipsHtml() {
  const active = activeThemeKey();
  const activeName = (THEME_CHOICES.find(([key]) => key === active) || THEME_CHOICES[0])[2];
  const chips = THEME_CHOICES.map(([key, label]) => `
          <button class="theme-chip" type="button" role="radio" data-theme-key="${key}" aria-checked="${key === active ? "true" : "false"}" onclick="setTheme('${key}')">
            <span class="theme-sw theme-sw-${key}" aria-hidden="true"></span><span>${label}</span>
          </button>`).join("");
  return `<section class="set-sec theme-card" id="sysThemeCard">
      <div class="set-sec-h"><span>Appearance</span><span class="theme-active-name" id="themeActiveName">${activeName}</span></div>
      <div class="theme-chips" role="radiogroup" aria-label="Theme">${chips}
      </div>
    </section>`;
}

function renderAboutHtml() {
  const origin = typeof location !== "undefined" ? String(location.origin || "") : "";
  const demo = Boolean(STEER_CONFIG && STEER_CONFIG.demo_mode);
  const appName = String((STEER_CONFIG && STEER_CONFIG.app_name) || "Steer");
  const rows = [
    ["App", demo ? `${appName} · demo` : appName],
    ["Server", origin || "—"],
    ["Refresh", "Deck every 10s · System every 45s"],
  ];
  return `<section class="set-sec" id="setAboutSec">
      <div class="set-sec-h"><span>About</span></div>
      ${rows.map(([k, v]) => `<div class="set-kv"><span>${esc(k)}</span><span class="set-kv-v" title="${esc(v)}">${esc(v)}</span></div>`).join("")}
    </section>`;
}

function renderSettingsBodyHtml() {
  return `<section class="set-sec" id="setPushSec">
      <div class="set-sec-h"><span>Notifications</span></div>
      ${renderPushRowHtml()}
      ${renderQuietFyiRowHtml()}
    </section>
    ${typeof renderSettingsMixSectionHtml === "function" ? renderSettingsMixSectionHtml() : ""}
    ${renderThemeChipsHtml()}
    ${renderAboutHtml()}`;
}

function rerenderSettingsSheet() {
  const body = document.getElementById("settingsBody");
  if (body) body.innerHTML = renderSettingsBodyHtml();
  syncQuietFyiRow();
}

// HS226: the swipe-down gesture is the shared bindSheetSwipeDown primitive (primitives.js).
let _settingsSheetSwipe = null;

function _resetSettingsSheetTransform() {
  if (_settingsSheetSwipe) _settingsSheetSwipe.reset();
}

function bindSettingsSheetSwipe() {
  if (_settingsSheetSwipe) return;
  const sheet = document.getElementById("settingsSheet");
  const panel = document.getElementById("settingsPanel");
  if (!sheet || !panel || typeof bindSheetSwipeDown !== "function") return;
  _settingsSheetSwipe = bindSheetSwipeDown(panel, {
    backdrop: sheet.querySelector(".bal-backdrop"),
    isOpen: () => !sheet.hidden,
    canStart: e => {
      const onHeader = !!(e.target && e.target.closest && e.target.closest(".set-grabber, .set-head"));
      const bodyEl = document.getElementById("settingsBody");
      return onHeader || (panel.scrollTop <= 0 && (!bodyEl || bodyEl.scrollTop <= 0));
    },
    onDismiss: closeSettingsSheet,
  });
}

function openSettingsSheet() {
  const sheet = document.getElementById("settingsSheet");
  if (!sheet) return;
  triggerHaptic();
  bindSettingsSheetSwipe();
  _resetSettingsSheetTransform();
  if (!quietFyiPrefs && STEER_CONFIG && STEER_CONFIG.demo_mode) quietFyiPrefs = { ...QUIET_FYI_DEFAULT };
  rerenderSettingsSheet();
  if (typeof fetch === "function") quietFyiRequest().catch(() => {});
  sheet.hidden = false;
  sheet.setAttribute("aria-hidden", "false");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const btn = document.getElementById("youSettingsRow");
  if (btn) btn.setAttribute("aria-expanded", "true");
  const panel = document.getElementById("settingsPanel");
  if (panel) panel.focus();
}

function closeSettingsSheet() {
  const sheet = document.getElementById("settingsSheet");
  if (!sheet || sheet.hidden) return;
  _resetSettingsSheetTransform();
  sheet.hidden = true;
  sheet.setAttribute("aria-hidden", "true");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const btn = document.getElementById("youSettingsRow");
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    if (typeof btn.focus === "function") btn.focus();
  }
}

function setTheme(value) {
  const key = themeChoiceKey(value);
  const choice = THEME_CHOICES.find(([k]) => k === key);
  if (typeof applySteerTheme === "function") applySteerTheme(key);
  try {
    if (key === DEFAULT_THEME_KEY) localStorage.removeItem("steer_theme_v1");
    else localStorage.setItem("steer_theme_v1", key);
  } catch (_) {}
  document.querySelectorAll(".theme-chip").forEach(btn => {
    btn.setAttribute("aria-checked", btn.getAttribute("data-theme-key") === key ? "true" : "false");
  });
  const name = document.getElementById("themeActiveName");
  if (name) name.textContent = choice[2];
  syncThemePreference(key);
  triggerHaptic();
}
