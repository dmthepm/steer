// Single-poller discipline for Steer views (blueprint §1 "Cross-Mod Coordination").
//
// Herdr keeps hidden stack children alive, so the Steer layout holds two live copies of this
// mod: `steer-drawer` (role "drawer", in the right panel) and `triage-steer` (role "mission",
// in Mission Control). Only the copy that is on screen polls:
//   GET /api/state every pollMs (8s default) and GET /api/system on boot and every 45s,
// and nothing polls while the window is hidden (window()?.visible === false).
//
// Coordination uses one non-secret lease in shared("steer.poller") = { holder, role, until, seq }:
// an opaque random instance id, the holder's role, an expiry time, and a change counter. When a
// view mutates state (or the holder sees fresh state), it bumps `seq`; the other views resync
// once when they notice, instead of polling on their own.

import { layout, setShared, shared, window as appWindow } from "herdr";
import {
  POLLER_KEY,
  bumpLeaseSeq,
  isSteerLayout,
  leaseDecision,
  newHolderId,
  roleVisible,
  sanitizeLease,
} from "./steer_bus.js";

export const SYSTEM_POLL_MS = 45000;
export const LEASE_TTL_FACTOR = 3;

function readLayout() {
  try {
    return layout();
  } catch {
    return null;
  }
}

export function readLease() {
  try {
    return sanitizeLease(shared(POLLER_KEY));
  } catch {
    return sanitizeLease(null);
  }
}

function writeLease(lease) {
  try {
    setShared(POLLER_KEY, sanitizeLease(lease));
  } catch {
    // Older Herdr builds without shared(): every view simply polls on its own timer.
  }
}

export class SteerPoller {
  constructor(view, { rand = Math.random } = {}) {
    this.view = view;
    this.id = newHolderId(rand);
    this.started = false;
    this.resumeDue = false;
    this.wakeScheduled = false;
    this.wasOnScreen = null;
    this.seenSeq = readLease().seq;
    this.lastSystemAt = 0;
    this.lastStateSig = "";
    this.polledOnce = false;
  }

  /** Does this copy hold the single-poller lease right now? */
  holdsLease() {
    return readLease().holder === this.id;
  }

  /** Is the other Steer role on screen in the Steer layout (so it keeps the Dock badge live)? */
  siblingOnScreen() {
    const tree = readLayout();
    if (!isSteerLayout(tree)) return false;
    const other = this.view.role === "mission" ? "drawer" : "mission";
    return roleVisible(tree, other);
  }

  /** Is this view's block on screen right now (layout stack + panel visibility)? */
  onScreen() {
    const role = this.view.role;
    if (role !== "drawer" && role !== "mission") return false;
    return roleVisible(readLayout(), role);
  }

  windowHidden() {
    return appWindow()?.visible === false;
  }

  start(cx) {
    if (this.started) return;
    this.started = true;
    cx.timer.every(this.view.pollMs, (cx) => {
      this.tick(cx);
      // HS622: expiry runs on the clock, not on a request finishing (a held poll must still blank).
      if (typeof this.view.hostAgeTick === "function") this.view.hostAgeTick(cx);
    });
  }

  /** One timer tick: poll only when visible and holding (or claiming) the lease. */
  tick(cx, { force = false } = {}) {
    const v = this.view;
    if (v.closed || v.showSetup || !v.config) return false;
    if (this.windowHidden()) {
      this.resumeDue = true;
      return false;
    }
    const tree = readLayout();
    const visible = v.role === "drawer" || v.role === "mission" ? roleVisible(tree, v.role) : false;
    const now = Date.now();
    const cur = readLease();
    const decision = leaseDecision({
      lease: cur,
      selfId: this.id,
      role: v.role,
      visible,
      roleVisible: (r) => roleVisible(tree, r),
      now,
      ttlMs: v.pollMs * LEASE_TTL_FACTOR,
    });
    if (!decision.poll && !(force && visible)) return false;
    if (decision.claim) writeLease(decision.lease);
    this.seenSeq = Math.max(this.seenSeq, decision.lease.seq);
    this.polledOnce = true;
    v.refresh(cx);
    // /api/system on boot and every 45s while visible (PWA parity), so the sysLevel dot in the
    // top bar and the quiet strip's Incident Watch alerts stay live without opening System.
    if (typeof v.loadSystem === "function" && now - this.lastSystemAt >= SYSTEM_POLL_MS) {
      this.lastSystemAt = now;
      v.loadSystem(cx, { refresh: false });
    }
    return true;
  }

  /**
   * Called from render() with its cx: never polls or writes here, only schedules one deferred
   * tick when the view just came on screen, the window came back, or another view announced
   * a change (lease seq moved).
   */
  noteRender(cx) {
    if (!this.started || this.view.closed) return;
    const hidden = this.windowHidden();
    const visible = !hidden && this.onScreen();
    const lease = readLease();
    // A copy that was hidden at boot (or never rendered while hidden) loads on first show.
    const cameOnScreen = visible && (this.wasOnScreen === false || !this.polledOnce);
    const resumed = visible && this.resumeDue;
    const changed = visible && lease.seq > this.seenSeq;
    this.wasOnScreen = visible;
    if (!(cameOnScreen || resumed || changed) || this.wakeScheduled) return;
    this.wakeScheduled = true;
    cx.timer.after(1, (cx) => {
      this.wakeScheduled = false;
      this.resumeDue = false;
      this.seenSeq = Math.max(this.seenSeq, readLease().seq);
      this.tick(cx, { force: true });
    });
  }

  /** After a mutation in this view: tell the other Steer views to resync once. */
  announceChange() {
    const next = bumpLeaseSeq(readLease());
    this.seenSeq = next.seq;
    writeLease(next);
  }

  /** After fresh state: only the lease holder announces real changes (no echo loops). */
  noteFreshState(sig) {
    const changed = Boolean(this.lastStateSig) && sig !== this.lastStateSig;
    this.lastStateSig = sig;
    if (changed && readLease().holder === this.id) this.announceChange();
    return changed;
  }

  /** Drop the lease on close so the other view can take over immediately. */
  release() {
    const cur = readLease();
    if (cur.holder === this.id) writeLease({ ...cur, holder: "", role: "", until: 0 });
  }
}

/** Compact, non-secret signature of a /api/state payload (codes + revisions + shelf sizes). */
export function stateSignature(v) {
  const codes = (list) => (Array.isArray(list) ? list : []).map((i) => `${i?.code || ""}:${i?.revision_count ?? ""}:${i?.status || ""}`).join(",");
  return [codes(v.items), codes(v.parkedActions), codes(v.waiting), codes(v.snoozed), JSON.stringify(v.releaseUpdate || null)].join("|");
}
