// Issue #4: Settings bottom sheet behind the header gear. One rare job, one place:
//   Notifications (push toggle + status, Quiet FYIs) · Appearance (3 themes) · App icon (5 presets + Reset) · About.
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

// HS327: Quiet FYIs. Server-owned {enabled, start_hour, end_hour, timezone}; null (switch disabled) until loaded.
let quietFyiPrefs = null;

function quietFyiTitle() {
  const p = quietFyiPrefs || { start_hour: 18, end_hour: 7 };
  const h = n => `${n % 12 || 12} ${n < 12 ? "AM" : "PM"}`;
  return `Quiet FYIs (${h(p.start_hour)} – ${h(p.end_hour)})`;
}

function renderQuietFyiRowHtml() {
  return `<div class="set-row" id="setQuietRow">
      <div class="set-row-main">
        <span class="set-row-title" id="setQuietTitle"></span>
        <span class="set-row-sub">FYIs wait on the deck · urgent still rings</span>
      </div>
      <button class="set-switch" type="button" role="switch" onclick="toggleQuietFyis()"><span class="set-switch-knob"></span></button>
    </div>`;
}

// Fills the row in place, so keyboard focus and the knob transition survive a save.
function syncQuietFyiRow() {
  const sw = document.querySelector("#setQuietRow .set-switch");
  const t = document.getElementById("setQuietTitle");
  if (!sw || !t) return;
  t.textContent = quietFyiTitle();
  sw.setAttribute("aria-label", t.textContent);
  sw.setAttribute("aria-checked", String(!quietFyiPrefs || quietFyiPrefs.enabled));
  sw.disabled = !quietFyiPrefs;
}

async function quietFyiRequest(init) {
  const res = await fetch("/api/preferences", init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.fyi_quiet_hours) throw new Error(data.error || `HTTP ${res.status}`);
  quietFyiPrefs = data.fyi_quiet_hours;
  syncQuietFyiRow();
}

// One tap: flip optimistically, save with this device's timezone, revert on failure.
async function toggleQuietFyis() {
  if (!quietFyiPrefs) return;
  triggerHaptic();
  const prev = quietFyiPrefs;
  const patch = { enabled: !prev.enabled };
  try {
    patch.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch (_) {}
  quietFyiPrefs = { ...prev, enabled: patch.enabled };
  syncQuietFyiRow();
  try {
    await quietFyiRequest({
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fyi_quiet_hours: patch }),
    });
    toast(patch.enabled ? "Evening FYIs will wait on the deck" : "FYIs will ring any time");
  } catch (e) {
    quietFyiPrefs = prev;
    syncQuietFyiRow();
    toast("Quiet FYIs not saved: " + e.message, null, 4000);
  }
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

// D234: tell the server which theme the operator sees so agents' visuals match it. Silent and best-effort.
function syncThemePreference(key) {
  if (STEER_CONFIG && STEER_CONFIG.demo_mode) return;
  if (typeof fetch !== "function") return;
  const theme = themeChoiceKey(key);
  try {
    fetch("/api/preferences", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme, scheme: osColorScheme() }),
    }).catch(() => {});
  } catch (_) {}
}

function pushSupported() {
  return typeof navigator !== "undefined" && "serviceWorker" in navigator && typeof window !== "undefined" && "PushManager" in window;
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

function pushStatusText() {
  if (pushUiState === "on") return "On · this device";
  if (pushUiState === "failed") return "Couldn't turn on · tap to retry";
  if (pushUiState === "unsupported") return "Add Steer to your Home Screen to enable push";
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

function renderAppIconPickerHtml() {
  const ap = STEER_APPEARANCE || {};
  const defaultPreset = String((STEER_CONFIG && STEER_CONFIG.default_icon) || "obsidian");
  const activePreset = String(ap.icon_preset || defaultPreset);
  const presets = Array.isArray(ap.presets) && ap.presets.length ? ap.presets : [
    { id: "obsidian", label: "Obsidian", full_name: "Obsidian Minimal", preview_url: "/static/icons/obsidian-180.png" },
    { id: "twilight", label: "Twilight", full_name: "Kyoto Compass Helm", preview_url: "/static/icons/twilight-180.png" },
    { id: "forest", label: "Forest", full_name: "Forest Sanctuary Helm", preview_url: "/static/icons/forest-180.png" },
    { id: "ceramic", label: "Ceramic", full_name: "Sunlit Ceramic", preview_url: "/static/icons/ceramic-180.png" },
    { id: "paper", label: "Paper", full_name: "Studio Paper", preview_url: "/static/icons/paper-180.png" },
  ];
  const matched = presets.find(p => p.id === activePreset);
  const activeIconName = activePreset === "avatar"
    ? "Saved Avatar"
    : (matched ? (matched.full_name || matched.tagline || matched.name) : "Obsidian Minimal");
  const iconChips = presets.map(p => {
    const shortLbl = p.label || p.name || p.id;
    const fullLbl = p.full_name || p.tagline || shortLbl;
    return `
          <button class="icon-chip" type="button" role="radio" data-icon-key="${esc(p.id)}" aria-checked="${p.id === activePreset ? "true" : "false"}" onclick="selectAppIcon('${esc(p.id)}')">
            <img class="icon-chip-thumb" src="${esc(p.preview_url)}" alt="${esc(fullLbl)}" width="38" height="38" />
            <span>${esc(shortLbl)}</span>
          </button>`;
  }).join("");
  const showReset = activePreset !== defaultPreset;
  const resetRow = showReset ? `
        <div class="icon-picker-actions">
          <button class="icon-action-btn is-ghost" type="button" onclick="resetAppIcon()">Reset to default</button>
        </div>` : "";
  return `<section class="set-sec" id="setIconSec">
      <div class="set-sec-h"><span>App icon</span><span class="theme-active-name" id="iconActiveName">${esc(activeIconName)}</span></div>
      <div class="icon-picker-grid" role="radiogroup" aria-label="App icon">${iconChips}
      </div>${resetRow}
      <p class="icon-picker-note">Updates favicon &amp; web manifest immediately. On iOS, re-add to Home Screen to refresh the icon.</p>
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
    ${renderThemeChipsHtml()}
    ${renderAppIconPickerHtml()}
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
  rerenderSettingsSheet();
  if (typeof fetch === "function") quietFyiRequest().catch(() => {});
  sheet.hidden = false;
  sheet.setAttribute("aria-hidden", "false");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const btn = document.getElementById("gearBtn");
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
  const btn = document.getElementById("gearBtn");
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    if (typeof btn.focus === "function") btn.focus();
  }
}

async function selectAppIcon(preset) {
  triggerHaptic();
  try {
    const res = await fetch("/api/appearance/icon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    applyAppearanceState(data);
    rerenderSettingsSheet();
    toast("App icon updated");
  } catch (e) {
    toast("Icon update failed: " + e.message, null, 4000);
  }
}

async function resetAppIcon() {
  triggerHaptic();
  try {
    const res = await fetch("/api/appearance/icon/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    applyAppearanceState(data);
    rerenderSettingsSheet();
    toast("Icon reset to default");
  } catch (e) {
    toast("Icon reset failed: " + e.message, null, 4000);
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
