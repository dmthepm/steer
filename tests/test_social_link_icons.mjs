// Instagram and Facebook links carry their own mark, decided by the link's exact host and nothing else in it.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import * as core from "../shared/steer_core.js";

const read = (name) => fs.readFileSync(new URL("../" + name, import.meta.url), "utf8");

const INSTAGRAM = [
  "https://instagram.com/acme", "https://www.instagram.com/p/abc123/", "http://m.instagram.com/acme",
  "HTTPS://WWW.Instagram.COM/acme", "https://instagram.com:443/acme", "https://instagr.am/p/abc", "https://instagram.com",
  "https://www.instagram.com/?next=https://linear.app/acme/project/x",
];
const FACEBOOK = [
  "https://facebook.com/acme", "https://www.facebook.com/acme/posts/1", "https://m.facebook.com/acme",
  "https://business.facebook.com/latest", "https://fb.com/acme", "https://www.fb.com/acme", "https://fb.watch/abc/",
  "https://www.facebook.com/sharer/sharer.php?u=https://github.com/acme/app",
];
const PLAIN = [
  "https://evilinstagram.com/acme", "https://instagram.com.example.org/acme", "https://notfacebook.com/acme",
  "https://facebook.com.example.org/", "https://myfb.com/", "https://fb.watch.example.org/", "https://instagram.community/",
  "https://example.org/instagram.com", "https://example.org/?u=https://facebook.com/acme", "https://example.org/#fb.com",
  "https://instagram.com@example.org/", "https://example.org\\.instagram.com/", "https://xn--nstagram-1ya.com/",
  "ftp://instagram.com/acme", "javascript:alert('instagram.com')", "instagram.com/acme", "", null, undefined, 7, {},
];

test("socialLinkSite matches the exact host or a subdomain of it", () => {
  for (const url of INSTAGRAM) assert.equal(core.socialLinkSite(url), "instagram", url);
  for (const url of FACEBOOK) assert.equal(core.socialLinkSite(url), "facebook", url);
  for (const url of PLAIN) assert.equal(core.socialLinkSite(url), "", String(url));
});

test("socialLinkSite gives the same answers where URL is missing", () => {
  const src = read("shared/steer_core.js").replace(/^export (default )?/gm, "");
  const ctx = vm.createContext({});
  vm.runInContext(src + "\nglobalThis.site = socialLinkSite; globalThis.hasUrl = typeof URL;", ctx);
  assert.equal(ctx.hasUrl, "undefined");
  for (const url of INSTAGRAM) assert.equal(ctx.site(url), "instagram", url);
  for (const url of FACEBOOK) assert.equal(ctx.site(url), "facebook", url);
  for (const url of PLAIN) assert.equal(ctx.site(url), "", String(url));
});

function pwa() {
  const makeEl = (tag) => ({
    tag, className: "", innerHTML: "", textContent: "", children: [],
    setAttribute() {}, addEventListener() {}, append(...c) { this.children.push(...c); },
  });
  const ctx = vm.createContext({
    console, URL, Set, Map, WeakMap, Promise, Object, window: { SteerCore: core }, WORKSPACE_ENRICHMENT: {},
    document: { getElementById: () => null, createElement: makeEl },
    esc: (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`),
  });
  vm.runInContext(read("static/js/ui_helpers.js"), ctx);
  const deck = read("static/js/deck.js");
  const from = deck.indexOf("function formatInline(");
  const to = deck.indexOf("\n}\n", from) + 3;
  vm.runInContext("function _escapeRegexChars(s) { return s; }\n" + deck.slice(from, to), ctx);
  vm.runInContext("globalThis.icons = { ig: IG_ICON, fb: FB_ICON, linear: LINEAR_ICON, ext: EXT_ICON, plain: PLAIN_LINK_ICON, project: PROJECT_ICON, gh: GH_ICON };", ctx);
  return ctx;
}

test("card links and prose links draw the mark for their host", () => {
  const ctx = pwa();
  for (const url of INSTAGRAM) assert.equal(ctx.linkIcon({ url }), ctx.icons.ig, url);
  for (const url of FACEBOOK) assert.equal(ctx.linkIcon({ url }), ctx.icons.fb, url);
  for (const url of PLAIN) assert.ok(![ctx.icons.ig, ctx.icons.fb].includes(ctx.linkIcon({ url })), String(url));
  assert.equal(ctx.linkIcon({ url: "https://www.instagram.com/acme", kind: "project" }), ctx.icons.project);
  assert.equal(ctx.linkIcon({ url: "https://linear.app/acme/issue/ENG-1" }), ctx.icons.linear);
  assert.equal(ctx.linkIcon({ url: "https://github.com/acme/app" }), ctx.icons.gh);

  const labelled = ctx.formatInline("See [the post](https://www.instagram.com/p/abc/) now");
  assert.ok(labelled.includes(`class="inline-ref is-ig" href="https://www.instagram.com/p/abc/"`), labelled);
  assert.ok(labelled.includes(`${ctx.icons.ig}<span>the post</span>`), labelled);
  const bare = ctx.formatInline("See https://www.facebook.com/acme/posts/1.");
  assert.ok(bare.includes(`class="inline-ref is-fb"`) && bare.includes(`${ctx.icons.fb}<span>facebook.com</span></a>.`), bare);
  assert.ok(!/is-(ig|fb)/.test(ctx.formatInline("See https://evilinstagram.com/acme")));
});

test("attached and sent link chips draw the mark and keep their label", () => {
  const ctx = pwa();
  for (const [url, cls, icon, label] of [
    ["https://www.instagram.com/acme", "is-ig", ctx.icons.ig, "instagram.com/acme"],
    ["https://fb.watch/abc/", "is-fb", ctx.icons.fb, "fb.watch/abc"],
  ]) {
    const chip = ctx.buildLinkChip(url, () => {});
    assert.equal(chip.className, `att-link ${cls}`);
    assert.equal(chip.children[0].innerHTML, icon);
    assert.equal(chip.children[1].textContent, label);
    assert.ok(ctx.linkChipsHtml([{ url }]).includes(`${icon}<span class="link-lbl">${label}</span>`));
  }
  const plain = ctx.buildLinkChip("https://evilinstagram.com/acme", () => {});
  assert.equal(plain.className, "att-link");
  assert.equal(plain.children[0].innerHTML, ctx.icons.plain);
});

test("both marks are tinted in prose and in the composer, like Linear", () => {
  const css = read("static/css/components.css");
  for (const cls of ["is-linear", "is-ig", "is-fb"]) {
    assert.match(css, new RegExp(`\\.inline-ref\\.${cls} svg \\{ color: #[0-9A-F]{6}; \\}`));
    assert.match(css, new RegExp(`\\.att-link\\.${cls} \\.att-link-icon \\{ color: #[0-9A-F]{6}; \\}`));
  }
});
