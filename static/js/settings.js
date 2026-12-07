// Issue #4: Settings bottom sheet behind the header gear. One rare job, one place:
//   Notifications (push toggle + status) · Appearance (5 themes) · App icon (5 presets + Reset) · About.
// The header bell only reappears as a quiet nudge while push is off or failing (syncPushUi).

// HS72 (D93): Appearance switcher. Every key and label is a fixed literal; storage only picks among them.
const THEME_CHOICES = [
  ["classic", "Classic", "Classic"],
  ["forest", "Forest", "Forest Sanctuary"],
  ["kyoto", "Kyoto", "Kyoto Twilight"],
  ["paper", "Paper", "Studio Paper"],
  ["ceramic", "Ceramic", "Sunlit Ceramic"],
];

// "unsupported" (no service worker / PushManager here) · "off" · "on" · "failed" (last attempt errored).
let pushUiState = "unsupported";

function activeThemeKey() {
  const root = document.documentElement;
  const attr = root && typeof root.getAttribute === "function" ? root.getAttribute("data-theme") : null;
  return THEME_CHOICES.some(([key]) => key === attr) ? attr : "classic";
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
    </section>
    ${renderThemeChipsHtml()}
    ${renderAppIconPickerHtml()}
    ${renderAboutHtml()}`;
}

function rerenderSettingsSheet() {
  const body = document.getElementById("settingsBody");
  if (body) body.innerHTML = renderSettingsBodyHtml();
}

let _settingsSwipeBound = false;
let _settingsCloseTimer = null;
let _settingsSpringTimer = null;

function _resetSettingsSheetTransform() {
  if (_settingsCloseTimer) {
    clearTimeout(_settingsCloseTimer);
    _settingsCloseTimer = null;
  }
  if (_settingsSpringTimer) {
    clearTimeout(_settingsSpringTimer);
    _settingsSpringTimer = null;
  }
  const panel = document.getElementById("settingsPanel");
  const backdrop = document.querySelector("#settingsSheet .bal-backdrop");
  if (panel) {
    panel.style.transform = "";
    panel.style.transition = "";
  }
  if (backdrop) {
    backdrop.style.opacity = "";
    backdrop.style.transition = "";
  }
}

function bindSettingsSheetSwipe() {
  if (_settingsSwipeBound) return;
  const sheet = document.getElementById("settingsSheet");
  const panel = document.getElementById("settingsPanel");
  if (!sheet || !panel) return;
  _settingsSwipeBound = true;
  const backdrop = sheet.querySelector(".bal-backdrop");

  let startX = 0, startY = 0, startTime = 0, dy = 0;
  let tracking = false, dragging = false;

  panel.addEventListener("touchstart", e => {
    if (sheet.hidden || !e.touches || e.touches.length !== 1) return;
    if (_settingsSpringTimer) {
      clearTimeout(_settingsSpringTimer);
      _settingsSpringTimer = null;
    }
    const t = e.touches[0];
    const onHeader = !!(e.target && e.target.closest && e.target.closest(".set-grabber, .set-head"));
    const bodyEl = document.getElementById("settingsBody");
    const atTop = panel.scrollTop <= 0 && (!bodyEl || bodyEl.scrollTop <= 0);
    if (!onHeader && !atTop) return;
    startX = t.clientX;
    startY = t.clientY;
    startTime = Date.now();
    dy = 0;
    dragging = false;
    tracking = true;
  }, { passive: true });

  panel.addEventListener("touchmove", e => {
    if (!tracking || !e.touches || !e.touches.length) return;
    const t = e.touches[0];
    const deltaY = t.clientY - startY;
    const deltaX = Math.abs(t.clientX - startX);
    if (!dragging) {
      if (deltaY <= 8) return;
      if (deltaX > deltaY) { tracking = false; return; }
      dragging = true;
      panel.style.transition = "none";
      if (backdrop) backdrop.style.transition = "none";
    }
    if (e.cancelable && typeof e.preventDefault === "function") e.preventDefault();
    dy = Math.max(0, deltaY);
    panel.style.transform = `translateY(${dy}px)`;
    if (backdrop) {
      const ratio = Math.min(1, dy / 280);
      backdrop.style.opacity = String(Math.max(0.15, 1 - ratio * 0.75));
    }
  }, { passive: false });

  const finishSwipe = (cancelled = false) => {
    if (!tracking) return;
    tracking = false;
    if (!dragging) return;
    dragging = false;
    const elapsed = Math.max(1, Date.now() - startTime);
    const velocity = dy / elapsed;
    const shouldClose = !cancelled && (dy >= 72 || (dy >= 28 && velocity >= 0.45));
    if (shouldClose) {
      panel.style.transition = "transform 0.16s ease-out";
      panel.style.transform = "translateY(100%)";
      if (backdrop) {
        backdrop.style.transition = "opacity 0.16s ease-out";
        backdrop.style.opacity = "0";
      }
      _settingsCloseTimer = setTimeout(() => {
        _settingsCloseTimer = null;
        closeSettingsSheet();
      }, 150);
    } else {
      panel.style.transition = "transform 0.2s cubic-bezier(0.22, 1, 0.36, 1)";
      panel.style.transform = "translateY(0)";
      if (backdrop) {
        backdrop.style.transition = "opacity 0.2s ease";
        backdrop.style.opacity = "";
      }
      _settingsSpringTimer = setTimeout(() => {
        _settingsSpringTimer = null;
        if (!sheet.hidden) _resetSettingsSheetTransform();
      }, 210);
    }
  };

  panel.addEventListener("touchend", () => finishSwipe(false), { passive: true });
  panel.addEventListener("touchcancel", () => finishSwipe(true), { passive: true });
}

function openSettingsSheet() {
  const sheet = document.getElementById("settingsSheet");
  if (!sheet) return;
  triggerHaptic();
  bindSettingsSheetSwipe();
  _resetSettingsSheetTransform();
  rerenderSettingsSheet();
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
  const choice = THEME_CHOICES.find(([key]) => key === value) || THEME_CHOICES[0];
  const key = choice[0];
  if (typeof applySteerTheme === "function") applySteerTheme(key);
  try {
    if (key === "classic") localStorage.removeItem("steer_theme_v1");
    else localStorage.setItem("steer_theme_v1", key);
  } catch (_) {}
  document.querySelectorAll(".theme-chip").forEach(btn => {
    btn.setAttribute("aria-checked", btn.getAttribute("data-theme-key") === key ? "true" : "false");
  });
  const name = document.getElementById("themeActiveName");
  if (name) name.textContent = choice[2];
  triggerHaptic();
}
