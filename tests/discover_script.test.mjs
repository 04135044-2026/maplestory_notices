// Run separately with node --test; pytest never executes Node.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../app/static/discover.js', import.meta.url), 'utf8');
function harness(active = true) {
  const elements = new Map();
  for (const id of ['discovery-progress', 'discovery-refresh', 'discovery-state', 'discovery-status-text', 'discovery-bar', 'discovery-percent', 'discovery-current', 'discovery-current-text', 'discovery-results']) {
    elements.set('#' + id, {
      hidden: false, dataset: {active: String(active)}, textContent: '', children: [], attrs: {},
      setAttribute(key, value) { this.attrs[key] = value; },
      removeAttribute(key) { delete this.attrs[key]; },
      remove() { this.removed = true; },
      replaceChildren(...children) { this.children = children; },
      set innerHTML(_) { throw Error('Unsafe HTML update'); },
    });
  }
  const pending = [], timers = [], events = {};
  let reloads = 0;
  vm.runInNewContext(source, {
    document: {querySelector: key => elements.get(key), createElement: () => ({textContent: ''})},
    window: {
      addEventListener: (key, fn) => { events[key] = fn; },
      setTimeout: (fn, ms) => timers.push({fn, ms}),
      location: {reload: () => { reloads += 1; }},
    },
    fetch: (url, options) => new Promise(resolve => pending.push({url, options, resolve})),
  });
  return {elements, pending, timers, events, reloads: () => reloads, tick: () => timers.shift().fn()};
}
const turn = () => new Promise(resolve => setImmediate(resolve));
const progress = (active = true) => ({active, processed: active ? 2 : 3, total: 3, percent: active ? 67 : 100, failed: 1, current_title: active ? '<script>notice</script>' : null, recent: [{title: '<script>name</script>', result: '未變更'}]});
const reply = (h, data) => h.pending.at(-1).resolve({ok: true, json: async () => data});

test('polls with GET every two seconds and writes safe text/progress', async () => {
  const h = harness();
  assert.equal(h.elements.get('#discovery-refresh').removed, true);
  assert.equal(h.timers[0].ms, 2000);
  h.tick();
  assert.equal(h.pending[0].url, '/discover/status.json');
  assert.equal(h.pending[0].options.method, undefined);
  assert.equal(h.pending[0].options.cache, 'no-store');
  reply(h, progress());
  await turn();
  assert.equal(h.elements.get('#discovery-bar').value, 2);
  assert.equal(h.elements.get('#discovery-bar').max, 3);
  assert.equal(h.elements.get('#discovery-current').attrs['aria-current'], 'step');
  assert.equal(h.elements.get('#discovery-current-text').textContent, '正在處理：<script>notice</script>');
  assert.equal(h.elements.get('#discovery-results').children[0].textContent, '<script>name</script>：未變更');
  assert.equal(h.timers[0].ms, 2000);
  assert.equal(h.reloads(), 0);
});

test('completion stops spinners, hides current title and reloads once', async () => {
  const h = harness();
  h.tick();
  reply(h, progress(false));
  await turn();
  assert.equal(h.elements.get('#discovery-state').attrs['aria-current'], undefined);
  assert.equal(h.elements.get('#discovery-current').hidden, true);
  assert.match(h.elements.get('#discovery-status-text').textContent, /全部處理完成：3 \/ 3 篇，失敗 1 篇/);
  assert.equal(h.reloads(), 1);
  assert.equal(h.timers.length, 0);
});

test('temporary HTTP failure retries polling without submitting work', async () => {
  const h = harness();
  h.tick();
  h.pending[0].resolve({ok: false, status: 503});
  await turn();
  assert.equal(h.timers[0].ms, 2000);
  assert.equal(h.reloads(), 0);
  h.tick();
  assert.equal(h.pending.length, 2);
  assert.equal(h.pending[1].options.method, undefined);
});

test('leaving the page prevents another poll or forced reload', async () => {
  const h = harness();
  h.tick();
  h.events.pagehide();
  reply(h, progress(false));
  await turn();
  assert.equal(h.reloads(), 0);
  assert.equal(h.timers.length, 0);
});

test('completed queue does not poll', () => {
  const h = harness(false);
  assert.equal(h.timers.length, 0);
  assert.equal(h.pending.length, 0);
});

test('leaving before the scheduled timer prevents any request', async () => {
  const h = harness();
  h.events.pagehide();
  await h.tick();
  assert.equal(h.pending.length, 0);
});
