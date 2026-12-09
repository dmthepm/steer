// Clean Reader Markdown. Escape text leaves; link destinations stay opaque.

// Linear pre-scan per inline run so unmatched delimiters never rescan the
// rest of untrusted text: [ ] pairs honour escapes and stop at newlines,
// ( ) pairs stop at whitespace, and backtick runs are indexed by width.
function _readerScanTables(src) {
  const bracket = new Map(), paren = new Map(), ticks = new Map();
  let open = [];
  for (let k = 0; k < src.length; k++) {
    const c = src[k];
    if (c === "\\") k++;
    else if (c === "\n") open = [];
    else if (c === "[") open.push(k);
    else if (c === "]" && open.length) bracket.set(open.pop(), k);
  }
  open = [];
  for (let k = 0; k < src.length; k++) {
    const c = src[k];
    if (c === "(") open.push(k);
    else if (c === ")") { if (open.length) paren.set(open.pop(), k); }
    else if (/\s/.test(c)) open = [];
  }
  for (let k = 0; k < src.length; k++) {
    if (src[k] !== "`") continue;
    let w = 1;
    while (src[k + w] === "`") w++;
    if (!ticks.has(w)) ticks.set(w, { at: [], next: 0 });
    ticks.get(w).at.push(k); k += w - 1;
  }
  return { bracket, paren, ticks };
}

function _readerLinkAt(src, start, tables) {
  const cb = tables.bracket.get(start);
  if (cb === undefined || cb === start + 1 || src[cb + 1] !== "(") return null;
  const cp = tables.paren.get(cb + 1);
  return cp === undefined || cp === cb + 2 || cp - cb - 2 > 2048 ? null : { label: src.slice(start + 1, cb), href: src.slice(cb + 2, cp), end: cp + 1 };
}

function _inlineReaderMd(raw, depth = 0, links = true) {
  const src = String(raw || ""), out = [], emphasis = [], tables = _readerScanTables(src);
  let i = 0, lineEnd = -1;
  while (i < src.length) {
    const ch = src[i];
    if (ch === "\\" && /[\\`*\[\]]/.test(src[i + 1] || "")) { out.push(esc(src[i + 1])); i += 2; continue; }
    if (ch === "\n") {
      const hardBreak = src[i - 1] === " " && src[i - 2] === " ";
      if (hardBreak) while (out[out.length - 1] === " ") out.pop();
      out.push(hardBreak ? "<br>" : " "); emphasis.length = 0; i++; continue;
    }
    if (ch === "`") {
      let width = 1;
      while (src[i + width] === "`") width++;
      const marker = "`".repeat(width), run = tables.ticks.get(width);
      while (run && run.next < run.at.length && run.at[run.next] <= i) run.next++;
      const e = run && run.next < run.at.length ? run.at[run.next] : -1;
      if (lineEnd < i) { lineEnd = src.indexOf("\n", i); if (lineEnd === -1) lineEnd = src.length; }
      if (e > i && e < lineEnd) {
        out.push(`<code class="rdr-code">${esc(src.slice(i + width, e))}</code>`); i = e + width; continue;
      }
      out.push(esc(marker)); i += width; continue;
    }
    if (ch === "[" && links && depth < 16) {
      const link = _readerLinkAt(src, i, tables);
      if (link) {
        const safe = safeFeedUrl(link.href), label = _inlineReaderMd(link.label, depth + 1, false);
        out.push(safe ? `<a class="rdr-link" href="${esc(safe)}" ${_EXT}>${label}</a>` : `${label} (${esc(link.href)})`);
        i = link.end; continue;
      }
    }
    if (ch === "*") {
      let run = 1;
      while (src[i + run] === "*") run++;
      const canClose = i > 0 && !/\s/.test(src[i - 1]);
      const canOpen = i + run < src.length && !/\s/.test(src[i + run]);
      let left = run;
      while (left) {
        const top = emphasis[emphasis.length - 1];
        if (canClose && top && top.width <= left) {
          emphasis.pop();
          const tag = top.width === 2 ? "strong" : "em";
          out[top.index] = `<${tag}>`; out.push(`</${tag}>`); left -= top.width;
        } else {
          const width = left === 3 ? 1 : Math.min(2, left);
          if (canOpen && emphasis.length < 16) emphasis.push({ width, index: out.length });
          out.push("*".repeat(width)); left -= width;
        }
      }
      i += run; continue;
    }
    out.push(esc(ch)); i++;
  }
  return out.join("");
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
