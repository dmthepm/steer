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

function _readerLinkAt(src, start, tables, allowEmptyLabel = false) {
  const cb = tables.bracket.get(start);
  if (cb === undefined || (!allowEmptyLabel && cb === start + 1) || src[cb + 1] !== "(") return null;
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
    if (ch === "!" && src[i + 1] === "[") {
      const link = _readerLinkAt(src, i + 1, tables, true);
      if (link) { out.push(esc(link.label)); i = link.end; continue; }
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
      const inline = _inlineReaderMd(item.text);
      const link = item.text.startsWith("[") && _readerLinkAt(item.text, 0, _readerScanTables(item.text));
      const linkOnly = link && link.end === item.text.length && inline.startsWith("<a ");
      out += `<li${linkOnly ? ' class="rdr-link-item"' : ""}>${inline}`;
      const begin = i;
      while (i < items.length && items[i].indent > first.indent) i++;
      if (i > begin) out += depth < 16 ? _readerListHtml(items.slice(begin, i), depth + 1) : items.slice(begin, i).map(it => _inlineReaderMd(it.text)).join(" ");
      out += "</li>";
    }
    out += `</${tag}>`;
  }
  return out;
}

const _READER_HEADING = /^(#{1,6})[ \t]/;
const _READER_FENCE = /^`{3,}/;

function _readerHeadingBase(lines) {
  let base = 6, width = 0;
  for (const line of lines) {
    const text = line.trim();
    const fence = text.match(_READER_FENCE)?.[0];
    if (fence) {
      if (!width) width = fence.length;
      else if (fence.length >= width && fence.length === text.length) width = 0;
    } else if (!width) {
      const heading = text.match(_READER_HEADING);
      if (heading) base = Math.min(base, heading[1].length);
    }
  }
  return base;
}

function _readerFigure(image) {
  const { id, w, h, alt, caption, alpha, density } = image;
  const label = alt || caption;
  return `<figure class="rdr-fig"><button type="button" class="rdr-fig-btn${alpha === true ? " is-alpha" : ""}" aria-label="View image full size${label ? ": " + esc(label) : ""}" style="width:${density === 2 ? w / 2 : w}px"><img class="rdr-img" src="/api/reading-images/${id}" width="${w}" height="${h}" alt="${esc(alt || "")}" loading="lazy" decoding="async"><span class="rdr-fig-expand" aria-hidden="true">⤢</span></button>${caption ? `<figcaption class="rdr-cap">${esc(caption)}</figcaption>` : ""}</figure>`;
}

function bindReaderFigures(page, safeUrl) {
  const figures = Array.from(page.querySelectorAll?.(".rdr-fig-btn") || []);
  const urls = figures.map(button => button.querySelector("img").getAttribute("src"));
  figures.forEach((button, index) => {
    const img = button.querySelector("img");
    const unavailable = () => {
      const row = document.createElement("div");
      row.className = "rdr-img-missing";
      row.textContent = "Image unavailable";
      if (safeUrl) {
        const link = document.createElement("a");
        link.href = safeUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Open original ↗";
        row.append(" · ", link);
      }
      button.replaceWith(row);
    };
    img.addEventListener("error", unavailable, { once: true });
    if (img.complete && !img.naturalWidth) unavailable();
    button.addEventListener("click", () => openLightboxUrls(urls, index, button));
  });
}

function renderReaderMarkdown(rawMd, depth = 0, images = [], shown = new Set()) {
  const text = String(rawMd || "").replace(/\r\n?/g, "\n").trim(); if (!text) return "";
  const lines = text.split("\n"), headingBase = _readerHeadingBase(lines);
  const out = []; let para = [], listItems = [], quoteLines = [], codeFence = "", codeLines = [];
  const flushPara = () => {
    if (!para.length) return;
    const inline = _inlineReaderMd(para.join("\n"));
    const bold = /^<strong>((?:[^<]|<(?!\/?strong>))*)<\/strong>$/.exec(inline);
    const quote = bold && bold[1].replace(/<[^>]*>/g, "").length < 200;
    out.push(bold ? `<blockquote class="rdr-quote${quote ? " rdr-pull" : ""}"><p>${bold[1]}</p></blockquote>`
      : `<p class="rdr-p">${inline}</p>`);
    para = [];
  };
  const flushList = () => { if (listItems.length) { out.push(_readerListHtml(listItems)); listItems = []; } };
  const flushQuote = () => {
    if (!quoteLines.length) return;
    const raw = quoteLines.join("\n");
    const html = depth < 16 ? renderReaderMarkdown(raw, depth + 1, images, shown) : _inlineReaderMd(raw);
    const singlePara = /^<p class="rdr-p">((?:[^<]|<(?!\/?p[ >]))*)<\/p>$/.exec(html);
    const pull = singlePara && singlePara[1].replace(/<[^>]*>/g, "").length < 200;
    out.push(`<blockquote class="rdr-quote${pull ? " rdr-pull" : ""}">${html}</blockquote>`);
    quoteLines = [];
  };
  const flushAll = () => { flushPara(); flushList(); flushQuote(); };
  for (const rawLine of lines) {
    const t = rawLine.trim();
    const fence = t.match(_READER_FENCE)?.[0];
    if (codeFence) {
      if (fence && fence.length >= codeFence.length && fence.length === t.length) {
        out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
        codeLines = []; codeFence = "";
      } else codeLines.push(rawLine);
      continue;
    }
    if (fence) { flushAll(); codeFence = fence; continue; }
    if (!t) { flushPara(); flushQuote(); continue; }
    let m;
    if ((m = t.match(/^!\[[^\]\n]{0,200}\]\(rimg:([a-f0-9]{24})\)$/u))) {
      flushAll();
      const image = Array.isArray(images) && images.slice(0, 6).find(it => it?.id === m[1]);
      if (image && !shown.has(image.id) && [image.w, image.h].every(n => Number.isInteger(n) && n >= 48 && n <= 1600)) {
        shown.add(image.id);
        out.push(_readerFigure(image));
      }
      continue;
    }
    if ((m = t.match(_READER_HEADING))) {
      flushAll();
      const tag = `h${Math.min(6, m[1].length - headingBase + 2)}`;
      out.push(`<${tag} class="rdr-${tag}">${_inlineReaderMd(t.slice(m[0].length).trimStart())}</${tag}>`);
      continue;
    }
    if ((m = t.match(/^>[ \t]?(.*)$/))) { flushPara(); flushList(); quoteLines.push(rawLine.trimStart().replace(/^>[ \t]?/, "")); continue; }
    flushQuote();
    if (/^-{3,}$/.test(t)) { flushPara(); flushList(); out.push('<div class="rdr-hr" role="separator">· · ·</div>'); continue; }
    if ((m = rawLine.match(/^([ \t]*)([-*•]|\d+\.)(?=[ \t])/)) && rawLine.slice(m[0].length).trim()) {
      flushPara();
      listItems.push({
        indent: m[1].length, ordered: /\d/.test(m[2]), number: Number(m[2].slice(0, -1)) || 1,
        text: rawLine.slice(m[0].length).trimStart(),
      });
      continue;
    }
    flushList(); para.push(rawLine.trimStart());
  }
  flushAll();
  if (codeLines.length) out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
  return out.join("");
}
