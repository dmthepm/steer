// Message <Team> (D502): a Live alert's action that writes to the team that owns it. It raises the contextual
// composer bound to that team: no System fallback, its text draft kept per team + alert (context_composer.js
// _ctxStore), the recipient, text and files fixed when Send is tapped, and the binding kept through Undo.

/** The trigger's reference (opts.prefill, opts.link): the line fills an empty input; the link becomes a chip once. */
function prefillComposer(st, opts) {
  const ta = st.dock.querySelector("textarea"), line = opts.prefill;
  if (ta && line && !ta.value.trim()) setComposerText(ta, `${String(line).slice(0, 300)}\n`);
  const core = window.SteerCore, url = core.parsePastedLink(opts.link);
  if (url && !core.linkSecretReason(url) && addAttachedLink(st.files.links, url) === "added" && st.renderFiles) st.renderFiles();
}

/** A bound team that left the roster: one quiet line; nothing opens or is sent. */
function teamGone(owner) {
  toast(`${(owner && ownerName(owner)) || "That team"} isn't here now; nothing sent`, null, 3500);
  return false;
}

/** At Send (also a Send after Undo, which reopens bound): true, with that line, when a bound dock's team left. */
function boundGone(st) {
  return Boolean(st.bound && !_ctxOwners().includes(st.owner)) && !teamGone(st.owner);
}

/**
 * A bound dock's Send. At the tap it fixes the team, the file bucket, its links, the files attached and the
 * file reads already running (`files.reads`, a count of reads started), and the text. Once those reads land it
 * sends exactly that, or nothing when anything changed: the team cycled, a chip removed or added, or any file
 * read started after the tap. Nothing sent is one quiet line; the draft, with every later edit, stays. Text
 * typed after the tap is never sent, and never cleared (the send compares the input with the tap's text).
 */
async function boundSubmit(st) {
  const f = st.files, owner = st.owner, links = f.links.slice(), atts = f.attachments.slice(), reads = f.reads || 0;
  const raw = st.dock.querySelector("textarea")?.value || "", text = raw.trim();
  await f.pending;
  if (f.review && !contextReviewLive(f.review)) return;
  const ok = ctxComposer === st && st.owner === owner && st.files === f && (f.reads || 0) === reads && !f.reading
    && f.links.length === links.length && links.every((x, i) => f.links[i] === x) && atts.every(a => f.attachments.includes(a));
  if (!ok) return void toast("Changed before sending; nothing sent", null, 3500);
  if (text || f.attachments.length || links.length) await _ctxSend(text, { fromStarter: false, raw });
}
