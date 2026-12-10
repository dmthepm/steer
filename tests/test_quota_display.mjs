import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

for (const path of ["../shared/steer_core.js", "../herdr/steer/mods/steer/steer_core.js"]) {
  const source = await readFile(new URL(path, import.meta.url));
  const { quotaDisplay, liveVitals, machineTileGroups } = await import(`data:text/javascript;base64,${source.toString("base64")}`);

  test(`${path} formats quota boundaries`, () => {
    for (const [fraction, used, left] of [
      [0.00033, "99.9%", "<1% left"],
      [0, "100%", "exhausted"],
      [0.995, "0.5%", "99% left"],
      [0.01, "99%", "1% left"],
      [0.29, "71%", "29% left"],
      [Number.MIN_VALUE, "99.9%", "<1% left"],
    ]) {
      const display = quotaDisplay(fraction);
      assert.equal(display.used, used);
      assert.equal(display.left, left);
      assert.equal(display.exhausted, fraction === 0);
    }
    assert.equal(quotaDisplay(0.25, true).exhausted, true);
    assert.equal(quotaDisplay(null), null);
  });

  test(`${path} keeps headroom in single-pool and fleet summaries`, () => {
    const nearLimit = { id: "pool-gemini", label: "Gemini", group: "capacity",
      pool_kind: "agent_quota", value: "99.9%", pct: 99.9, remaining_fraction: 0.00033 };
    const exhausted = { ...nearLimit, id: "pool-codex", label: "Codex", value: "100%",
      pct: 100, remaining_fraction: 0 };
    const quota = tiles => liveVitals(machineTileGroups({ tiles })).quota;
    assert.equal(quota([nearLimit]).value, "99.9%");
    assert.match(quota([nearLimit]).sub, /<1% left/);
    assert.equal(quota([nearLimit, exhausted]).value, "99.9%");
    assert.equal(quota([nearLimit, exhausted]).peak.pct, 100);
    assert.equal(quota([{ ...nearLimit, remaining_fraction: undefined, pct: 99.8 }]).value, "99.8%");
  });
}
