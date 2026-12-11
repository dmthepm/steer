// Message <Team> (D502): a Live alert's action that writes to the team that owns it. It raises the contextual
// composer bound to that team: no System fallback, its text draft kept per team + alert (context_composer.js
// _ctxStore), the recipient and file set fixed when Send is tapped, and the binding kept through Undo.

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
 * At the tap on a bound dock's Send: a check that runs once a pending file read
 * settles. It passes only while the same dock still names the same team with the same file bucket, every link
 * and file from the tap is still there, no link was added, and a file was added only by a read pending at the
 * tap. Anything else (a team cycled, a chip removed) cancels this Send quietly; the text and files stay.
 */
function boundSendTap(st) {
  if (!st || !st.bound || !st.files) return () => true; // an unbound dock: as before
  const f = st.files, owner = st.owner, links = f.links.slice(), atts = f.attachments.slice(), reading = f.reading || 0;
  return () => {
    const ok = ctxComposer === st && st.owner === owner && st.files === f && f.links.length === links.length
      && links.every((x, i) => f.links[i] === x) && atts.every(a => f.attachments.includes(a))
      && (reading > 0 || f.attachments.length === atts.length);
    if (!ok) toast("Changed before sending; nothing sent", null, 3500);
    return ok;
  };
}
