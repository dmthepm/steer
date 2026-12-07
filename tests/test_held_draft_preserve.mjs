import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import vm from "node:vm";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const API_JS = fs.readFileSync(path.join(ROOT, "static/js/api.js"), "utf8");

test("HS267: Brain Dump preserves draft and warns for 6s when server returns status=held", async () => {
  const toasts = [];
  let clearCount = 0;
  let loadStateCount = 0;

  const inp = { value: "ops: password=hunter2", blur() {}, focus() {} };
  const btn = { disabled: false };

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    LOCAL_OWNER: "ops",
    UNDO_WINDOW_SECONDS: 6,
    UNDO_WINDOW_MS: 6000,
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
    isDeviceOffline: () => false,
    hasExplicitDumpOwner: () => true,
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

test("HS267: Follow-up preserves draft and warns for 6s when server returns status=held", async () => {
  const toasts = [];
  const listeners = new Map();
  const noopEl = (extra = {}) => ({
    value: "",
    disabled: false,
    hidden: false,
    innerHTML: "",
    style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    addEventListener(type, fn) { listeners.set((extra._name || "") + ":" + type, fn); },
    focus() {},
    ...extra,
  });

  const textarea = noopEl({ _name: "textarea", value: "password=hunter2" });
  const send = noopEl({ _name: "send" });
  const attach = noopEl({ _name: "attach" });
  const files = noopEl({ _name: "files" });
  const bar = noopEl({ _name: "bar" });
  const stashedBar = noopEl({ _name: "stashed", hidden: true });
  const box = noopEl({ _name: "box" });
  const form = noopEl({ _name: "form" });

  const byId = {
    detailFollowUp: form,
    followUpText: textarea,
    followUpAttach: attach,
    followUpFiles: files,
    followUpAttachments: bar,
    followUpStashed: stashedBar,
    followUpSend: send,
    followUpBox: box,
  };

  let capturedSubmit = null;
  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    LOCAL_OWNER: "ops",
    UNDO_WINDOW_SECONDS: 6,
    UNDO_WINDOW_MS: 6000,
    viewEpoch: 1,
    activeDetailCode: "H1",
    document: { getElementById: (id) => byId[id] || null },
    bindSubmitShortcut: (_el, fn) => { capturedSubmit = fn; },
    bindPasteLinks: () => {},
    bindDropZone: () => {},
    triggerHaptic: () => {},
    loadState: async () => {},
    openArchivedCard: async () => { throw new Error("must not reopen card on held follow-up"); },
    toast: (msg, _cb, ms) => { toasts.push({ msg, ms }); },
    fetch: async () => ({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ status: "held", route_method: "credential_hold", reason: "credential_keyword" }),
    }),
  };
  sandbox.window = sandbox;
  vm.runInNewContext(API_JS, sandbox, { filename: "api.js" });

  sandbox.bindFollowUpComposer({ code: "H1", owner: "ops" });
  assert.equal(typeof capturedSubmit, "function");
  await capturedSubmit();

  assert.equal(textarea.value, "password=hunter2", "follow-up draft must stay in textarea on credential_hold");
  assert.equal(textarea.disabled, false);
  assert.equal(toasts.length, 1);
  assert.match(toasts[0].msg, /Held:.*draft kept/i);
  assert.equal(toasts[0].ms, 6000);
});
