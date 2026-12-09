// Clean Reader Markdown. Parse raw text and escape each leaf before emitting HTML.

function _renderEmphasisPlain(raw) {
  const s = String(raw || ""); let out = "", i = 0;
  while (i < s.length) {
    if (s[i] === "*" && s[i + 1] === "*") {
      const e = s.indexOf("**", i + 2);
      if (e > i + 2 && !s.slice(i + 2, e).includes("\n")) { out += `<strong>${esc(s.slice(i + 2, e))}</strong>`; i = e + 2; continue; }
    }
    if (s[i] === "*" && s[i + 1] !== "*") {
      const e = s.indexOf("*", i + 1);
      if (e > i + 1 && s[e + 1] !== "*" && !s.slice(i + 1, e).includes("\n")) { out += `<em>${esc(s.slice(i + 1, e))}</em>`; i = e + 1; continue; }
    }
    out += esc(s[i++]);
  }
  return out;
}

function _inlineReaderMd(raw) {
  const src = String(raw || ""); let out = "", plain = "", i = 0;
  const flush = () => { if (plain) { out += _renderEmphasisPlain(plain); plain = ""; } };
  while (i < src.length) {
    const ch = src[i];
    if (ch === "\n") {
      const hardBreak = plain.endsWith("  ");
      if (hardBreak) plain = plain.trimEnd();
      flush(); out += hardBreak ? "<br>" : " "; i++; continue;
    }
    if (ch === "`") {
      const e = src.indexOf("`", i + 1);
      if (e > i + 1 && e - i - 1 <= 200 && !src.slice(i + 1, e).includes("\n")) { flush(); out += `<code class="rdr-code">${esc(src.slice(i + 1, e))}</code>`; i = e + 1; continue; }
    }
    if (ch === "[") {
      const cb = src.indexOf("]", i + 1);
      if (cb > i + 1 && cb - i - 1 <= 120 && src[cb + 1] === "(") {
        const lbl = src.slice(i + 1, cb), cp = src.indexOf(")", cb + 2);
        if (!lbl.includes("\n") && !lbl.includes("[") && cp > cb + 2 && cp - cb - 2 <= 2048) {
          const href = src.slice(cb + 2, cp);
          if (!/[\s\n]/.test(href)) {
            flush(); const safe = safeFeedUrl(href);
            out += safe ? `<a class="rdr-link" href="${esc(safe)}" ${_EXT}>${_renderEmphasisPlain(lbl)}</a>` : `${_renderEmphasisPlain(lbl)} (${esc(href)})`;
            i = cp + 1; continue;
          }
        }
      }
    }
    plain += ch; i += 1;
  }
  flush(); return out;
}

function _readerListHtml(items, depth = 0) {
  let out = "", i = 0;
  while (i < items.length) {
    const first = items[i], tag = first.ordered ? "ol" : "ul";
    const start = first.ordered && first.number !== 1 ? ` start="${first.number}"` : "";
    out += `<${tag} class="rdr-list${first.ordered ? " is-ol" : ""}"${start}>`;
    while (i < items.length && items[i].indent === first.indent && items[i].ordered === first.ordered) {
      const item = items[i++];
      out += `<li>${_inlineReaderMd(item.text)}`;
      const begin = i;
      while (i < items.length && items[i].indent > first.indent) i++;
      if (i > begin) out += depth < 16 ? _readerListHtml(items.slice(begin, i), depth + 1) : items.slice(begin, i).map(it => _inlineReaderMd(it.text)).join(" ");
      out += "</li>";
    }
    out += `</${tag}>`;
  }
  return out;
}

function renderReaderMarkdown(rawMd, depth = 0) {
  const text = String(rawMd || "").replace(/\r\n?/g, "\n").trim(); if (!text) return "";
  const out = []; let para = [], listItems = [], quoteLines = [], codeFence = "", codeLines = [];
  const flushPara = () => { if (para.length) { out.push(`<p class="rdr-p">${_inlineReaderMd(para.join("\n"))}</p>`); para = []; } };
  const flushList = () => { if (listItems.length) { out.push(_readerListHtml(listItems)); listItems = []; } };
  const flushQuote = () => { if (quoteLines.length) { out.push(`<blockquote class="rdr-quote">${depth < 16 ? renderReaderMarkdown(quoteLines.join("\n"), depth + 1) : _inlineReaderMd(quoteLines.join(" "))}</blockquote>`); quoteLines = []; } };
  const flushAll = () => { flushPara(); flushList(); flushQuote(); };
  for (const rawLine of text.split("\n")) {
    const t = rawLine.trim();
    const fence = t.match(/^(`{3,})(.*)$/);
    if (codeFence) {
      if (fence && fence[1].length >= codeFence.length && !fence[2].trim()) {
        out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
        codeLines = []; codeFence = "";
      } else codeLines.push(rawLine);
      continue;
    }
    if (fence) { flushAll(); codeFence = fence[1]; continue; }
    if (!t) { flushPara(); flushQuote(); continue; }
    let m;
    if ((m = t.match(/^(#{1,4})\s+(.+)$/))) { flushAll(); const g = m[1].length >= 3 ? "h3" : "h2"; out.push(`<${g} class="rdr-h${m[1].length}">${_inlineReaderMd(m[2])}</${g}>`); continue; }
    if ((m = t.match(/^>[ \t]?(.*)$/))) { flushPara(); flushList(); quoteLines.push(rawLine.trimStart().replace(/^>[ \t]?/, "")); continue; }
    flushQuote();
    if (/^-{3,}$/.test(t)) { flushPara(); flushList(); out.push('<hr class="rdr-hr">'); continue; }
    if ((m = rawLine.match(/^(\s*)([-*•]|\d+\.)\s+(.+)$/))) {
      flushPara();
      listItems.push({ indent: m[1].length, ordered: /\d/.test(m[2]), number: Number(m[2].slice(0, -1)) || 1, text: m[3] });
      continue;
    }
    flushList(); para.push(rawLine.trimStart());
  }
  flushAll();
  if (codeLines.length) out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
  return out.join("");
}
