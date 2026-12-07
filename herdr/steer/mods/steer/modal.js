// Modal lease for Steer dialogs (Quick Dump, Lightbox), published on shared("steer.modal").
//
// Herdr delivers keys.json `mod:steer` actions (`steer.back`, `steer.option_a`, ...) to every
// shown copy of the mod, so the Drawer / Mission Control behind an open Steer dialog would also
// back out or decide cards. A dialog claims a short non-secret lease ({ holder, role, until },
// rebuilt by steer_bus.sanitizeModal) on open, renews it while open, and clears it in close();
// the deck ignores triage actions while a valid lease exists. Expired or far-future leases are
// ignored, so a crashed dialog can never lock the deck for longer than MODAL_TTL_MS.

import { setShared, shared } from "herdr";
import { MODAL_KEY, MODAL_REFRESH_MS, makeModalLease, modalActive, modalHeldBy, newHolderId } from "./steer_bus.js";

export class ModalLease {
  constructor(role) {
    this.role = role;
    this.id = newHolderId();
    this.active = false;
  }

  claim(now = Date.now()) {
    const lease = makeModalLease(this.id, this.role, now);
    if (!lease) return false;
    try {
      setShared(MODAL_KEY, lease);
      this.active = true;
    } catch {
      this.active = false;
    }
    return this.active;
  }

  /** Claim now and renew every MODAL_REFRESH_MS while the dialog stays open. */
  start(view, cx) {
    if (!this.claim()) return;
    cx.timer.every(MODAL_REFRESH_MS, () => {
      if (!view.closed && this.active) this.claim();
    });
  }

  /** Clear the lease immediately, but only if it is still ours (another dialog may own it). */
  release() {
    if (!this.active) return;
    this.active = false;
    try {
      if (modalHeldBy(shared(MODAL_KEY), this.id)) setShared(MODAL_KEY, null);
    } catch {
      // The lease expires on its own after MODAL_TTL_MS.
    }
  }
}

/** True while another Steer dialog holds a valid modal lease. */
export function steerModalOpen(now = Date.now()) {
  try {
    return modalActive(shared(MODAL_KEY), now);
  } catch {
    return false;
  }
}
