/* The strip opens the pinned approval. Only that card can authorize an update. */
let releaseUpdate = null;
let releaseDismissBusy = false;
function ingestReleaseUpdate(raw) {
  releaseUpdate = window.SteerCore.releaseStripModel(raw);
  renderReleaseStrip();
}
function renderReleaseStrip() {
  const host = document.getElementById("releaseStrip");
  if (!host) return;
  host.hidden = !releaseUpdate;
  host.innerHTML = releaseUpdate ? `<div class="offline-bar release-bar"><span class="offline-dot" aria-hidden="true"></span><span class="offline-text">${esc(releaseUpdate.label)}</span><button type="button" class="offline-sync-btn" data-release-open>Update</button><button type="button" class="release-dismiss" data-release-dismiss aria-label="Dismiss this update" ${releaseDismissBusy ? 'disabled' : ''}>×</button></div>` : "";
}
document.getElementById("releaseStrip")?.addEventListener("click", async (event) => {
  if (!releaseUpdate) return;
  if (event.target.closest("[data-release-open]")) return openDetail(releaseUpdate.code);
  if (!event.target.closest("[data-release-dismiss]") || releaseDismissBusy) return;
  releaseDismissBusy = true;
  const tag = releaseUpdate.tag;
  renderReleaseStrip();
  try {
    const res = await fetch("/api/release-strip/dismiss", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tag })
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (releaseUpdate?.tag === tag) releaseUpdate = null;
    renderReleaseStrip();
    loadState(true);
  } catch (e) {
    toast("Could not dismiss update: " + e.message);
  } finally {
    releaseDismissBusy = false;
    renderReleaseStrip();
  }
});
