// Terminal link handler: Ctrl/Cmd-click a Steer card URL (`...?card=PS12`) in any terminal to open
// that card in Herdr's Detail view instead of a browser tab.
//
// mod.json registers { "kind": "url", "pattern": "[?&]card=[A-Z]{1,3}[1-9][0-9]{0,4}" } and the
// Steer layout lists "steer" in link_handlers. The code is re-validated strictly
// (^[A-Z]{1,4}[0-9]{1,6}$); anything else passes to the next handler untouched. Only the code
// and an allowlisted action cross shared("steer.nav"); the URL itself is never stored.

import { layout, layoutOptions, run, setShared, shared } from "herdr";
import { parseSteerCardLink } from "./steer_core.js";
import { NAV_KEY, isSteerLayout, makeNav, stageSelectCommands } from "./steer_bus.js";

function readTree() {
  try {
    return layout();
  } catch {
    return null;
  }
}

function readPeekOption() {
  try {
    return (layoutOptions() || {}).triage_terminal_peek === "off" ? "off" : "on";
  } catch {
    return "on";
  }
}

/** Does the shown layout hold any block running the steer mod? */
export function layoutHasSteer(tree) {
  if (!tree || typeof tree !== "object") return false;
  const stack = [tree];
  let guard = 0;
  while (stack.length && guard < 2000) {
    guard += 1;
    const node = stack.pop();
    if (!node || typeof node !== "object") continue;
    if (node.content && typeof node.content === "object" && node.content.mod === "steer") return true;
    if (Array.isArray(node.children)) for (const c of node.children) stack.push(c);
  }
  return false;
}

/** Pure planner: what a click on `raw` should do in this layout (`peek`: the Terminal peek option). */
export function planCardLink(raw, tree, prevNav, now, { peek = "on" } = {}) {
  const code = parseSteerCardLink(raw);
  if (!code) return { result: "pass" };
  const steer = isSteerLayout(tree);
  if (!steer && !layoutHasSteer(tree)) return { result: "pass" };
  const nav = makeNav(prevNav, { action: "open_card", code, target: steer ? "mission" : "drawer" }, now);
  if (!nav) return { result: "pass" };
  const commands = steer ? stageSelectCommands(tree, "triage", { peek }) : [];
  return { result: "handled", code, nav, commands };
}

/** Publish one allowlisted navigation signal (owner / code / view only). Returns it or null. */
export function publishNav(fields) {
  let prev = null;
  try {
    prev = shared(NAV_KEY);
  } catch {
    prev = null;
  }
  const nav = makeNav(prev, fields, Date.now());
  if (!nav) return null;
  try {
    setShared(NAV_KEY, nav);
  } catch {
    return null;
  }
  return nav;
}

export async function handleLink(click) {
  const link = click && typeof click === "object" ? click.link : null;
  const raw = typeof link?.url === "string" ? link.url : (typeof link?.raw === "string" ? link.raw : "");
  let prev = null;
  try {
    prev = shared(NAV_KEY);
  } catch {
    prev = null;
  }
  const plan = planCardLink(raw, readTree(), prev, Date.now(), { peek: readPeekOption() });
  if (plan.result !== "handled") return "pass";
  try {
    setShared(NAV_KEY, plan.nav);
  } catch {
    return "pass";
  }
  for (const [cmd, args] of plan.commands) run(cmd, args);
  return "handled";
}
