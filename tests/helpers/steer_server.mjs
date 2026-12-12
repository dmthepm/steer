import { spawn } from "node:child_process";
import path from "node:path";

// Give browser tests the same delivery guard and private state as the Python suite.
export function spawnSteer(args, cwd, work) {
  const env = { ...process.env, STEER_TEST_ISOLATION: "1", STEER_STATE_DIR: path.join(work, "state"),
    PYTHONDONTWRITEBYTECODE: "1" };
  delete env.STEER_CONFIG;
  return spawn("python3", args, { cwd, stdio: ["ignore", "pipe", "pipe"], env });
}
