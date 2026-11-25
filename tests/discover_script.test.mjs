// Run separately with node --test; pytest never executes Node.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../app/static/discover.js', import.meta.url), 'utf8');

function harness(present = true) {
  const elements = new Map();
  for (const id of ['process-all', 'batch-progress', 'batch-status', 'batch-results', 'stop-processing']) {
    elements.set(id, {
      hidden: true, disabled: false, dataset: {total: '7'}, textContent: '', children: [],
      addEventListener(name, fn) { this[name] = fn; },
      append(child) { this.children.push(child); },
    });
  }
  const pending = [], alerts = [], events = {};
  let reloads = 0;
  const document = {
    getElementById: id => present ? elements.get(id) : null,
    querySelectorAll: () => [elements.get('process-all')],
    createElement: () => ({textContent: ''}),
  };
  const window = {
    addEventListener: (event, fn) => { events[event] = fn; },
    alert: text => alerts.push(text),
    location: { reload: () => { reloads += 1; } },
  };
  vm.runInNewContext(source, {
    document, window, URLSearchParams,
    fetch: (url, options) => new Promise(resolve => pending.push({url, options, resolve})),
  });
  return {
    elements, pending, alerts, events, reloads: () => reloads,
    start: () => elements.get('process-all').click(),
    stop: () => elements.get('stop-processing').click(),
  };
}

const turn = () => new Promise(resolve => setImmediate(resolve));
const item = (id, result = '待整理') => ({id, title: `<script>${id}</script>`, result});
const reply = (request, items, remaining) => request.resolve({
  ok: true, status: 200, json: async () => ({items, remaining}),
});

test('sequential batches keep going after item failures and show safe results', async () => {
  const h = harness();
  assert.equal(h.elements.get('process-all').hidden, false);
  const finished = h.start();
  assert.equal(h.pending.length, 1);
  assert.equal(h.pending[0].url, '/discover/continue.json');
  assert.equal(h.pending[0].options.method, 'POST');
  assert.equal(h.pending[0].options.body.toString(), 'action=continue');
  await h.start(); // A repeated click must not start a second loop.
  assert.equal(h.pending.length, 1);
  reply(h.pending[0], [item('1', '官網回應 HTTP 404。'), ...[2, 3, 4, 5].map(i => item(String(i)))], 2);
  await turn();
  assert.equal(h.pending.length, 2);
  assert.match(h.elements.get('batch-status').textContent, /已完成 5 \/ 7 篇（第 2 批）/);
  assert.match(h.elements.get('batch-results').children[0].textContent, /<script>1<\/script>：官網回應 HTTP 404/);
  reply(h.pending[1], [item('6'), item('7')], 0);
  await finished;
  assert.equal(h.pending.length, 2);
  assert.equal(h.elements.get('batch-results').children.length, 7);
  assert.equal(h.reloads(), 1);
});

test('stop lets the current batch finish and prevents the next request', async () => {
  const h = harness();
  const finished = h.start();
  h.stop();
  assert.equal(h.reloads(), 0);
  assert.match(h.elements.get('batch-status').textContent, /目前這批完成後停止/);
  reply(h.pending[0], [item('1')], 6);
  await finished;
  assert.equal(h.pending.length, 1);
  assert.equal(h.reloads(), 1);
});

test('409 stops with a Chinese prompt and reloads without another request', async () => {
  const h = harness();
  const finished = h.start();
  h.pending[0].resolve({ok: false, status: 409});
  await finished;
  assert.deepEqual(h.alerts, ['另一個處理正在進行']);
  assert.equal(h.pending.length, 1);
  assert.equal(h.reloads(), 1);
});

test('leaving the page prevents further batches and a forced reload', async () => {
  const h = harness();
  const finished = h.start();
  h.events.pagehide();
  reply(h.pending[0], [item('1')], 6);
  await finished;
  assert.equal(h.pending.length, 1);
  assert.equal(h.reloads(), 0);
});

test('no pending jobs requires no controls or requests', () => {
  assert.equal(harness(false).pending.length, 0);
});
