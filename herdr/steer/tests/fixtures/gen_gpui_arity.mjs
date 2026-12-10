#!/usr/bin/env node
// gen-arity.mjs <gpui-kit.d.ts> : print {method: minRequiredArgs} for element builder
// methods (signatures taking `this: Self`) whose every overload needs at least one argument.
import fs from "node:fs";

const src = fs.readFileSync(process.argv[2], "utf8");
const re = /^\s+([a-z_][a-z0-9_]*)(?:<[^>]*>)?\(this: Self(.*)\)\s*:\s*[^;]+;\s*$/gm;
const min = new Map();
for (const m of src.matchAll(re)) {
  const [, name, rest] = m;
  const params = rest.replace(/^,\s*/, "");
  let required = 0;
  if (params.trim()) {
    // split top-level commas only
    let depth = 0, cur = "", parts = [];
    for (const ch of params) {
      if ("<([{".includes(ch)) depth++;
      if (">)]}".includes(ch)) depth--;
      if (ch === "," && depth === 0) { parts.push(cur); cur = ""; } else cur += ch;
    }
    if (cur.trim()) parts.push(cur);
    required = parts.filter((p) => !/^\s*\.\.\./.test(p) && !/^\s*[A-Za-z_$][\w$]*\?\s*:/.test(p)).length;
  }
  min.set(name, Math.min(min.get(name) ?? Infinity, required));
}
// A name that is callable with no arguments anywhere else (getter, other class) is ambiguous: drop it.
const zeroArgAnywhere = new Set(
  [...src.matchAll(/^\s+(?:readonly\s+)?([a-z_][a-z0-9_]*)\??(?:<[^>]*>)?\((?:this:\s*[^,)]+)?\)\s*:/gm)].map((m) => m[1]),
);
const out = Object.fromEntries(
  [...min].filter(([name, n]) => n > 0 && !zeroArgAnywhere.has(name)).sort(([a], [b]) => a.localeCompare(b)),
);
process.stdout.write(JSON.stringify(out, null, 1) + "\n");
