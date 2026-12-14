// System workspace in shared/steer_core.js: one pinned `>_` team across Teams, Working and Playbooks.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SHARED = path.join(ROOT, "shared/steer_core.js");
const core = await import(SHARED);

const WS = [
  { id: "product", label: "Product", letter: "P", pulse: true, kind: "workspace" },
  { id: "ops", label: "Ops", letter: "O", pulse: false, kind: "system", aliases: ["ops", "infra"] },
  { id: "personal", label: "Personal", letter: "L", pulse: false, kind: "workspace" },
];
const ORDER = WS.map((w) => w.id);
const LEGACY = WS.map(({ kind, ...w }) => w);

test("steer_core mirror is byte-identical", () => {
  assert.ok(fs.readFileSync(SHARED).equals(fs.readFileSync(path.join(ROOT, "herdr/steer/mods/steer/steer_core.js"))));
});

test("systemWorkspace / orderWorkspaces / teamMark", () => {
  assert.equal(core.systemWorkspace(WS).id, "ops");
  assert.equal(core.systemWorkspace(LEGACY), null, "older servers send no kind: no System slot");
  assert.equal(core.systemWorkspace([{ id: "__proto__", kind: "system" }]), null);
  const { system, rest } = core.orderWorkspaces(WS);
  assert.equal(system.id, "ops");
  assert.deepEqual(rest.map((w) => w.id), ["product", "personal"], "the rest keep config order");
  assert.deepEqual(core.orderWorkspaces(LEGACY), { system: null, rest: LEGACY });
  assert.deepEqual(core.teamMark("ops", WS), { kind: "glyph", value: ">_" });
  assert.deepEqual(core.teamMark("OPS", WS), { kind: "letter", value: "O" }, "D422 r5: a retired `OPS` is not today's System workspace");
  assert.equal(core.isSystemOwner("OPS", WS), false);
  assert.deepEqual(core.teamMark("product", WS), { kind: "letter", value: "P" });
  assert.deepEqual(core.teamMark("ops", LEGACY), { kind: "letter", value: "O" });
  assert.equal(core.isSystemOwner("ops", WS), true);
  assert.equal(core.isSystemOwner("infra", WS), false, "owners are canonical ids");
  assert.equal(core.systemOwnerId(WS), "ops");
});

test("fleetByTeam lists System with its mark and sorts it by status like every team", () => {
  const fleet = [
    { owner: "product", name: "product-orchestrator", role_kind: "orchestrator", state: "working" },
    { owner: "ops", name: "ops-orchestrator", role_kind: "orchestrator", state: "idle" },
  ];
  const pulse = [
    { owner: "product", status: "working", fleet_status: "working", active_count: 1, roster_count: 1 },
    { owner: "ops", status: "quiet", fleet_status: "quiet", active_count: 0, roster_count: 1 },
  ];
  const out = core.fleetByTeam(fleet, pulse, { teamOrder: ORDER, workspaces: WS });
  assert.deepEqual(out.teams.map((t) => [t.owner, t.status.key]), [["product", "working"], ["ops", "quiet"], ["personal", "unknown"]],
    "worst status first: a quiet System follows a working team, and a silent configured team is a dash");
  assert.deepEqual(out.teams.map((t) => t.isSystem), [false, true, false]);
  assert.equal(out.activeCount, 1);
  // A System that is down leads, like any team that is down.
  const down = core.fleetByTeam(fleet, [pulse[0], { ...pulse[1], status: "down", fleet_status: "down" }], { teamOrder: ORDER, workspaces: WS });
  assert.equal(down.teams[0].owner, "ops");
  // No roles reported yet: every configured workspace is still listed, and nothing counts as reported.
  const empty = core.fleetByTeam([], [], { teamOrder: ORDER, workspaces: WS });
  assert.deepEqual(empty.teams.map((t) => t.owner).sort(), ["ops", "personal", "product"]);
  assert.equal(empty.reported, false);
  // Legacy config: no System workspace, no System row.
  const legacy = core.fleetByTeam(fleet, pulse, { teamOrder: ORDER, workspaces: LEGACY });
  assert.ok(legacy.teams.every((t) => !t.isSystem));
});

test("groupWaitingByOwner and playbookGroups pin System first", () => {
  const waiting = [{ code: "P1", owner: "product" }, { code: "O1", owner: "ops" }, { code: "P2", owner: "product" }];
  const g = core.groupWaitingByOwner(waiting, { workspaces: WS });
  assert.deepEqual(g.map((x) => [x.owner, x.items.length, Boolean(x.isSystem)]), [["ops", 1, true], ["product", 2, false]]);
  assert.deepEqual(core.groupWaitingByOwner(waiting).map((x) => x.owner), ["product", "ops"], "no workspaces: first-seen order");
  const routines = [{ id: "a", owner: "product" }, { id: "b", owner: "ops" }, { id: "c", owner: "personal" }];
  const pg = core.playbookGroups(routines, { teamOrder: ORDER, workspaces: WS });
  assert.deepEqual(pg.map((x) => x.owner), ["ops", "product", "personal"]);
  assert.equal(pg[0].isSystem, true);
  assert.deepEqual(core.playbookGroups(routines, { teamOrder: ORDER }).map((x) => x.owner), ["product", "ops", "personal"]);
});

test("quietStripRows shows System only while active or alerting, and first", () => {
  const ws = WS.map((w) => (w.id === "ops" ? { ...w, pulse: true } : w));
  const quiet = [{ owner: "product", state: "caught_up" }, { owner: "ops", state: "caught_up" }];
  assert.deepEqual(core.quietStripRows(quiet, ws).map((r) => r.owner), ["product"], "a quiet System stays off the strip");
  const busy = [{ owner: "product", state: "caught_up" }, { owner: "ops", state: "moving" }];
  assert.deepEqual(core.quietStripRows(busy, ws).map((r) => r.owner), ["ops", "product"]);
});
