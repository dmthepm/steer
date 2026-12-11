// HS72 (D93): apply the saved theme before first paint. Only allowlisted keys reach the DOM.
// HS328: three curated themes. Dither is the default and the tokens.css base; data-theme is always set so each
// theme's signature skin in components.css applies.
const STEER_THEMES = ["dither", "kyoto", "paper"];
const STEER_THEME_KEY = "steer_theme_v1";
// Retired keys map to their nearest survivor so a saved preference never falls back to a surprise.
const STEER_THEME_ALIASES = { classic: "dither", forest: "kyoto", ceramic: "paper" };
// [light, dark] status-bar colour for each theme; Kyoto is dark in both schemes.
const STEER_THEME_COLORS = {
  dither: ["#F4F1EA", "#0B0B0C"], kyoto: ["#121520", "#121520"], paper: ["#F5F0E6", "#191613"]
};
function steerThemeKey(value) {
  const key = Object.prototype.hasOwnProperty.call(STEER_THEME_ALIASES, value) ? STEER_THEME_ALIASES[value] : value;
  return STEER_THEMES.indexOf(key) === -1 ? "dither" : STEER_THEMES[STEER_THEMES.indexOf(key)];
}
function applySteerTheme(value) {
  const key = steerThemeKey(value);
  document.documentElement.setAttribute("data-theme", key);
  const colors = STEER_THEME_COLORS[key];
  const metas = document.querySelectorAll('meta[name="theme-color"]');
  for (let i = 0; i < metas.length; i++) {
    const dark = String(metas[i].getAttribute("media") || "").indexOf("dark") !== -1;
    metas[i].setAttribute("content", colors[dark ? 1 : 0]);
  }
  return key;
}
(function bootSteerTheme() {
  let saved = null;
  try { saved = localStorage.getItem(STEER_THEME_KEY); } catch (_) {}
  const key = applySteerTheme(saved);
  if (saved !== null && saved !== key) {
    // Rewrite a retired key to its survivor; drop anything else that is not on the allowlist.
    const aliased = Object.prototype.hasOwnProperty.call(STEER_THEME_ALIASES, saved);
    try {
      if (aliased) localStorage.setItem(STEER_THEME_KEY, key);
      else localStorage.removeItem(STEER_THEME_KEY);
    } catch (_) {}
  }
})();

// D212 / D225: calm cold boot. Keep the static light skeleton styled until cached or live state
// paints (see html.is-booting in components.css); the fail-safe ensures controls never stay locked.
const STEER_BOOT_FAILSAFE_MS = 1500;
let steerBootTimer = null;
function steerBootReveal() {
  if (steerBootTimer) { clearTimeout(steerBootTimer); steerBootTimer = null; }
  document.documentElement.classList.remove("is-booting");
}
(function bootSteerReveal() {
  document.documentElement.classList.add("is-booting");
  steerBootTimer = setTimeout(steerBootReveal, STEER_BOOT_FAILSAFE_MS);
})();

// D441: fast open. Ask for live state now (the first loadState() takes this answer) and hold the frame the
// deck last settled into so nothing moves when it paints. Bound to the auth epoch and device session at
// dispatch; a sign-out in any tab moves the epoch and discards it.
const STEER_BOOT_HINT_KEY = "steer_boot_v1";
const STEER_AUTH_EPOCH_KEY = "steer_auth_epoch";
let steerBootState = null;
(function bootSteerFast() {
  const root = document.documentElement;
  let preview = true;
  try { preview = /[?&]demo_view=skeleton\b/.test(location.search); } catch (_) {}
  let hint = null;
  try { hint = preview ? null : /^(\d{1,2}),([01])$/.exec(localStorage.getItem(STEER_BOOT_HINT_KEY) || ""); } catch (_) {}
  root.setAttribute("data-boot", hint ? (hint[2] === "1" ? "tags" : "plain") : "new");
  if (hint) root.style.setProperty("--boot-filters-h", hint[1] + "px");
  try {
    if (!preview && navigator.onLine !== false) {
      steerBootState = { epoch: localStorage.getItem(STEER_AUTH_EPOCH_KEY) || "", dev: localStorage.getItem("steer_session_v1") || "", res: fetch("/api/state") };
      steerBootState.res.catch(() => {});
    }
  } catch (_) {}
})();
