import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import * as core from '../shared/steer_core.js';

const incident = { business: 'product', business_label: 'Product', short_id: 'APP-1', severity_label: 'urgent', steer_card_code: 'P1', title: 'Request failed' };
const data = { alerts: ['Memory 91%', 'Product: 1 urgent alert', 'Product orchestrator offline', 'Spend cap reached', 'Disk / at 92%'], alert_levels: ['warn', 'crit', 'crit', 'warn', 'crit'], incident_watch: { present: true, active_alerts: [incident, incident] }, held_deliveries: [{ id: 2 }] };

test('model deduplicates incidents and summaries, then sorts severity and kind', () => {
  const m = core.needsYouModel(data);
  assert.equal(m.count, 6);
  assert.deepEqual(m.rows.map(r => `${r.level}:${r.kind}`), ['crit:incident', 'crit:agent', 'crit:machine', 'warn:delivery', 'warn:machine', 'warn:spend']);
  assert.equal(m.rows.filter(r => /urgent alert/.test(r.title)).length, 0);
  assert.equal(new Set(m.rows.map(r => r.id)).size, m.count);
  assert.equal(core.needsYouModel({ alerts: ["2 messages couldn't be delivered"], held_deliveries: [] }).count, 0);
  assert.ok(m.rows.every(r => core.isAuditId(r.id) && r.id !== 'needs-you'));
  assert.ok(m.allIds.every(id => !id.startsWith('sentry-incident-')));
  assert.equal(core.needsYouModel({ alerts: ['Other: 1 urgent alert'], incident_watch: data.incident_watch }).count, 2);
});

test('urgent summaries suppress only up to unique workspace-ID urgent coverage and retain explicit remainder', () => {
  const partial = core.needsYouModel({
    alerts: ['Product: 20 urgent alerts'],
    alert_levels: ['crit'],
    incident_watch: {
      present: true,
      businesses: [{ business: 'prod-ws', label: 'Product', active_p0: 20 }],
      active_alerts: [
        { business: 'prod-ws', business_label: 'Product', issue_id: '1', short_id: 'APP-1', severity_label: 'urgent', title: 'One' },
        { business: 'prod-ws', business_label: 'Product', issue_id: '1', short_id: 'APP-1', severity_label: 'urgent', title: 'Duplicate of one' },
        { business: 'prod-ws', business_label: 'Product', issue_id: '2', short_id: 'APP-2', severity_label: 'urgent', title: 'Two' },
        { business: 'prod-ws', business_label: 'Product', issue_id: '3', short_id: 'APP-3', severity_label: 'watch', title: 'Watch only' },
      ],
    },
  });
  const titles = partial.rows.map(r => r.title);
  assert.ok(titles.includes('Product: 18 more urgent alerts'));
  assert.equal(partial.rows.filter(r => r.kind === 'incident').length, 3);
  assert.equal(partial.rows.find(r => r.title === 'Product: 18 more urgent alerts').level, 'crit');

  const singular = core.needsYouModel({
    alerts: ['Product: 2 urgent alerts'],
    alert_levels: ['crit'],
    incident_watch: {
      present: true,
      businesses: [{ business: 'prod-ws', label: 'Product', active_p0: 2 }],
      active_alerts: [{ business: 'prod-ws', business_label: 'Product', issue_id: '1', short_id: 'APP-1', severity_label: 'urgent', title: 'One' }],
    },
  });
  assert.ok(singular.rows.some(r => r.title === 'Product: 1 more urgent alert'));

  const watchOnly = core.needsYouModel({
    alerts: ['Product: 2 urgent alerts'],
    alert_levels: ['crit'],
    incident_watch: {
      present: true,
      businesses: [{ business: 'prod-ws', label: 'Product', active_p0: 2 }],
      active_alerts: [{ business: 'prod-ws', business_label: 'Product', issue_id: '9', short_id: 'APP-9', severity_label: 'watch', title: 'Watch only' }],
    },
  });
  assert.ok(watchOnly.rows.some(r => r.title === 'Product: 2 urgent alerts'));

  const wrongWorkspace = core.needsYouModel({
    alerts: ['Product: 1 urgent alert'],
    alert_levels: ['crit'],
    incident_watch: {
      present: true,
      businesses: [{ business: 'prod-a', label: 'Product' }, { business: 'prod-b', label: 'Other' }],
      active_alerts: [{ business: 'prod-b', business_label: 'Product', issue_id: '1', short_id: 'OTH-1', severity_label: 'urgent', title: 'Wrong ws' }],
    },
  });
  assert.ok(wrongWorkspace.rows.some(r => r.title === 'Product: 1 urgent alert'));

  const ambiguousLabels = core.needsYouModel({
    alerts: ['Product: 1 urgent alert'],
    alert_levels: ['crit'],
    incident_watch: {
      present: true,
      businesses: [{ business: 'prod-a', label: 'Product' }, { business: 'prod-b', label: 'Product' }],
      active_alerts: [{ business: 'prod-a', business_label: 'Product', issue_id: '1', short_id: 'A-1', severity_label: 'urgent', title: 'Ambiguous' }],
    },
  });
  assert.ok(ambiguousLabels.rows.some(r => r.title === 'Product: 1 urgent alert'));
});

test('names and fallbacks stay scoped; ids never collide across kinds or duplicates', () => {
  assert.equal(core.needsItemName('memory'), 'memory');
  assert.match(core.auditAllNeedsPrompt(['memory', 'incident-watch']), /memory, incident-watch/);
  assert.equal(core.needsItemName('disk-root'), 'root disk');
  assert.equal(core.needsItemName('orchestrator-down-product'), 'Product orchestrator');
  assert.equal(core.needsItemName('alert-1', 'A new condition needing attention'), 'A new condition needing atte');
  const m = core.needsYouModel({ alerts: ['New condition', 'New condition', 'Memory 90%', 'Memory 99%', 'Another condition'] });
  assert.equal(m.count, 4);
  assert.equal(new Set(m.rows.map(r => r.id)).size, 4);
  assert.notEqual(core.needsAlertId('New condition'), core.needsAlertId('Another condition'));
  assert.equal(core.contextStarters('needs', 'memory', 'warn')[0].label, 'Audit memory');
  assert.equal(core.contextStarters('needs', 'memory', 'warn')[0].send, core.auditFixPrompt('needs', 'memory'));
});

test('bulk prompt accepts only distinct valid non-incident slugs, two minimum, eight maximum', () => {
  for (const ids of [null, [], ['memory'], ['memory', 'memory'], ['memory', 'sentry-incident-alert-1'], ['memory', 'bad\ntext']]) assert.equal(core.auditAllNeedsPrompt(ids), '');
  assert.equal(core.auditAllNeedsPrompt(['memory', 'disk-root']), 'Audit these open Steer Live alerts together: memory, disk-root. Find shared causes first, then propose fixes as one steer ask card. Change nothing until I approve.');
  const prompt = core.auditAllNeedsPrompt(Array.from({ length: 12 }, (_, i) => `alert-${i}`));
  assert.match(prompt, /alert-7\./);
  assert.doesNotMatch(prompt, /alert-8/);
});

test('shared core mirror is byte identical', () => {
  assert.deepEqual(fs.readFileSync(new URL('../shared/steer_core.js', import.meta.url)), fs.readFileSync(new URL('../herdr/steer/mods/steer/steer_core.js', import.meta.url)));
});

function phone() {
  const focused = [], scrolled = [];
  const ctx = { console, Set, Map, WORKSPACE_LIST: [{ id: 'product', label: 'Product' }], pulseTeams: {}, window: { SteerCore: core, addEventListener() {}, matchMedia: () => ({ matches: false }) }, localStorage: { getItem() {} }, document: { addEventListener() {}, querySelector: () => null, getElementById: id => ({ focus: () => focused.push(id), scrollIntoView: () => scrolled.push(id) }) }, esc: x => String(x).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;'), CARD_CODE_RE: /^[A-Z][1-9][0-9]*$/, safeHttpUrl: () => '', triggerHaptic() {}, fixTarget: () => ({ label: 'System' }), setTimeout() {}, fixButtonHtml: (kind, id, { label }) => `<button data-fix-id="${id}">${label}</button>` };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(new URL('../static/js/system.js', import.meta.url), 'utf8'), ctx);
  ctx.data = data;
  vm.runInContext('lastSystemData = data; systemSegment = "machine";', ctx);
  ctx.renderSystemPage = () => {};
  return { ctx, focused, scrolled };
}

test('phone accordion face only discloses, named actions and bulk button have separate scopes', () => {
  const { ctx, focused } = phone();
  let html = ctx.needsYouHtml(data);
  assert.match(html, /NEEDS YOU · 6/);
  assert.match(html, /Audit all \(4\)/);
  assert.match(html, /\+1 more/);
  assert.equal((html.match(/class="needs-face"/g) || []).length, 5);
  assert.match(html, /data-needs-id="memory" aria-expanded="false" aria-controls="needs-body-memory"/);
  assert.doesNotMatch(html, /Audit memory/);
  assert.match(html, /data-ctx-kind="needs" data-ctx-id="memory"/);
  assert.doesNotMatch(html, /Audit &amp; propose fix|fix-row is-solo|sys-alert-pill/);
  ctx.toggleNeedsRow('memory');
  html = ctx.needsYouHtml(data);
  assert.match(html, /data-needs-id="memory" aria-expanded="true"/);
  const body = html.match(/id="needs-body-memory"[^>]*>([\s\S]*?)<\/div><\/div>/)[1];
  assert.equal((body.match(/<button /g) || []).length, 1);
  assert.match(body, /class="fix-btn"[^>]*data-ctx-kind="needs" data-ctx-id="memory"[^>]*>Ask System…<\/button>/);
  assert.doesNotMatch(body, /data-fix-id|Audit/);
  assert.deepEqual(core.contextStarters('needs', 'memory', 'warn'), [
    { label: 'Audit memory', send: core.auditFixPrompt('needs', 'memory') },
    { label: 'Why now?…', fill: 'Why is this happening now? ' },
  ]);
  ctx.toggleNeedsRow('disk-root');
  html = ctx.needsYouHtml(data);
  assert.match(html, /data-needs-id="memory" aria-expanded="false"/);
  assert.match(html, /data-needs-id="disk-root" aria-expanded="true"/);
  ctx.needsRowKey({ key: 'Escape', preventDefault() {}, stopPropagation() {} }, { dataset: { needsId: 'disk-root' } });
  assert.match(ctx.needsYouHtml(data), /data-needs-id="disk-root" aria-expanded="false"/);
  assert.equal(focused.at(-1), 'needs-face-disk-root');
  ctx.toggleNeedsMore();
  assert.equal((ctx.needsYouHtml(data).match(/class="needs-face"/g) || []).length, 6);
  assert.doesNotMatch(ctx.needsYouHtml({ alerts: ['Memory 90%'] }), /Audit all/);
});

test('external jump expands a matching incident, including one beyond the overflow', () => {
  const { ctx, scrolled } = phone();
  ctx.focusSystemActiveAlerts('Product');
  const id = core.needsYouModel(data).rows[0].id;
  assert.equal(vm.runInContext(`openSystemTiles.has('needs:${id}')`, ctx), true);
  assert.equal(scrolled.at(-1), 'sysNeedsYou');
  ctx.data = { incident_watch: { active_alerts: Array.from({ length: 7 }, (_, i) => ({ ...incident, short_id: `APP-${i + 1}` })) } };
  vm.runInContext('lastSystemData = data;', ctx);
  ctx.focusSystemActiveAlerts('APP-7');
  const last = core.needsYouModel(ctx.data).rows.at(-1);
  assert.equal(vm.runInContext(`openSystemTiles.has('needs:${last.id}') && openSystemTiles.has('needs:more')`, ctx), true);
  assert.match(ctx.needsYouHtml(ctx.data), new RegExp(`data-needs-id="${last.id}" aria-expanded="true"`));
  ctx.needsYouHtml({ alerts: ['Memory 90%'] });
  assert.equal(vm.runInContext(`openSystemTiles.has('needs:${id}')`, ctx), false);
});

test('phone Ask click delegates the needs ref and renders the registry Audit starter inside the composer', () => {
  const { ctx } = phone();
  const listeners = {};
  ctx.document.addEventListener = (name, fn) => { listeners[name] = fn; };
  vm.runInContext(fs.readFileSync(new URL('../static/js/context_composer.js', import.meta.url), 'utf8'), ctx);
  let opened;
  ctx.openContextComposer = (ref, opts) => { opened = { ref, opts }; };
  ctx.ctxAskLabel = () => 'Operations';
  assert.match(ctx.needsYouHtml(data), />Ask Operations…<\/button>/);
  const page = {};
  const trigger = {
    dataset: { ctxKind: 'needs', ctxId: 'memory', ctxLevel: 'warn', ctxLabel: 'Memory 91%' },
    closest: selector => selector === '.composer-dock' ? null : page,
  };
  let prevented = false;
  listeners.click({ target: { closest: () => trigger }, preventDefault() { prevented = true; } });
  assert.ok(prevented);
  assert.equal(opened.ref.kind, 'needs');
  assert.equal(opened.ref.id, 'memory');
  assert.equal(opened.opts.page, page);
  const chips = ctx._ctxChipsHtml({ ref: opened.ref, level: opened.opts.level });
  assert.match(chips, /data-ctx-starter="0"[^>]*>Audit memory<\/button>/);
  assert.match(chips, /data-ctx-starter="1"[^>]*>Why now\?…<\/button>/);
});
