// Removing a Mix photo (Settings › Empty-deck mix). Kept apart from mix_photos.js, which holds the photo
// library and HS630's rotation rule; this file only waits, sends and reconciles one removal by id.

// D496: removing a photo deletes the file, so it waits in the shared 6s Undo window (undo.js). The photo leaves
// the strip at once; Undo puts it back with nothing deleted, otherwise the DELETE goes when the window closes.
function deleteMixPhoto(rawId) {
  const id = String(rawId || "").trim().toLowerCase();
  if (!MIX_PHOTO_ID_RE.test(id) || mixPhotoDeleting.has(id)) return Promise.resolve(false);
  _mpHaptic();
  mixPhotoDeleting.add(id);
  mixPhotoError = "";
  const at = mixPhotos.findIndex(p => p.id === id), photo = mixPhotos[at];
  mixPhotos = mixPhotos.filter(p => p.id !== id);
  if (currentMixPhotoId === id) currentMixPhotoId = null;
  _refreshAfterPhotoChange();
  const putBack = () => {
    if (!photo || mixPhotos.some(p => p.id === id)) return;
    mixPhotos = [...mixPhotos];
    mixPhotos.splice(Math.min(at, mixPhotos.length), 0, photo);
  };
  return new Promise(done => scheduleUndoable("Photo removed", {
    onUndo: () => { mixPhotoDeleting.delete(id); putBack(); _refreshAfterPhotoChange(); done(false); },
    onDrop: () => { mixPhotoDeleting.delete(id); done(false); },
    onCommit: async () => {
      try {
        const res = await fetch(`/api/photos/${encodeURIComponent(id)}`, { method: "DELETE", keepalive: true });
        const data = await res.json().catch(() => ({}));
        if (!res || (!res.ok && res.status !== 404)) {
          throw new Error((data && data.error) || "Couldn't remove photo");
        }
        done(true);
      } catch (err) {
        putBack();
        mixPhotoError = (err && err.message) ? String(err.message) : "Couldn't remove photo";
        _mpToast(mixPhotoError);
        done(false);
      } finally {
        mixPhotoDeleting.delete(id);
        _refreshAfterPhotoChange();
      }
    },
  }));
}
