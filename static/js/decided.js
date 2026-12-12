/* ---- D509: a replied card never comes back from a deck read sent before the server took the reply ---- */
// code -> when the server confirmed the reply (ms), bound to the confirmed session it was sent under. This tab's
// memory is the truth; localStorage is a best-effort copy (a day, newest 100) for reopens and the session's
// other tabs. A deck read sent at or before a card's mark never shows it, live or stored; a later read does (an
// agent reopened it). Sign-out clears both and bumps the generation, so an answer still in flight writes nothing.
const DECIDED_KEY = "steer_decided_v1";
const _decidedMem = new Map();
let _decidedGen = 0;

function _decidedStored(session) {
  try {
    const rec = JSON.parse(localStorage.getItem(DECIDED_KEY));
    return session && rec && rec.session === session && rec.marks && typeof rec.marks === "object" ? rec.marks : {};
  } catch (_) {
    return {};
  }
}

// Taken when a reply is sent: the session and sign-in generation its answer must still belong to.
function decidedTicket() {
  return { session: typeof steerSession === "string" ? steerSession : "", gen: _decidedGen };
}

// Only Steer's JSON acknowledgement of this very card marks it, in the shape desk_d.decide_item() returns
// for a taken reply: the card's own code as a string, status answered or delivered, and a decision_id. A 200
// sign-in page, another card's answer, an open card or a malformed body marks nothing, and neither does an
// answer that outlived a sign-out.
const DECIDED_STATUSES = ["answered", "delivered"];
function ackDecided(ticket, code, res, data) {
  const type = res && res.headers && typeof res.headers.get === "function" ? String(res.headers.get("Content-Type") || "") : "";
  if (!ticket || !ticket.session || ticket.gen !== _decidedGen || typeof code !== "string" || !code) return false;
  if (!res || !res.ok || !/^application\/json\b/i.test(type) || !data || typeof data !== "object") return false;
  if (typeof data.code !== "string" || data.code !== code || !DECIDED_STATUSES.includes(data.status)) return false;
  if (typeof data.decision_id !== "string" || !data.decision_id) return false;
  const want = code.toUpperCase();
  const at = Date.now();
  _decidedMem.set(want, { at, session: ticket.session });
  // The device copy is written only while the device still belongs to this session.
  const device = typeof storedSession === "function" ? storedSession() : ticket.session;
  if (device !== ticket.session) return true;
  const marks = Object.entries({ ..._decidedStored(ticket.session), [want]: at })
    .filter(([, t]) => at - t < 864e5).sort((a, b) => b[1] - a[1]).slice(0, 100);
  try { localStorage.setItem(DECIDED_KEY, JSON.stringify({ session: ticket.session, marks: Object.fromEntries(marks) })); } catch (_) {}
  return true;
}

// Was `code` replied at or after askedAt (when the deck's read was sent; 0 if unknown), under this session?
function decidedSince(askedAt, code, session) {
  if (!session) return false;
  const key = String(code || "").toUpperCase();
  const mem = _decidedMem.get(key);
  const at = Math.max(mem && mem.session === session ? mem.at : 0, Number(_decidedStored(session)[key]) || 0);
  return at > 0 && at >= (Number(askedAt) || 0);
}

function clearDecided() {
  _decidedGen += 1;
  _decidedMem.clear();
  try { localStorage.removeItem(DECIDED_KEY); } catch (_) {}
}
