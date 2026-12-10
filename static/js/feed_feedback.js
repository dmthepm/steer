// Provenance and optional feedback for local reading items.
function feedProvenance(item) {
  const source = item.source || "Reading";
  const via = String(item.via || "").trim().slice(0, 60);
  return item.tier === "discovery" && via && via !== source ? `${source} · via ${via}` : source;
}

function _feedFeedbackPanel(root, itemId) {
  return Array.from(root?.querySelectorAll?.(".feed-feedback") || [])
    .find(panel => panel.dataset.feedId === itemId);
}

function _removeFeedFeedback(itemId) {
  for (const id of ["readerPage", "deck"]) _feedFeedbackPanel(_$(id), itemId)?.remove();
}

function showFeedFeedback(item, btn, posted) {
  const docked = Boolean(btn?.closest(".rdr-nav"));
  const reader = btn?.closest("#readerPage");
  const host = docked ? _$("readerTray") : btn?.closest(".qz-news-card, .rdr-inner");
  const row = docked ? host : host?.querySelector(".empty-head, .rdr-foot");
  if (!row) return null;
  const existing = _feedFeedbackPanel(reader || host, item.id);
  if (existing) { existing.focus({ preventScroll: true }); return existing; }

  const bar = document.createElement("form");
  bar.className = "feed-feedback";
  bar.tabIndex = -1;
  bar.dataset.feedId = item.id;
  bar.setAttribute("aria-label", "Reading feedback");
  const chips = [
    ["topic", "Not interested in the topic"], ["hide", `Hide ${item.source || "this publication"}`],
    ["too_short", "Too short"], ["broken_text", "Text looks broken"], ["other", "Other…"],
  ];
  bar.innerHTML = `<p class="feed-feedback-title" role="status"><span aria-hidden="true">✓</span> Noted. You'll see fewer like this.</p>
    <p class="feed-feedback-prompt">Why? Optional, one tap:</p>
    <div class="feed-feedback-chips">${chips.map(([key, label]) =>
      `<button type="button" data-reason="${key}"${key === "other" ? ' aria-expanded="false"' : ""}>${esc(label)}</button>`).join("")}</div>
    <div class="feed-feedback-custom" hidden><input type="text" aria-label="Why or what to mute" maxlength="240" placeholder="Add a reason…"><button type="submit">Save</button></div>
    <div class="feed-feedback-actions"><span class="feed-feedback-status" role="status"></span>
      <button type="button" data-undo>Undo</button><button type="button" data-next>Next article ›</button></div>`;
  if (docked) row.append(bar);
  else row.insertAdjacentElement("afterend", bar);
  bar.focus({ preventScroll: docked });

  const input = bar.querySelector("input");
  const status = bar.querySelector(".feed-feedback-status");
  const controls = bar.querySelectorAll("button, input");
  let busy = false;
  const act = async (action, feedback) => {
    if (busy) return;
    busy = true;
    controls.forEach(control => { control.disabled = true; });
    if (await posted !== "ok" || !bar.isConnected) return;
    if (action === "next") {
      advanceReading();
      return;
    }
    if (action === "undo") {
      if (await feedVote(item.id, "clear", btn) === "ok") {
        bar.remove();
        btn.focus();
        return;
      }
    } else {
      const result = await postFeedVote({ item_id: item.id, kind: item.kind, vote: "down", ...feedback });
      if (result === "ok") {
        status.textContent = "Saved";
        setTimeout(() => { if (bar.isConnected) advanceReading(); }, 600);
        return;
      }
      status.textContent = "Couldn't save. Try again.";
    }
    busy = false;
    controls.forEach(control => { control.disabled = false; });
  };
  bar.querySelectorAll("[data-reason]").forEach(chip => {
    chip.addEventListener("click", () => {
      const reason = chip.dataset.reason;
      if (reason === "other") {
        bar.querySelector(".feed-feedback-custom").hidden = false;
        chip.setAttribute("aria-expanded", "true");
        input.focus();
      } else {
        act("save", reason === "broken_text" ? { quality_flag: reason } : { reason });
      }
    });
  });
  bar.addEventListener("submit", ev => {
    ev.preventDefault();
    const note = input.value.trim();
    if (note) act("save", { reason: "other", note });
    else input.focus();
  });
  bar.querySelector("[data-undo]").addEventListener("click", () => act("undo"));
  bar.querySelector("[data-next]").addEventListener("click", () => act("next"));
  return bar;
}
