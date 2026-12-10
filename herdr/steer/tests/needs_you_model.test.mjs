import test from 'node:test';
import assert from 'node:assert/strict';
import { needsYouModel, auditAllNeedsPrompt } from '../mods/steer/steer_core.js';

test('desktop uses the shared ordering and excludes incidents from bulk audit', () => {
  const m = needsYouModel({ alerts: ['Memory 90%', 'Product: 1 urgent alert', 'Product orchestrator offline'], alert_levels: ['warn', 'crit', 'crit'], incident_watch: { businesses: [{ business: 'product', label: 'Product' }], active_alerts: [{ business: 'product', business_label: 'Product', short_id: 'APP-1', severity_label: 'urgent' }] } });
  assert.deepEqual(m.rows.map(r => r.kind), ['incident', 'agent', 'machine']);
  assert.equal(m.count, 3);
  assert.equal(m.rows[1].displayName, 'Product orchestrator');
  assert.equal(m.allIds.length, 2);
  assert.doesNotMatch(auditAllNeedsPrompt(m.allIds), /incident-/);
});
