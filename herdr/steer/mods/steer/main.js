// Steer — Native GPUI Decision Deck Mod for Herdr Desktop.
// Follows official Herdr protocols: checking() guard, window()?.visible polling pause/resume,
// 100% theme() tokens, zero module-scope side effects, never holds cx across callbacks.

import { View, div } from "gpui-kit";
import { h_flex, v_flex, InputState, ScrollHandle } from "gpui-base";
import { checking, nextCommand, notify, setBadge, theme, window as appWindow } from "herdr";
import {
  DEFAULT_DEMO_URL,
  DEFAULT_POLL_MS,
  loadConfig,
  resolveToken,
  saveConfig,
  saveToken,
  validateServerUrl,
  validateTokenValue,
} from "./auth.js";
import { createClient } from "./api.js";
import { renderCard, renderDetailView, renderSetupView, renderShelves } from "./cards.js";
import {
  actionButton,
  copyToClipboard,
  iconBtn,
  semanticColors,
  tint,
  workspaceLabel,
} from "./ui.js";

const UNDO_WINDOW_MS = 6000;
const COPY_FEEDBACK_MS = 1800;

function readLocalText(key) {
  try {
    if (typeof localStorage === "undefined") return "";
    return String(localStorage.getItem(key) || "");
  } catch {
    return "";
  }
}

function writeLocalText(key, val) {
  try {
    if (typeof localStorage === "undefined") return;
    if (val) localStorage.setItem(key, val);
    else localStorage.removeItem(key);
  } catch {
    // Ignore storage errors.
  }
}

export default class SteerMod extends View {
  init(_props, cx) {
    this.closed = false;
    this.loading = false;
    this.pollInFlight = false;
    this.resumeDue = false;
    this.pollMs = DEFAULT_POLL_MS;
    this.timerStarted = false;

    this.config = null;
    this.token = null;
    this.tokenSource = "none";

    this.items = [];
    this.parkedActions = [];
    this.waiting = [];
    this.snoozed = [];
    this.workspaces = [];
    this.activeOwner = "all";
    this.lastSyncedAt = null;
    this.error = "";

    this.detailCode = null;
    this.detailItem = null;
    this.replyOpenCode = null;
    this.snoozeOpenCode = null;
    this.busyCode = null;
    this.copiedKey = null;
    this.undoBanner = null;
    this.undoSeq = 0;

    this.shelves = { parked: true, waiting: false, snoozed: false };
    this.showSetup = false;
    this.savingSetup = false;
    this.setupError = "";

    this.focusHandle = cx.focus_handle();
    this.scrollHandle = ScrollHandle.new();
    this.replyInput = InputState.new({ value: "", placeholder: "Write a reply or steer note..." });
    this.setupUrlInput = InputState.new({ value: "", placeholder: "https://steer.example.ts.net or http://127.0.0.1:8765" });
    this.setupTokenInput = InputState.new({ value: "", placeholder: "Paste bearer token (optional for --demo)" });

    // Official Herdr check guard: never run timers, exec, or network calls during `herdr-app check`.
    if (checking()) return;

    // Listen for focus and palette commands (`steer.refresh`, `focus`).
    cx.spawn(async (cx) => {
      while (!this.closed) {
        const cmd = await nextCommand();
        if (this.closed) break;
        if (cmd === "focus") {
          this.focusHandle.focus();
          cx.notify();
        } else if (cmd === "refresh") {
          this.refresh(cx);
        }
      }
    });

    this.bootstrap(cx);
  }

  async close(_cx) {
    this.closed = true;
    try {
      setBadge(null);
    } catch {
      // Ignore badge clear failures on shutdown.
    }
  }

  bootstrap(cx) {
    cx.spawn(async (cx) => {
      const cfg = await loadConfig();
      if (this.closed) return;
      if (!cfg) {
        this.showSetup = true;
        cx.notify();
        return;
      }
      this.config = cfg;
      this.pollMs = cfg.poll_ms || DEFAULT_POLL_MS;
      this.setupUrlInput.set_value(cfg.url);

      const resolved = await resolveToken(cfg);
      if (this.closed) return;
      this.token = resolved.token;
      this.tokenSource = resolved.source;

      if (!this.token && !cfg.demo) {
        this.showSetup = true;
        this.setupError = "No bearer token found in OS keyring or token file. Paste a token or connect to local --demo.";
        cx.notify();
        return;
      }

      this.startPolling(cx);
      this.refresh(cx);
    });
  }

  startPolling(cx) {
    if (this.timerStarted || checking()) return;
    this.timerStarted = true;
    cx.timer.every(this.pollMs, (cx) => {
      if (this.closed || this.showSetup || !this.config) return;
      if (appWindow()?.visible === false) {
        this.resumeDue = true;
        return;
      }
      this.refresh(cx);
    });
  }

  client() {
    if (!this.config?.url) return null;
    return createClient({ url: this.config.url, token: this.token });
  }

  updateBadge() {
    try {
      const count = Array.isArray(this.items) ? this.items.length : 0;
      setBadge(count > 0 ? String(count) : null);
    } catch {
      // Non-macOS platforms ignore setBadge.
    }
  }

  refresh(cx) {
    if (this.closed || this.pollInFlight || !this.config) return;
    const api = this.client();
    if (!api) return;
    this.pollInFlight = true;
    this.loading = true;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const deck = await api.getDeck();
        if (this.closed) return;
        this.items = Array.isArray(deck?.items) ? deck.items : [];
        this.parkedActions = Array.isArray(deck?.parked_actions) ? deck.parked_actions : [];
        this.waiting = Array.isArray(deck?.waiting) ? deck.waiting : [];
        this.snoozed = Array.isArray(deck?.snoozed) ? deck.snoozed : [];
        this.workspaces = Array.isArray(deck?.config?.workspaces) ? deck.config.workspaces : [];
        this.error = "";
        this.lastSyncedAt = new Date().toISOString();

        // Keep active workspace filter valid when counts drop to zero.
        if (this.activeOwner !== "all" && !this.items.some((i) => i.owner === this.activeOwner)) {
          this.activeOwner = "all";
        }
        this.updateBadge();

        // Refresh open Detail card if still viewing one.
        if (this.detailCode) {
          try {
            const full = await api.getItem(this.detailCode);
            if (!this.closed && full) this.detailItem = full;
          } catch {
            // Keep existing detail snapshot if transient fetch fails.
          }
        }
      } catch (err) {
        if (this.closed) return;
        if (err?.isAuth) {
          this.showSetup = true;
          this.setupError = err.message || "Authentication required.";
        } else {
          this.error = err?.message || "Could not sync with Steer.";
        }
      } finally {
        this.pollInFlight = false;
        this.loading = false;
        if (!this.closed) cx.notify();
      }
    });
  }

  openDetail(code, cx) {
    this.detailCode = code;
    this.detailItem = this.findLocalItem(code);
    this.snoozeOpenCode = null;
    cx.notify();

    const api = this.client();
    if (!api) return;
    cx.spawn(async (cx) => {
      try {
        const full = await api.getItem(code);
        if (!this.closed && this.detailCode === code && full) {
          this.detailItem = full;
          cx.notify();
        }
      } catch {
        // Keep local item preview.
      }
    });
  }

  closeDetail(cx) {
    this.detailCode = null;
    this.detailItem = null;
    this.closeReply(cx);
    cx.notify();
  }

  findLocalItem(code) {
    return this.items.find((i) => i.code === code)
      || this.parkedActions.find((i) => i.code === code)
      || this.snoozed.find((i) => i.code === code)
      || this.waiting.find((i) => i.code === code)
      || null;
  }

  openReply(code, cx) {
    if (this.replyOpenCode === code) {
      this.closeReply(cx);
      return;
    }
    if (this.replyOpenCode) {
      writeLocalText(`steer:reply-draft:${this.replyOpenCode}`, this.replyInput.value());
    }
    this.replyOpenCode = code;
    this.snoozeOpenCode = null;
    const draft = readLocalText(`steer:reply-draft:${code}`);
    this.replyInput.set_value(draft);
    if (typeof this.replyInput.focus === "function") this.replyInput.focus();
    cx.notify();
  }

  closeReply(cx) {
    if (this.replyOpenCode) {
      writeLocalText(`steer:reply-draft:${this.replyOpenCode}`, this.replyInput.value());
    }
    this.replyOpenCode = null;
    cx.notify();
  }

  submitReply(item, decisionKind, cx) {
    const note = this.replyInput.value().trim();
    if (!note) return;
    writeLocalText(`steer:reply-draft:${item.code}`, "");
    this.replyInput.set_value("");
    this.replyOpenCode = null;
    this.handleDecide(item, decisionKind, note, cx);
  }

  toggleSnooze(code, cx) {
    this.snoozeOpenCode = this.snoozeOpenCode === code ? null : code;
    this.replyOpenCode = null;
    cx.notify();
  }

  toggleShelf(key, cx) {
    this.shelves[key] = !this.shelves[key];
    cx.notify();
  }

  handleCopy(copyKey, text, cx) {
    cx.spawn(async (cx) => {
      const ok = await copyToClipboard(text, cx);
      if (this.closed || !ok) return;
      this.copiedKey = copyKey;
      cx.notify();
      cx.timer.after(COPY_FEEDBACK_MS, (cx) => {
        if (!this.closed && this.copiedKey === copyKey) {
          this.copiedKey = null;
          cx.notify();
        }
      });
    });
  }

  showUndo(code, decisionId, label, cx) {
    const seq = ++this.undoSeq;
    this.undoBanner = { code, decisionId, label, seq };
    cx.notify();
    cx.timer.after(UNDO_WINDOW_MS, (cx) => {
      if (!this.closed && this.undoBanner && this.undoBanner.seq === seq) {
        this.undoBanner = null;
        cx.notify();
      }
    });
  }

  handleDecide(item, decision, note, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await api.decide({
          code: item.code,
          decision,
          note,
          delaySeconds: 6,
          expectedRevision: Number.isInteger(item.revision_count) ? item.revision_count : null,
        });
        if (this.closed) return;
        this.busyCode = null;
        this.snoozeOpenCode = null;
        if (this.detailCode === item.code) {
          this.detailCode = null;
          this.detailItem = null;
        }
        const decId = res?.decision_id || res?.item?.decision_id || "";
        if (decId) {
          const verb = decision === "done" ? "Marked done" : decision === "ack" ? "Dismissed" : decision === "steer" ? "Reply sent" : "Recorded";
          this.showUndo(item.code, decId, `${verb} (${item.code})`, cx);
        }
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.handleMutationError(err, "Action failed.", cx);
      }
    });
  }

  handleUndo(cx) {
    const banner = this.undoBanner;
    const api = this.client();
    if (!banner || !api) return;
    this.undoBanner = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.undo({ code: banner.code, decisionId: banner.decisionId });
        if (!this.closed) this.refresh(cx);
      } catch (err) {
        if (!this.closed) {
          this.error = err?.message || "Could not undo.";
          cx.notify();
        }
      }
    });
  }

  handleParkAction(item, parked, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.parkAction({ code: item.code, parked });
        if (this.closed) return;
        this.busyCode = null;
        if (parked) this.shelves.parked = true;
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Could not update action shelf.";
        cx.notify();
      }
    });
  }

  handleSnooze(item, preset, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    this.snoozeOpenCode = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.snooze({ code: item.code, preset });
        if (this.closed) return;
        this.busyCode = null;
        if (this.detailCode === item.code) {
          this.detailCode = null;
          this.detailItem = null;
        }
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Snooze failed.";
        cx.notify();
      }
    });
  }

  handleUnsnooze(item, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.unsnooze({
          code: item.code,
          expectedSnoozedUntil: item.snoozed_until || null,
          expectedSnoozeToken: item.snooze_token || null,
        });
        if (this.closed) return;
        this.busyCode = null;
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Wake failed.";
        cx.notify();
      }
    });
  }

  handleNudgeWaiting(code, cx) {
    const api = this.client();
    if (!api) return;
    this.busyCode = code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.nudgeWaiting({ code });
        if (this.closed) return;
        this.busyCode = null;
        notify({ title: "Steer", body: `Nudged ${code}`, level: "info", timeout: 2500 });
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Nudge failed.";
        cx.notify();
      }
    });
  }

  handleDismissWaiting(code, cx) {
    const api = this.client();
    if (!api) return;
    this.busyCode = code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.dismissWaiting({ code });
        if (this.closed) return;
        this.busyCode = null;
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Dismiss failed.";
        cx.notify();
      }
    });
  }

  handleAlertCloseout(item, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.requestAlertCloseout({ code: item.code });
        if (this.closed) return;
        this.busyCode = null;
        notify({ title: "Steer", body: `Requested Sentry closeout for ${item.code}`, level: "info", timeout: 3000 });
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Closeout request failed.";
        cx.notify();
      }
    });
  }

  handleMutationError(err, fallback, cx) {
    if (err?.isAuth) {
      this.showSetup = true;
      this.setupError = err.message || "Authentication required.";
    } else {
      this.error = err?.message || fallback;
    }
    cx.notify();
  }

  handleSaveSetup(cx) {
    const rawUrl = this.setupUrlInput.value().trim();
    const rawTok = this.setupTokenInput.value().trim();
    const uv = validateServerUrl(rawUrl);
    if (!uv.ok) {
      this.setupError = uv.error;
      cx.notify();
      return;
    }
    if (rawTok) {
      const tv = validateTokenValue(rawTok);
      if (!tv.ok) {
        this.setupError = tv.error;
        cx.notify();
        return;
      }
    }
    this.savingSetup = true;
    this.setupError = "";
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        let tokenToUse = rawTok;
        const prevUv = this.config?.url ? validateServerUrl(this.config.url) : null;
        const sameOrigin = Boolean(prevUv?.ok && prevUv.canonicalOrigin === uv.canonicalOrigin);
        if (!tokenToUse) {
          const existing = await resolveToken({
            url: uv.url,
            demo: false,
            token_file: sameOrigin ? (this.config?.token_file || "") : "",
            token_origin: sameOrigin ? (this.config?.token_origin || "") : "",
          });
          tokenToUse = existing.token || "";
          if (!tokenToUse) {
            if (this.closed) return;
            this.savingSetup = false;
            this.setupError = "Enter a bearer token for this server.";
            cx.notify();
            return;
          }
        }
        const probe = createClient({ url: uv.url, token: tokenToUse });
        const cfgResp = await probe.getConfig();
        if (this.closed) return;
        const isDemo = Boolean(cfgResp?.demo_mode) && uv.isLoopback;

        if (rawTok) {
          const savedTok = await saveToken(uv.url, rawTok);
          if (!savedTok.ok) {
            this.savingSetup = false;
            this.setupError = savedTok.error || "Could not store bearer token.";
            cx.notify();
            return;
          }
          this.tokenSource = savedTok.source;
        }
        const savedCfg = await saveConfig({
          url: uv.url,
          demo: isDemo,
          poll_ms: this.pollMs,
          token_file: (!rawTok && sameOrigin) ? (this.config?.token_file || "") : "",
          token_origin: (!rawTok && sameOrigin) ? (this.config?.token_origin || "") : "",
        });
        if (!savedCfg.ok) {
          this.savingSetup = false;
          this.setupError = savedCfg.error || "Could not save steer.json.";
          cx.notify();
          return;
        }
        this.config = savedCfg.config;
        this.token = tokenToUse;
        this.setupTokenInput.set_value("");
        this.savingSetup = false;
        this.showSetup = false;
        this.error = "";
        this.startPolling(cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.savingSetup = false;
        this.setupError = err?.message || "Connection test failed.";
        cx.notify();
      }
    });
  }

  handleConnectDemo(cx) {
    this.setupUrlInput.set_value(DEFAULT_DEMO_URL);
    this.setupTokenInput.set_value("");
    this.savingSetup = true;
    this.setupError = "";
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const probe = createClient({ url: DEFAULT_DEMO_URL, token: null });
        await probe.getConfig();
        if (this.closed) return;
        const saved = await saveConfig({ url: DEFAULT_DEMO_URL, demo: true, poll_ms: this.pollMs });
        if (!saved.ok) throw new Error(saved.error);
        this.config = saved.config;
        this.token = null;
        this.tokenSource = "demo";
        this.savingSetup = false;
        this.showSetup = false;
        this.error = "";
        this.startPolling(cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.savingSetup = false;
        this.setupError = err?.message || "Start Steer with `--demo` on http://127.0.0.1:8765 first.";
        cx.notify();
      }
    });
  }

  renderHeader(t, sc) {
    const openCount = this.items.length;
    const statusColor = this.error ? sc.alertUrgent : openCount > 0 ? t.accent : (t.done || t.muted);
    const statusText = this.error ? "Offline" : openCount > 0 ? `${openCount} open` : "All clear";

    return h_flex()
      .w_full()
      .px(12)
      .py(9)
      .items_center()
      .justify_between()
      .border_b(1)
      .border_color(t.border)
      .bg(t.chrome || t.surface)
      .flex_none()
      .child(
        h_flex()
          .items_center()
          .gap(8)
          .child(div().text_size(14).font_bold().text_color(t.foreground).child("Steer"))
          .child(
            h_flex()
              .items_center()
              .gap(5)
              .px(7)
              .py(2)
              .rounded(99)
              .bg(tint(statusColor, "20"))
              .child(div().size(6).rounded(99).bg(statusColor))
              .child(div().text_size(11).font_semibold().text_color(statusColor).child(statusText)),
          ),
      )
      .child(
        h_flex()
          .items_center()
          .gap(4)
          .child(
            iconBtn(t, {
              id: "steer-refresh-btn",
              icon: "refresh",
              color: this.loading ? t.accent : t.muted,
              onClick: (_e, cx) => this.refresh(cx),
            }),
          )
          .child(
            iconBtn(t, {
              id: "steer-settings-btn",
              icon: "gear",
              color: this.showSetup ? t.accent : t.muted,
              onClick: (_e, cx) => {
                this.showSetup = !this.showSetup;
                this.setupError = "";
                if (this.config?.url) this.setupUrlInput.set_value(this.config.url);
                cx.notify();
              },
            }),
          ),
      );
  }

  renderFilters(t) {
    const owners = [...new Set(this.items.map((i) => i.owner).filter(Boolean))];
    if (owners.length <= 1) return null;
    const keys = ["all", ...owners];
    return h_flex()
      .w_full()
      .px(10)
      .pt(8)
      .gap(5)
      .flex_wrap()
      .flex_none()
      .children(
        keys.map((key) => {
          const active = this.activeOwner === key;
          const count = key === "all" ? this.items.length : this.items.filter((i) => i.owner === key).length;
          const label = key === "all" ? `All · ${count}` : `${workspaceLabel(key, this.workspaces)} · ${count}`;
          return h_flex()
            .id(`steer-filter-${key}`)
            .px(8)
            .py(3)
            .rounded(99)
            .bg(active ? tint(t.accent, "24") : t.raised)
            .border_1()
            .border_color(active ? t.accent : t.border)
            .cursor_pointer()
            .on_click((_e, cx) => {
              this.activeOwner = key;
              cx.notify();
            })
            .child(div().text_size(11).font_semibold().text_color(active ? t.accent : t.muted).child(label));
        }),
      );
  }

  render(cx) {
    // Visibility resume: if polls were skipped while window was hidden, sync immediately on reappear.
    if (this.resumeDue && !checking() && appWindow()?.visible !== false) {
      this.resumeDue = false;
      this.refresh(cx);
    }

    const t = theme();
    const sc = semanticColors(t);
    const visibleItems = this.activeOwner === "all"
      ? this.items
      : this.items.filter((i) => i.owner === this.activeOwner);

    const root = v_flex()
      .id("steer-root")
      .size_full()
      .min_h(0)
      .bg(t.surface)
      .text_color(t.foreground)
      .track_focus(this.focusHandle)
      .on_key_down((e, cx) => {
        if (e?.key === "escape" && this.detailCode) {
          this.closeDetail(cx);
        }
      })
      .child(this.renderHeader(t, sc));

    if (this.undoBanner) {
      root.child(
        h_flex()
          .w_full()
          .px(12)
          .py(7)
          .items_center()
          .justify_between()
          .gap(8)
          .bg(tint(t.accent, "20"))
          .border_b(1)
          .border_color(tint(t.accent, "55"))
          .flex_none()
          .child(div().text_size(11.5).font_semibold().text_color(t.foreground).truncate().child(this.undoBanner.label))
          .child(
            actionButton(t, {
              id: "steer-undo-btn",
              label: "Undo",
              variant: "primary",
              onClick: (_e, cx) => this.handleUndo(cx),
            }),
          ),
      );
    }

    if (this.error && !this.showSetup) {
      root.child(
        h_flex()
          .w_full()
          .px(12)
          .py(6)
          .items_center()
          .justify_between()
          .gap(8)
          .bg(tint(sc.alertUrgent, "1c"))
          .border_b(1)
          .border_color(tint(sc.alertUrgent, "44"))
          .flex_none()
          .child(div().flex_1().min_w(0).text_size(11).text_color(sc.alertUrgent).truncate().child(this.error))
          .child(
            actionButton(t, {
              id: "steer-retry-btn",
              label: "Retry",
              variant: "danger",
              onClick: (_e, cx) => this.refresh(cx),
            }),
          ),
      );
    }

    if (!this.showSetup && !this.detailCode) {
      const filters = this.renderFilters(t);
      if (filters) root.child(filters);
    }

    const scrollBody = v_flex()
      .id("steer-scroll")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(10)
      .gap(10)
      .overflow_y_scrollbar()
      .track_scroll(this.scrollHandle);

    if (checking()) {
      scrollBody.child(
        v_flex()
          .p(14)
          .gap(4)
          .rounded(9)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(div().text_size(13).font_semibold().text_color(t.foreground).child("Steer Decision Deck"))
          .child(div().text_size(11.5).text_color(t.muted).child("Ready to connect.")),
      );
    } else if (this.showSetup) {
      scrollBody.child(renderSetupView(this, t));
    } else if (this.detailCode && this.detailItem) {
      const isParked = Boolean(
        this.detailItem.parked || this.parkedActions.some((p) => p.code === this.detailCode),
      );
      scrollBody.child(
        renderDetailView(this, t, this.detailItem, {
          workspaces: this.workspaces,
          isParked,
        }),
      );
    } else {
      if (visibleItems.length) {
        scrollBody.children(
          visibleItems.map((item) =>
            renderCard(this, t, item, { workspaces: this.workspaces, isParked: false }),
          ),
        );
      } else {
        scrollBody.child(
          v_flex()
            .p(16)
            .gap(4)
            .items_center()
            .rounded(9)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .child(div().text_size(13).font_semibold().text_color(t.foreground).child("All clear"))
            .child(div().text_size(11.5).text_color(t.muted).child("No open decisions, actions, or alerts right now.")),
        );
      }

      const shelves = renderShelves(this, t, {
        parkedActions: this.parkedActions,
        waiting: this.waiting,
        snoozed: this.snoozed,
        workspaces: this.workspaces,
      });
      if (shelves) scrollBody.child(shelves);
    }

    return root.child(scrollBody);
  }
}
