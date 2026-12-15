#!/usr/bin/env python3
"""Standalone public test suite for Steer (zero private dependencies)."""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_icons
import balance_deck
import deck_pwa
import demo_mode
import static_assets
import steer_cli
import steer_config


class SteerPublicReleaseTests(unittest.TestCase):
    def test_starter_config_and_strict_file_guards(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        ws_ids = [w["id"] for w in cfg["workspaces"]]
        self.assertEqual(ws_ids, ["ops", "product", "personal"])
        self.assertEqual(cfg["app_name"], "Steer")
        self.assertEqual(cfg["default_icon"], "heading-sweep")
        # Legacy default_icon values in existing configs normalize cleanly to heading-sweep.
        legacy_cfg = dict(cfg, default_icon="obsidian")
        self.assertEqual(steer_config.validate_config(legacy_cfg)["default_icon"], "heading-sweep")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "steer.config.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            os.chmod(p, 0o644)  # world-readable OK, non-group/world-writable
            loaded = steer_config.load_steer_config(config_path=p)
            self.assertEqual([w["id"] for w in loaded["workspaces"]], ["ops", "product", "personal"])

            os.chmod(p, 0o660)  # group-writable MUST fail closed
            with self.assertRaises(ValueError):
                steer_config.load_steer_config(config_path=p)

            sym = Path(td) / "link.json"
            sym.symlink_to(p)
            with self.assertRaises(ValueError):
                steer_config.load_steer_config(config_path=sym)

    def test_permanent_heading_sweep_app_icon_and_legacy_fallback(self) -> None:
        import struct

        self.assertEqual(app_icons.DEFAULT_ICON_PRESET, "heading-sweep")
        self.assertEqual(app_icons.VALID_PRESETS, frozenset({"heading-sweep"}))
        # Old 5-preset PNGs are removed; Heading Sweep 180x180 and 512x512 PNGs exist with exact IHDR dimensions.
        for gone in ("obsidian", "twilight", "forest", "ceramic", "paper"):
            for sz in (180, 512):
                self.assertFalse((ROOT / "static" / "icons" / f"{gone}-{sz}.png").exists())
        for sz in (180, 512):
            png = app_icons.load_preset_icon_png("heading-sweep", size=sz, static_dir=ROOT / "static")
            self.assertIsNotNone(png, f"missing pre-rendered icon heading-sweep-{sz}.png")
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h = struct.unpack(">II", png[16:24])
            self.assertEqual((w, h), (sz, sz))
        svg_bytes = app_icons.get_preset_svg("heading-sweep")
        self.assertIn(b"#0B0B0C", svg_bytes)
        self.assertIn(b"#9C81F7", svg_bytes)

        with tempfile.TemporaryDirectory() as td:
            assets = Path(td) / "assets"
            conn = sqlite3.connect(":memory:")
            conn.row_factory = sqlite3.Row
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            for legacy in ("custom", "obsidian", "forest", "avatar"):
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('appearance:icon_preset', ?)", (legacy,))
                ap = app_icons.read_appearance_state(conn, assets)
                self.assertEqual(ap["icon_preset"], "heading-sweep")
                self.assertGreaterEqual(ap["icon_rev"], app_icons.ICON_ASSET_REV)
                data, ctype = app_icons.resolve_active_icon(legacy, assets, static_dir=ROOT / "static")
                self.assertEqual(ctype, "image/png")
                self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            conn.close()

    def test_starter_balance_deck_valid(self) -> None:
        raw = json.loads((ROOT / "balance-deck.starter.json").read_text(encoding="utf-8"))
        catalog = balance_deck.parse_balance_catalog(raw)
        self.assertIsNotNone(catalog)
        self.assertGreaterEqual(len(catalog["cards"]), 10)

    def test_demo_refuses_non_loopback_and_serves_full_flow(self) -> None:
        for bad_host in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.2"):
            with self.assertRaises(ValueError):
                demo_mode.validate_demo_host(bad_host)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            srv = deck_pwa.run_server(
                host="127.0.0.1",
                port=0,
                db_path=db_path,
                demo_mode=True,
                config=steer_config.load_steer_config(use_starter_only=True),
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Root shell & config & state work unauthenticated on loopback in --demo
                with urllib.request.urlopen(f"{base}/") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn(b"Decision Deck", r.read())
                with urllib.request.urlopen(f"{base}/api/config") as r:
                    cfg = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(cfg["demo_mode"])
                with urllib.request.urlopen(f"{base}/api/state") as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(st["items"]), 7)
                    self.assertTrue(any(i.get("routine_id") == "release-notes" for i in st["items"]))
                    self.assertGreaterEqual(len(st["balance_deck"]["cards"]), 10)
                    notice_item = next(i for i in st["items"] if i["kind"] == "notice")
                    action_item = next(i for i in st["items"] if i["kind"] == "action")
                    first_code = notice_item["code"]
                    first_rev = notice_item.get("revision_count", 1)
                # Park & unpark Action card via /api/item/<code>/park and verify /api/deck
                req_park = urllib.request.Request(
                    f"{base}/api/item/{action_item['code']}/park",
                    data=json.dumps({"parked": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_park) as r:
                    pk = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(pk["parked"])
                with urllib.request.urlopen(f"{base}/api/deck") as r:
                    dk = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(dk["items"]), 6)
                    self.assertEqual([a["code"] for a in dk["parked_actions"]], [action_item["code"]])
                with urllib.request.urlopen(f"{base}/api/system") as r:
                    sys_data = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(sys_data["level"], "ok")
                    # Issue #4: additive Fleet | Machine scopes and Machine tiles, old fields intact.
                    self.assertEqual(sys_data["alert_scopes"], [])
                    self.assertEqual((sys_data["level_fleet"], sys_data["level_machine"]), ("ok", "ok"))
                    self.assertTrue(sys_data["tiles"])
                    for key in ("machine", "pools", "fleet", "pulse", "queue", "incident_watch", "alerts"):
                        self.assertIn(key, sys_data)
                # Issue #4: the Settings sheet script is allowlisted, served and loaded by the shell.
                with urllib.request.urlopen(f"{base}/static/js/settings.js") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("javascript", r.headers.get("Content-Type", ""))
                    settings_js = r.read().decode("utf-8")
                    self.assertIn("function openSettingsSheet()", settings_js)
                    self.assertIn("THEME_CHOICES", settings_js)
                    for gone in ("renderAppIconPickerHtml", "selectAppIcon", "resetAppIcon", "setIconSec"):
                        self.assertNotIn(gone, settings_js)
                # All permanent app icon routes + manifest serve Heading Sweep cleanly (zero 404s)
                for route, want_type in (
                    ("/icon.svg", "image/svg+xml"),
                    ("/icon-180.png", "image/png"),
                    ("/icon-512.png", "image/png"),
                    ("/apple-touch-icon.png", "image/png"),
                    ("/apple-touch-icon-precomposed.png", "image/png"),
                    ("/icon-active", "image/png"),
                    ("/favicon.ico", "image/png"),
                ):
                    with urllib.request.urlopen(f"{base}{route}") as r:
                        self.assertEqual(r.status, 200, route)
                        self.assertEqual(r.headers.get("Content-Type"), want_type, route)
                        raw_icon = r.read()
                        if want_type == "image/png":
                            self.assertTrue(raw_icon.startswith(b"\x89PNG\r\n\x1a\n"), route)
                        else:
                            self.assertIn(b"#9C81F7", raw_icon, route)
                with urllib.request.urlopen(f"{base}/manifest.webmanifest") as r:
                    self.assertEqual(r.status, 200)
                    mf = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(mf["background_color"], "#0B0B0C")
                    self.assertEqual(len(mf["icons"]), 3)
                with urllib.request.urlopen(f"{base}/") as r:
                    shell = r.read().decode("utf-8")
                    # D441: the served shell stamps every asset URL with its content hash.
                    self.assertRegex(shell, r'<script src="/static/js/settings\.js\?v=[0-9a-f]{16}"></script>')
                    self.assertIn('id="youSettingsRow"', shell)
                    self.assertIn('id="settingsSheet"', shell)
                    self.assertIn('id="youBtn"', shell)
                    self.assertIn('id="fleetBtn"', shell)
                # Push routes are disabled in --demo mode (never load live VAPID)
                with self.assertRaises(urllib.error.HTTPError) as push_err:
                    urllib.request.urlopen(f"{base}/api/push/key")
                self.assertEqual(push_err.exception.code, 403)
                # Legacy icon preset endpoints remain safe no-ops returning permanent heading-sweep
                req = urllib.request.Request(
                    f"{base}/api/appearance/icon",
                    data=json.dumps({"preset": "forest"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    ap = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(ap["icon_preset"], "heading-sweep")
                req_clr = urllib.request.Request(
                    f"{base}/api/appearance/icon/clear",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_clr) as r:
                    ap_clr = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(ap_clr["icon_preset"], "heading-sweep")
                # Custom icon upload endpoint is removed (returns 404)
                req_up = urllib.request.Request(
                    f"{base}/api/appearance/icon/upload",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as up_err:
                    urllib.request.urlopen(req_up)
                self.assertEqual(up_err.exception.code, 404)
                # 1-tap decide works in demo
                req_dec = urllib.request.Request(
                    f"{base}/api/decide",
                    data=json.dumps({"code": first_code, "decision": "ack", "expected_revision": first_rev}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_dec) as r:
                    dec = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(dec["code"], first_code)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_steer_cli_visual_check_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            svg = Path(td) / "ok.svg"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="360" height="160" viewBox="0 0 360 160">'
                '<rect width="360" height="160" fill="#121520"/>'
                '<text x="16" y="36" font-size="14" fill="#EEE8DC" style="font-variant-numeric:tabular-nums">Latency</text>'
                '</svg>',
                encoding="utf-8",
            )
            res = steer_cli.lint_visual_html(svg.read_text(encoding="utf-8"))
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["warnings"], [], res)

    def test_steer_cli_visual_check_wcag_and_craft_warnings(self) -> None:
        html = (
            '<!doctype html><html><head><style>'
            'body { background: #121520; border-radius: 16px; color: #3A3F54; font-size: 14px; font-family: A; }'
            '.b { font-family: B; } .c { font-family: C; } .d { font-family: D; }'
            '</style></head><body><div>42% faster</div></body></html>'
        )
        res = steer_cli.lint_visual_html(html)
        self.assertTrue(res["ok"], res)
        joined = "\n".join(res["warnings"])
        self.assertIn("root-border-radius", joined)
        self.assertIn("missing-tabular-nums", joined)
        self.assertIn("too-many-fonts", joined)
        self.assertIn("low-contrast-text", joined)
        self.assertAlmostEqual(steer_cli._wcag_contrast("#FFFFFF", "#000000"), 21.0, places=2)
        self.assertLess(steer_cli._wcag_contrast("#3A3F54", "#121520"), 4.5)

    def test_shared_assets_served_with_strict_csp_and_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            srv = deck_pwa.run_server(
                host="127.0.0.1",
                port=0,
                db_path=db_path,
                demo_mode=True,
                config=steer_config.load_steer_config(use_starter_only=True),
            )
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/shared/icons/action-bolt.svg") as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.headers.get("Content-Type"), "image/svg+xml; charset=utf-8")
                    self.assertEqual(r.headers.get("Content-Security-Policy"), "default-src 'none'")
                    self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                    body = r.read().decode("utf-8")
                    self.assertIn('viewBox="0 0 16 16"', body)
                with urllib.request.urlopen(f"{base}/shared/steer_core.js") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("application/javascript", r.headers.get("Content-Type") or "")
                    self.assertIn(b"export function extractCopyBlocks", r.read())
                for bad_path in ("/shared/icons/BAD.svg", "/shared/icons/..%2fsteer_core.js", "/shared/design-tokens.json"):
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(f"{base}{bad_path}")
                    self.assertEqual(err.exception.code, 404)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_pwa_action_card_2tier_disclosure_and_zero_checkboxes(self) -> None:
        html_text = static_assets.load_combined_frontend_html(
            base_dir=ROOT / "static",
            cfg=steer_config.load_steer_config(use_starter_only=True),
        )
        scripts = re.findall(r"<script>(.*?)</script>", html_text, flags=re.DOTALL)
        self.assertGreaterEqual(len(scripts), 2)
        harness = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const bodyJs = fs.readFileSync(0, "utf8");
const elems = {
  actionsDrawer: { open: false, style: { display: "none" } },
  actionsCount: { textContent: "0" },
  actionsList: { innerHTML: "" },
};
const ctx = vm.createContext({
  console, Date, JSON, Math, Set, Array, Object, Number, String, Boolean, RegExp, URL, parseInt, encodeURIComponent,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  document: {
    documentElement: { setAttribute() {}, getAttribute() { return "kyoto"; }, classList: { toggle() {} } },
    getElementById(id) {
      return elems[id] || {
        value: "", textContent: "", innerHTML: "", disabled: false, open: false,
        addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
        setAttribute() {}, getAttribute() { return ""; }, removeAttribute() {},
        style: {}, dataset: {},
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        querySelector() { return null; }, querySelectorAll() { return []; },
      };
    },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
  },
  window: { matchMedia: () => ({ matches: true, addEventListener() {} }), addEventListener() {}, location: { search: "", pathname: "/" } },
  navigator: {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
});
// The deck boots only once the shared core loads; hand it to the context the way app.js does.
import(require("node:path").join(process.env.STEER_ROOT, "shared/steer_core.js")).then((core) => {
ctx.window.SteerCore = core;
vm.runInContext(bodyJs.replace('import(steerCoreUrl()).then(startSteer, showSteerBootError);', ""), ctx);

const actItem = {
  code: "PS42", kind: "action", status: "open", owner: "product",
  subject: "Create API token",
  body: "Detailed instructions paragraph.",
  context: "## Scopes\n```copy\nIssue: Write\n```",
  feed_summary: "Unblocks agent triage.",
  step_count: 3,
  has_details: true,
  has_commands: true,
  copy_blocks: [{ label: "Scopes", lang: "copy", code: "Issue: Write" }],
  action_meta: {
    unblocks: "Unblocks agent triage.",
    hint: "~60s",
    steps: ["Open settings", "Copy scope", "Confirm token works"],
  },
  links: [{ label: "Dashboard", url: "https://example.com/settings", kind: "link" }],
  created_at: new Date().toISOString(),
};
const feedHtml = ctx.renderActionCard(actItem, false);
assert.ok(feedHtml.includes("Unblocks:"), "feed must show Unblocks");
assert.ok(feedHtml.includes("3 steps · Commands &amp; details"), "feed must show compact cue");
assert.ok(!feedHtml.includes("Open settings"), "feed must NOT dump steps");
assert.ok(!feedHtml.includes("code-block"), "feed must NOT dump code blocks");
assert.ok(!feedHtml.includes('role="checkbox"'), "zero interactive checkboxes on feed");

const detailHtml = ctx.renderActionBodyHtml(actItem, true);
assert.ok(detailHtml.includes("action-steps-numbered"), "Detail must render numbered steps");
assert.ok(detailHtml.includes(">1<") && detailHtml.includes(">2<") && detailHtml.includes(">3<"), "Detail must number steps 1..3");
assert.ok(detailHtml.includes("Confirm token works"), "Detail must show all steps");
assert.ok(!detailHtml.includes('role="checkbox"'), "zero interactive checkboxes in Detail");

vm.runInContext(`parkedActionItems = ${JSON.stringify([{ ...actItem, parked: true }])}; renderParkedActionsDrawer();`, ctx);
assert.ok(elems.actionsList.innerHTML.includes("3 steps"));
assert.ok(!elems.actionsList.innerHTML.includes("checked"));

// D179: First-person reply receipt strips 'steer: ' prefix
const rSteer = ctx._formatReplyReceipt({ status: "delivered", reply_text: "steer: Keep docs clean." });
assert.deepEqual({ ...rSteer }, { actor_label: "You replied", delivery_label: "✓ Delivered", clean_text: "Keep docs clean." });
const rOpt = ctx._formatReplyReceipt({ status: "delivered", reply_text: "A: 20% rollout" });
assert.deepEqual({ ...rOpt }, { actor_label: "You chose A", delivery_label: "✓ Delivered", clean_text: "20% rollout" });
const rDone = ctx._formatReplyReceipt({ status: "delivered", reply_text: "Done" });
assert.deepEqual({ ...rDone }, { actor_label: "You marked Done", delivery_label: "✓ Delivered", clean_text: "" });
console.log("SLICE0_PWA_2TIER_OK");
}).catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", harness], input=scripts[-1], capture_output=True, text=True, timeout=20,
                              env={**os.environ, "STEER_ROOT": str(ROOT)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SLICE0_PWA_2TIER_OK", proc.stdout)
        # Ensure zero steer:action-steps: checkbox persistence remains anywhere in static/
        for p in (ROOT / "static").rglob("*"):
            if p.is_file() and p.suffix in (".js", ".css", ".html"):
                txt = p.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn("steer:action-steps:", txt, f"checkbox storage left in {p}")
                self.assertNotIn("toggleActionStep", txt, f"toggleActionStep left in {p}")

    def test_zero_private_leaks_across_repo(self) -> None:
        # Encoded forbidden private/business tokens so the test file itself stays 100% public-clean.
        b64_terms = [
            "Y2FrZQ==", "a2F2YWNoYQ==", "bm9ydGVub3Zh", "YXdha2VoYXBweQ==",
            "bWFpbmJyYW5jaA==", "dGhpbmtwYWQ=", "dGhpbmtjZW50cmU=", "dGhvdGg=",
            "aW5kaWdv", "MXBhc3N3b3Jk", "aG9tZS1zZXJ2ZXI=", "dGFpbDEyZDU0", "aG9tZWxhYg==",
        ]
        patterns = [
            re.compile(r"\b" + re.escape(base64.b64decode(t).decode("utf-8")) + r"\b", re.IGNORECASE)
            for t in b64_terms
        ]
        patterns.extend([
            re.compile(r"\btail[0-9a-f]{4,}\.ts\.net\b", re.IGNORECASE),
            re.compile(r"/home/[a-z0-9_-]+/", re.IGNORECASE),
            re.compile(r"/Users/[a-z0-9_-]+/", re.IGNORECASE),
        ])
        text_exts = {".py", ".js", ".mjs", ".css", ".html", ".json", ".md", ".svg", ".sh", ""}
        leaks = []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() not in text_exts:
                continue
            txt = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(ROOT)
            for pat in patterns:
                m = pat.search(txt)
                if m:
                    leaks.append(f"{rel}: matched forbidden pattern ({m.group(0)!r})")
        self.assertEqual(leaks, [], "Private leaks detected in canonical steer repo:\n" + "\n".join(leaks))


if __name__ == "__main__":
    unittest.main()
