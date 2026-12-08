// HS72 (D93): apply the saved theme before first paint. Only allowlisted keys reach the DOM.
const STEER_THEMES = ["classic", "forest", "kyoto", "paper", "ceramic", "dither"];
const STEER_THEME_KEY = "steer_theme_v1";
// [light, dark] status-bar colour for each theme; Forest and Kyoto are dark in both schemes.
// Dither pairs Riso paper (light) with Carbon (dark).
const STEER_THEME_COLORS = {
  classic: ["#FAF7F2", "#111110"], forest: ["#0F1916", "#0F1916"], kyoto: ["#121520", "#121520"],
  paper: ["#F5F0E6", "#191613"], ceramic: ["#FBF6EF", "#1B1614"], dither: ["#F4F1EA", "#0B0B0C"]
};
function steerThemeKey(value) {
  return STEER_THEMES.indexOf(value) === -1 ? "classic" : STEER_THEMES[STEER_THEMES.indexOf(value)];
}
function applySteerTheme(value) {
  const key = steerThemeKey(value);
  const root = document.documentElement;
  if (key === "classic") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", key);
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
    try { localStorage.removeItem(STEER_THEME_KEY); } catch (_) {}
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
