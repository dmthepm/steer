// Clean Reader Markdown. Escape text leaves; link destinations stay opaque.

function _readerLinkAt(src, start) {
  let cb = start + 1, brackets = 1;
  for (; cb < src.length && src[cb] !== "\n"; cb++) {
    if (src[cb] === "\\") { cb++; continue; }
    if (src[cb] === "[") brackets++;
    if (src[cb] === "]" && --brackets === 0) break;
  }
  if (brackets || cb === start + 1 || src[cb + 1] !== "(") return null;
  let cp = cb + 2, parens = 1;
  for (; cp < src.length && cp - cb - 2 <= 2048; cp++) {
    if (/\s/.test(src[cp])) return null;
    if (src[cp] === "(") parens++;
    if (src[cp] === ")" && --parens === 0) break;
  }
  return parens || cp === cb + 2 ? null : { label: src.slice(start + 1, cb), href: src.slice(cb + 2, cp), end: cp + 1 };
}

function _inlineReaderMd(raw, depth = 0, links = true) {
  const src = String(raw || ""), out = [], emphasis = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (ch === "\\" && /[\\`*\[\]]/.test(src[i + 1] || "")) { out.push(esc(src[i + 1])); i += 2; continue; }
    if (ch === "\n") {
      const hardBreak = src.slice(0, i).endsWith("  ");
      if (hardBreak) while (out[out.length - 1] === " ") out.pop();
      out.push(hardBreak ? "<br>" : " "); emphasis.length = 0; i++; continue;
    }
    if (ch === "`") {
      let width = 1;
      while (src[i + width] === "`") width++;
      const marker = "`".repeat(width);
      let e = i + width;
      while ((e = src.indexOf(marker, e)) !== -1 && src[e + width] === "`") {
        while (src[e] === "`") e++;
      }
      if (e > i + width && !src.slice(i + width, e).includes("\n")) {
        out.push(`<code class="rdr-code">${esc(src.slice(i + width, e))}</code>`); i = e + width; continue;
      }
      out.push(esc(marker)); i += width; continue;
    }
    if (ch === "[" && links && depth < 16) {
      const link = _readerLinkAt(src, i);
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
