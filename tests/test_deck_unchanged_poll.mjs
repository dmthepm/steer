// A 10 s poll that changed nothing leaves the deck's nodes alone; anything else still repaints it.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SRC = fs.readFileSync(path.join(ROOT, "static/js/deck.js"), "utf8");
const paintSrc = SRC.slice(SRC.indexOf("let _deckPaint = null;"), SRC.indexOf("function renderDeck() {"));

/** paintDeck over a deck that counts writes; `touch` queues a record the way another writer of the DOM would. */
function load({ observer = true } = {}) {
  let live = null;
  class Watch {
    constructor(cb) { this.cb = cb; this.queue = []; }
    observe(node, opts) { this.node = node; this.opts = opts; live = this; }
    disconnect() { this.queue = []; if (live === this) live = null; }
    takeRecords() { return this.queue.splice(0); }
  }
  const newDeck = () => ({ writes: 0, set innerHTML(v) { this.writes += 1; this.html = v; live?.queue.push({ type: "childList", target: this }); } });
  const ctx = observer ? { MutationObserver: Watch } : {};
  vm.createContext(ctx);
  vm.runInContext(paintSrc + "\nthis.paintDeck = paintDeck;", ctx, { filename: "deck.js" });
  return { paint: ctx.paintDeck, newDeck, touch: (type, target) => live.queue.push({ type, target }),
    deliver: () => live.cb(live.takeRecords()), watching: () => live };
}

test("the same markup is painted once, however many polls bring it", () => {
  const { paint, newDeck, watching } = load(), deck = newDeck();
  assert.equal(paint(deck, "<a>"), true);
  for (let i = 0; i < 5; i++) assert.equal(paint(deck, "<a>"), false);
  assert.equal(deck.writes, 1);
  assert.deepEqual({ ...watching().opts }, { childList: true, subtree: true, attributes: true, characterData: true });
});

test("changed cards, a new age or another deck element repaint", () => {
  const { paint, newDeck } = load(), deck = newDeck();
  paint(deck, "1m");
  assert.equal(paint(deck, "2m"), true);
  assert.equal(deck.html, "2m");
  assert.equal(paint(newDeck(), "2m"), true);
});

test("the same markup repaints once after anything else touched the cards, delivered or still queued", () => {
  for (const type of ["childList", "characterData", "attributes"]) {
    for (const delivered of [false, true]) {
      const { paint, newDeck, touch, deliver } = load(), deck = newDeck();
      paint(deck, "<a>");
      touch(type, { a: "card" });
      if (delivered) deliver();
      assert.equal(paint(deck, "<a>"), true, `${type} delivered=${delivered}`);
      assert.equal(paint(deck, "<a>"), false);
    }
  }
  const { paint, newDeck, touch } = load(), deck = newDeck();
  paint(deck, "<a>");
  touch("childList", deck); // the empty card and a sign-out write #deck itself
  assert.equal(paint(deck, "<a>"), true);
});

test("the poll's own aria-busy on #deck is not a change to its cards", () => {
  const { paint, newDeck, touch, deliver } = load(), deck = newDeck();
  paint(deck, "<a>");
  touch("attributes", deck);
  deliver();
  touch("attributes", deck);
  assert.equal(paint(deck, "<a>"), false);
});

test("without MutationObserver every poll repaints, as before", () => {
  const { paint, newDeck } = load({ observer: false }), deck = newDeck();
  assert.equal(paint(deck, "<a>"), true);
  assert.equal(paint(deck, "<a>"), true);
  assert.equal(deck.writes, 2);
});
