// Removing a Mix photo (Settings › Empty-deck mix). Kept apart from mix_photos.js, which holds the photo
// library and HS630's rotation rule; this file only waits, sends and reconciles one removal by id.

// D496: removing a photo deletes the file, so it waits in the shared 12s Undo window (undo.js). The photo leaves
// the strip at once; Undo puts it back with nothing deleted, otherwise the DELETE goes when the window closes.
function deleteMixPhoto(rawId) {
  const id = String(rawId || "").trim().toLowerCase();
  if (!MIX_PHOTO_ID_RE.test(id) || mixPhotoDeleting.has(id)) return Promise.resolve(false);
  _mpHaptic();
  const tok = {}, mine = () => mixPhotoDeleting.get(id) === tok;
  mixPhotoDeleting.set(id, tok);
  mixPhotoError = "";
  const at = mixPhotos.findIndex(p => p.id === id), photo = mixPhotos[at];
  mixPhotos = mixPhotos.filter(p => p.id !== id);
  if (currentMixPhotoId === id) currentMixPhotoId = null;
  _refreshAfterPhotoChange();
  // Undo or failure: back in its place unless the latest read already has it (or it is gone for good). A restore
  // never paints this captured photo into another sign-in's view, nor over a newer live list of this sign-in
  // that omits it: then the hold is only freed and the current library renders as it is (D496 r6).
  const auth = _mixPhotoAuth(), read0 = mixPhotoReads.get(auth);
  const putBack = () => {
    if (!mine()) return;
    mixPhotoDeleting.delete(id);
    const r = mixPhotoReads.get(auth);
    if (!photo || mixPhotoGone.has(id) || mixPhotos.some(p => p.id === id)) return;
    if (_mixPhotoAuth() !== auth || (r !== read0 && !(r && r.rows.has(id)))) return;
    mixPhotos = [...mixPhotos];
    mixPhotos.splice(Math.min(at, mixPhotos.length), 0, photo);
  };
  return new Promise(done => scheduleUndoable("Photo removed", {
    onUndo: () => { putBack(); _refreshAfterPhotoChange(); done(false); },
    onDrop: () => { if (mine()) mixPhotoDeleting.delete(id); done(false); },
    onCommit: async live => {
      let res = null, data = {};
      try {
        res = await fetch(`/api/photos/${encodeURIComponent(id)}`, { method: "DELETE", keepalive: true });
        data = (await res.json().catch(() => null)) || {};
      } catch (_) {}
      // Heard after a sign-in change: free only this removal's own hold, change nothing on the page.
      if (!live()) { if (mine()) mixPhotoDeleting.delete(id); return done(false); }
      // Only Steer's own acknowledgement for this id hides it for good; anything else (an HTML 200, a 404, a
      // timeout) puts it back, and the next authoritative list decides.
      if (res && res.status === 200 && data.ok === true && data.deleted === id) {
        mixPhotoGone.add(id);
        if (mine()) mixPhotoDeleting.delete(id);
        mixPhotos = mixPhotos.filter(p => p.id !== id);
        if (currentMixPhotoId === id) currentMixPhotoId = null;
        _refreshAfterPhotoChange();
        return done(true);
      }
      putBack();
      mixPhotoError = (data && data.error) || "Couldn't remove photo";
      undoNote(mixPhotoError);
      _refreshAfterPhotoChange();
      done(false);
    },
  }));
}
