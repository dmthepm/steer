import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';
import {releaseStripModel} from '../shared/steer_core.js';

function boot(fetchImpl = async () => ({ok:true})) {
  const host = {hidden:true,innerHTML:'',addEventListener(_kind,handler){this.click=handler;}};
  const calls = [];
  const context = vm.createContext({document:{getElementById:()=>host},window:{SteerCore:{releaseStripModel}},
    esc:s=>s,openDetail:code=>calls.push(['open',code]),loadState:()=>calls.push(['refresh']),
    toast:msg=>calls.push(['error',msg]),fetch:async(...args)=>{calls.push(args);return fetchImpl(...args);}});
  vm.runInContext(fs.readFileSync(new URL('../static/js/release_strip.js',import.meta.url),'utf8'),context);
  return {host,calls,ingest:raw=>{context.raw=raw;vm.runInContext('ingestReleaseUpdate(raw)',context);},
    click:selector=>host.click({target:{closest:s=>s===selector}})};
}

test('PWA strip validates rendering data and opens only the existing approval',async()=>{
  const app=boot();
  for(const raw of [null,{}, {tag:'v0.8.0;restart',code:'OS1'}, {tag:'v0.8.0',code:'<script>'}]) {
    app.ingest(raw);assert.equal(app.host.hidden,true);
  }
  app.ingest({tag:'v0.8.0',code:'OS1'});
  assert.equal(app.host.hidden,false);
  assert.match(app.host.innerHTML,/Steer v0.8.0 available/);
  assert.match(app.host.innerHTML,/aria-label="Dismiss this update"/);
  await app.click('[data-release-open]');
  assert.deepEqual(app.calls,[['open','OS1']]);
});

test('PWA dismissal persists the specific tag and a newer tag renders again',async()=>{
  const app=boot();app.ingest({tag:'v0.8.0',code:'OS1'});
  await app.click('[data-release-dismiss]');
  assert.equal(app.host.hidden,true);
  assert.equal(app.calls[0][0],'/api/release-strip/dismiss');
  assert.equal(app.calls[0][1].method,'POST');
  assert.deepEqual(JSON.parse(app.calls[0][1].body),{tag:'v0.8.0'});
  app.ingest(null);assert.equal(app.host.hidden,true);
  app.ingest({tag:'v0.9.0',code:'OS2'});assert.equal(app.host.hidden,false);
});

test('PWA failed dismissal preserves strip and duplicate clicks are guarded',async()=>{
  let settle;
  const app=boot(()=>new Promise(resolve=>{settle=resolve;}));
  app.ingest({tag:'v0.8.0',code:'OS1'});
  const first=app.click('[data-release-dismiss]');
  await app.click('[data-release-dismiss]');assert.equal(app.calls.length,1);
  settle({ok:false,status:503});await first;
  assert.equal(app.host.hidden,false);assert.equal(app.calls.at(-1)[0],'error');
});

test('PWA stale dismissal response preserves a newly discovered release',async()=>{
  let settle;const app=boot(()=>new Promise(resolve=>{settle=resolve;}));
  app.ingest({tag:'v0.8.0',code:'OS1'});const first=app.click('[data-release-dismiss]');
  app.ingest({tag:'v0.9.0',code:'OS2'});settle({ok:true});await first;
  assert.equal(app.host.hidden,false);assert.match(app.host.innerHTML,/v0.9.0/);
});
