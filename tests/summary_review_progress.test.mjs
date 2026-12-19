import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

for (const interacted of [false, true]) test(`progress preserves user work: ${interacted}`, async () => {
  const timers = [], listeners = {}, links = [];
  let reloads = 0;
  const status = {dataset: {summaryStatus: 'running'}, textContent: '', after: link => links.push(link)};
  let next = {dataset: {summaryStatus: 'running'}, textContent: '1/2'};
  const box = {checked: false, addEventListener() {}};
  const document = {
    querySelector: selector => selector === '[data-summary-status]' ? status : null,
    querySelectorAll: () => [box],
    addEventListener: (event, callback) => { listeners[event] = callback; },
    createElement: () => ({})
  };
  vm.runInNewContext(readFileSync('app/static/summary-review.js', 'utf8'), {
    document, setTimeout: fn => timers.push(fn),
    location: {href: 'http://localhost/review', reload: () => reloads++},
    fetch: async () => ({ok: true, text: async () => ''}),
    DOMParser: class { parseFromString() { return {querySelector: () => next}; } }
  });
  if (interacted) listeners.input();
  await timers.shift()();
  assert.equal(status.textContent, '1/2');
  assert.equal(reloads, 0);
  assert.equal(box.checked, false);
  next = {dataset: {summaryStatus: 'done'}, textContent: '2/2'};
  await timers.shift()();
  assert.equal(reloads, interacted ? 0 : 1);
  assert.equal(links.length, interacted ? 1 : 0);
  if (interacted) assert.equal(links[0].textContent, '有新的結果，重新整理');
});
