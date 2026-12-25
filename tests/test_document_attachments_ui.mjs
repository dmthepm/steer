import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const read = name => fs.readFileSync(new URL('../' + name, import.meta.url), 'utf8');
function helpers() {
  const messages = [];
  const ctx = vm.createContext({
    console, Set, Map, WeakMap, Promise, URL,
    toast: m => messages.push(m),
    FileReader: class {
      readAsDataURL(file) { this.result = 'data:application/octet-stream;base64,' + Buffer.from(file.content || 'safe').toString('base64'); this.onload(); }
    },
    document: { getElementById: () => null },
  });
  for (const f of ['image_files.js', 'ui_helpers.js']) vm.runInContext(read('static/js/' + f), ctx);
  ctx.toast = m => messages.push(m);
  return { ctx, messages };
}
const file = (name, size = 5, type = '') => ({ name, size, type });

test('both picker accept lists advertise every allowed document type', () => {
  for (const source of ['static/index.html', 'static/js/reply_dock.js']) {
    const accept = read(source).match(/accept="([^"]+)"/)[1].split(',');
    for (const ext of ['.md', '.markdown', '.txt', '.csv', '.json', '.pdf', '.docx', '.xlsx', '.pptx', 'image/*', 'application/pdf', 'text/csv', 'application/json']) assert.ok(accept.includes(ext), `${source}: ${ext}`);
  }
});

test('clipboard files and items support regular files and images without duplicates', () => {
  const { ctx } = helpers();
  const files = [file('report.pdf'), file('image.png', 5, 'image/png')];
  const items = files.map(f => ({ kind: 'file', getAsFile: () => f }));
  assert.deepEqual(Array.from(ctx.clipboardFiles({ files, items })), files);
  assert.deepEqual(Array.from(ctx.clipboardFiles({ items })), files);
  assert.deepEqual(Array.from(ctx.clipboardFiles(null)), []);
});

test('reply paste handles clipboardData.files, cancels browser insertion and refreshes send readiness', async () => {
  const { ctx } = helpers();
  const handlers = {};
  const ta = { dataset: {}, addEventListener: (name, fn) => { handlers[name] = fn; } };
  let received, prevented = false, refreshed = false;
  ctx.addSteerFiles = async (key, files) => { received = { key, files }; };
  ctx.bindSteerInput(ta, 'C1', () => { refreshed = true; });
  const files = [file('report.docx')];
  handlers.paste({ clipboardData: { files }, preventDefault() { prevented = true; } });
  await Promise.resolve();
  assert.equal(refreshed, true);
  assert.equal(prevented, true);
  assert.equal(received.key, 'C1');
  assert.deepEqual(Array.from(received.files), files);
});

test('shared file reader accepts documents, preserves extensions and enforces type, count, per-file and total caps', async () => {
  const { ctx, messages } = helpers();
  const list = [];
  for (const ext of ['pdf', 'docx', 'xlsx', 'pptx', 'csv', 'json']) {
    const one = [];
    assert.equal(await ctx.readDumpFiles([file('report.' + ext)], one), 1);
    assert.equal(one[0].name, 'report.' + ext);
    assert.equal(one[0].isImage, false);
  }
  assert.equal(await ctx.readDumpFiles([file('bad.html'), file('bad.svg', 5, 'image/svg+xml'), file('bad.exe', 5, 'text/plain')], list), 0);
  assert.equal(await ctx.readDumpFiles([file('big.pdf', 10 * 1024 * 1024 + 1)], list), 0);
  assert.match(messages.at(-1), /10 MiB/);
  assert.equal(await ctx.readDumpFiles([file('a.pdf', 10 * 1024 * 1024), file('b.pdf', 10 * 1024 * 1024), file('c.pdf')], list), 2);
  assert.match(messages.at(-1), /20 MiB/);
  const four = [];
  assert.equal(await ctx.readDumpFiles(Array.from({ length: 5 }, (_, n) => file(`${n}.json`)), four), 4);
  assert.match(messages.at(-1), /Max 4/);
});

test('both composers bind file drops and keep drag state when moving between children', () => {
  for (const [source, element] of [['static/js/app.js', 'composerEl'], ['static/js/reply_dock.js', 'box']]) {
    const text = read(source);
    for (const event of ['dragover', 'dragleave', 'drop']) assert.ok(text.includes(`${element}.addEventListener("${event}"`));
    assert.ok(text.includes(`${element}.contains(e.relatedTarget)`));
    assert.match(text, /classList\.remove\("drag-over"\)/);
  }
});

test('simultaneous paste and picker reads share the four-file limit', async () => {
  const { ctx } = helpers();
  const list = [];
  await Promise.all([ctx.readDumpFiles([file('1.pdf'), file('2.pdf'), file('3.pdf')], list),
    ctx.readDumpFiles([file('4.pdf'), file('5.pdf')], list)]);
  assert.equal(list.length, 4);
});

test('keyboard layout sync preserves Send readiness for file-only replies', () => {
  const { ctx } = helpers();
  const states = [];
  const mark = { classList: { toggle: (name, value) => states.push([name, value]) } };
  const ta = { value: '' };
  const dock = { classList: { contains: () => false }, style: { setProperty() {} },
    querySelector: selector => selector === 'textarea' ? ta : selector === '.composer-attach-bar.has-files' ? {} : mark,
    getBoundingClientRect: () => ({ height: 100 }) };
  ctx.growComposerInput = () => {};
  ctx.syncComposerDock(dock);
  assert.ok(states.some(([name, value]) => name === 'ready' && value === true));
});

test('pasted PDFs without filenames attach by MIME while spoofed disallowed extensions are rejected', async () => {
  const { ctx, messages } = helpers();
  const list = [];
  await ctx.readDumpFiles([
    file('', 5, 'application/pdf'),
    file('document', 5, 'application/pdf'),
    file('evil.html', 5, 'application/pdf'),
    file('evil.javascript', 5, 'application/pdf'),
    file('evil.php!', 5, 'application/pdf'),
    file('report', 5, 'constructor'),
  ], list);
  assert.equal(list.length, 2);
  assert.match(list[0].name, /\.pdf$/);
  assert.equal(list[1].name, 'document.pdf');
  assert.ok(messages.some(m => m.includes('PDF')));
});

test('extensionless empty-MIME PDF magic header attaches and file:// paste shows clear guidance', async () => {
  const { ctx, messages } = helpers();
  const list = [];
  const pdfBuf = new TextEncoder().encode('%PDF-1.7\n').buffer;
  const sniffFile = { name: 'Team-Invite', size: 9, type: '', slice: (a, b) => ({ arrayBuffer: async () => pdfBuf.slice(a, b) }) };
  await ctx.readDumpFiles([sniffFile], list);
  assert.equal(list.length, 1);
  assert.equal(list[0].name, 'Team-Invite.pdf');
  let prevented = false;
  const handled = ctx.interceptLinkPaste({
    clipboardData: { getData: t => t === 'text/plain' ? 'file:///var/mobile/Library/SMS/Attachments/Invite.pdf' : '' },
    preventDefault: () => { prevented = true; },
  }, []);
  assert.equal(handled, true);
  assert.equal(prevented, true);
  assert.ok(messages.some(m => m.includes('save to Files')));
});

test('formatLinkLabel prettifies raw Linear project URLs on card chips', () => {
  const { ctx } = helpers();
  const url = 'https://linear.app/acme/project/affiliates-discovery-9f8e7d6c5b4a/overview';
  assert.equal(ctx.formatLinkLabel({ label: url, url, kind: 'project' }, true), 'Affiliates discovery');
  assert.equal(ctx.formatLinkLabel({ label: '', url, kind: 'project' }, true), 'Affiliates discovery');
  assert.equal(ctx.formatLinkLabel({ label: 'Custom Name (PRJ-1)', url, kind: 'project' }, true), 'Custom Name');
});
