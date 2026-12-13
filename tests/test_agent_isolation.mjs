import assert from "node:assert/strict";
import { once } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { spawnSteer } from "./helpers/steer_server.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));

test("spawnSteer gives Python a private home without inherited Playbooks", async (t) => {
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "steer-isolation-"));
  const previous = process.env.STEER_PLAYBOOKS_PATH;
  t.after(() => {
    if (previous === undefined) delete process.env.STEER_PLAYBOOKS_PATH;
    else process.env.STEER_PLAYBOOKS_PATH = previous;
    fs.rmSync(work, { recursive: true, force: true });
  });
  process.env.STEER_PLAYBOOKS_PATH = path.join(work, "override.toml");
  const probe = `
import os, sys
from pathlib import Path
assert Path.home() == Path(sys.argv[1])
assert "STEER_PLAYBOOKS_PATH" not in os.environ
import steer_paths, user_playbooks
assert steer_paths.ISOLATE_AGENTS
assert user_playbooks.load({}) == []
`;
  const child = spawnSteer(["-c", probe, work], root, work);
  let errors = "";
  child.stderr.on("data", (chunk) => { errors += chunk; });
  const [code] = await once(child, "close");
  assert.equal(code, 0, errors);
});
