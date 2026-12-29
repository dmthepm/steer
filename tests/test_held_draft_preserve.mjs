import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";
import * as core from "../shared/steer_core.js";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const API_JS = fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8");

test("HS267: Brain Dump preserves draft and warns for 6s when server returns status=held", async () => {
  const toasts = [];
  let clearCount = 0;
  let loadStateCount = 0;

  const inp = { value: "ops: password=hunter2", blur() {}, focus() {} };
  const btn = { disabled: false };

  const sandbox = {
    // state.js (D441): these pages are past their sign-in check, so nothing is read-only.
    steerOpenConfirmed: true, steerReadOnly: () => false, steerReadOnlyLabel: () => "", syncReadOnly() {},
    console, makeIdempotencyKey: () => "example-held-key",
    setTimeout,
    clearTimeout,
    LOCAL_OWNER: "ops",
    WORKSPACE_LIST: [{ id: "ops", label: "System", kind: "system" }],
    dumpOwnerUserSet: true,
    SteerCore: core,
    UNDO_WINDOW_SECONDS: 12,
    UNDO_WINDOW_MS: 12000,
    demoMode: false,
    composerExpanded: false,
    selectedDumpOwner: "ops",
    dumpAttachments: [{ name: "shot.png", mime: "image/png", data_b64: "AAAA" }],
    dumpLinks: ["https://example.com"],
    document: {
      getElementById(id) {
        if (id === "dumpInput") return inp;
        if (id === "dumpBtn") return btn;
        return null;
      },
    },
    isDeviceOffline: () => false, linkIsDown: () => false, SEND_LIMIT_MS: 8000, fetchWithin: (url, opts) => sandbox.fetch(url, opts),
    hasExplicitDumpOwner: () => true,
    operatorTextTooLong: () => false,
    getExplicitOwnerPrefixRe: () => /^[a-z]+:\s*/i,
    triggerHaptic: () => {},
    renderDumpAttachments: () => { clearCount += 1; },
    syncComposer: () => {},
    loadState: async () => { loadStateCount += 1; },
    toast: (msg, _cb, ms) => { toasts.push({ msg, ms }); },
    showUndoToast: () => { throw new Error("should not show undo toast on held"); },
    fetch: async () => ({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ status: "held", route_method: "credential_hold", reason: "credential_keyword" }),
    }),
  };
  sandbox.window = sandbox;
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, "static/js/dump_delivery.js"), "utf8"), sandbox);
  vm.runInNewContext(API_JS, sandbox, { filename: "api.js" });

  await sandbox.submitDump();

  assert.equal(inp.value, "ops: password=hunter2", "draft text must stay in composer on credential_hold");
  assert.equal(sandbox.dumpAttachments.length, 1, "attachments must not be wiped on credential_hold");
  assert.equal(sandbox.dumpLinks.length, 1, "links must not be wiped on credential_hold");
  assert.equal(clearCount, 0, "clearComposer must not run on credential_hold");
  assert.equal(loadStateCount, 0, "must not reload state over held draft");
  assert.equal(toasts.length, 1);
  assert.match(toasts[0].msg, /Held:.*draft kept/i);
  assert.equal(toasts[0].ms, 6000);
  assert.equal(btn.disabled, false);
});

// Held follow-up draft preservation (keeps its draft in the card's reply dock and warns for 6s) lives with
// the reply dock in tests/test_reply_dock_ui.mjs.
