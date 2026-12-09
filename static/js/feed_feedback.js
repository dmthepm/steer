// Provenance and optional taste notes for local reading items.
function feedProvenance(item) {
  const source = String(item.source || "");
  if (item.tier === "pinned") return `${source} · Pinned`;
  const via = String(item.via || "").trim().slice(0, 60);
  return item.tier === "discovery" && via && via !== source ? `${source} · via ${via}` : source;
}

function showFeedFeedback(item, btn, posted) {
  const host = btn && btn.closest(".qz-news-card, .rdr-inner");
  if (!host) return;
  const existing = host.querySelector(".feed-feedback");
  if (existing) { existing.focus(); return; }
  const bar = document.createElement("form");
  bar.className = "feed-feedback";
  bar.tabIndex = -1;
  bar.setAttribute("aria-label", "Reading feedback");
  bar.innerHTML = '<p class="feed-feedback-title">What should we show less of?</p>'
    + '<div class="feed-feedback-chips">'
    + ["Less of this topic", "Less from this source", "Bad formatting"].map(note =>
      `<button type="button" data-note="${note}">${note}</button>`).join("")
    + '</div><input type="text" aria-label="Why or what to mute" placeholder="Say why or what to mute…" maxlength="240">'
    + '<div class="feed-feedback-actions"><span class="feed-feedback-status" role="status"></span>'
    + '<button type="submit">Save</button><button type="button" data-skip>Skip</button></div>';
  bar.addEventListener("click", ev => ev.stopPropagation());
  bar.addEventListener("keydown", ev => ev.stopPropagation());
  const row = host.querySelector(".empty-head, .rdr-foot");
  if (!row) return;
  row.insertAdjacentElement("afterend", bar);
  bar.focus();
  let saving = false;
  const save = async note => {
    note = String(note || "").trim().slice(0, 240);
    if (saving || !note) return;
    saving = true;
    const controls = bar.querySelectorAll("button, input");
    controls.forEach(control => { control.disabled = true; });
    const status = bar.querySelector(".feed-feedback-status");
    status.textContent = "Saving…";
    // Keep the note after the immediate vote even on a slow connection.
    await posted;
    const result = await postFeedVote({ item_id: item.id, kind: item.kind, vote: "down", note });
    if (result === "ok") {
      bar.innerHTML = '<p class="feed-feedback-saved" role="status">Saved to taste notes</p>';
      bar.focus();
    } else {
      status.textContent = "Couldn't save. Try again.";
      controls.forEach(control => { control.disabled = false; });
      saving = false;
    }
  };
  bar.querySelectorAll("[data-note]").forEach(chip => {
    chip.addEventListener("click", () => save(chip.dataset.note));
  });
  bar.addEventListener("submit", ev => {
    ev.preventDefault(); ev.stopPropagation();
    const input = bar.querySelector("input");
    if (!input.value.trim()) { input.focus(); return; }
    save(input.value);
  });
  bar.querySelector("[data-skip]").addEventListener("click", () => {
    bar.remove();
    if (host.classList.contains("qz-news-card")) _rerenderQZero();
    else btn.focus();
  });
}
