/* ---- D496: Catch me up waits in the shared 6s Undo window before anything is sent ----
 * It has one home: Playbooks > On demand > Catch Up > Run now (routines.js). One tap asks a workspace
 * orchestrator for a status-rollup card (per-workspace cooldown). The tap only
 * schedules the request through scheduleUndoable (undo.js): Undo puts the button back with nothing sent,
 * otherwise the POST goes out once when the window closes. A sign-in change drops it unsent.
 */
function catchupStatePwa(owner) {
  if (_catchupInFlight.has(owner)) return { cooling: true, pending: true, until: "", label: "Asking…" };
  return window.SteerCore.catchupButtonState(owner, catchupCooldowns);
}

function requestWorkspaceCatchup(ev, owner) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const own = typeof owner === "string" ? owner : "";  // exactly the workspace the button stands for; the server refuses any other spelling
  if (!own || _catchupInFlight.has(own)) return;
  const label = ownerName(own);
  triggerHaptic();
  if (typeof isDeviceOffline === "function" && isDeviceOffline()) { toast(`Offline — couldn't reach ${label}`, null, 3400); return; }
  // Only a real button is relabelled.
  const btn = ev?.currentTarget?.tagName === "BUTTON" ? ev.currentTarget : null, orig = btn ? btn.textContent : "";
  // This request's token: it frees only its own hold, never a newer request's for the same workspace.
  const tok = {}, free = () => _catchupInFlight.get(own) === tok && _catchupInFlight.delete(own);
  _catchupInFlight.set(own, tok);
  if (btn) { btn.disabled = true; btn.textContent = "Asking…"; }
  scheduleUndoable(`Asking ${label} to catch you up`, {
    onUndo: () => { free(); if (btn && btn.isConnected !== false) { btn.disabled = false; btn.textContent = orig; } },
    onDrop: free,
    onCommit: live => _sendWorkspaceCatchup(own, label, btn, orig, live, free),
  });
}

// live(): still the sign-in the tap was made under. A result heard after a change sets no cooldown, says
// nothing and reloads nothing; it only frees its own hold. Notes and errors wait behind a live Undo bar.
async function _sendWorkspaceCatchup(own, label, btn, orig, live, free) {
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), 10000) : null;
  let settled = false, err = null;
  try {
    const res = await fetch(`/api/workspace/${encodeURIComponent(own)}/catchup`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", keepalive: true,
      ...(ctrl ? { signal: ctrl.signal } : {}),
    });
    const data = (await res.json().catch(() => null)) || {};
    if (!live()) return;
    if (data && data.cooldown_until) catchupCooldowns = { ...catchupCooldowns, [own]: data.cooldown_until };
    if (res.status === 429) {
      undoNote(`Already asked ${label} · catch-up on its way`);
    } else if (!res.ok || data.ok !== true) {  // only Steer's own JSON acknowledgement counts
      throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { httpStatus: res.status });
    } else {
      const n = Array.isArray(data.waiting_codes) ? data.waiting_codes.length : 0;
      undoNote(n ? `Asked ${label} to catch you up on ${n} request${n === 1 ? "" : "s"}` : `Asked ${label} for a status card`);
    }
    settled = true;
  } catch (e) {
    err = e;
  } finally {
    if (timer) clearTimeout(timer);
    free();
  }
  if (!live()) return;
  if (err) undoNote(typeof formatCatchupError === "function" ? formatCatchupError(label, err) : `Couldn't ask ${label}`, 3400);
  if (btn && btn.isConnected !== false) {
    const done = settled && catchupStatePwa(own).cooling;
    btn.disabled = done; btn.textContent = done ? "✓ Requested" : orig;
  }
  if (settled) loadState(true).catch(() => {});
}
