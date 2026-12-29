import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

for (const interacted of [false, true]) test(`progress preserves user work: ${interacted}`, async () => {
  const timers = [], listeners = {}, links = [];
  let reloads = 0;
  const status = {replaceChildren(text){this.textContent=text;},dataset: {summaryStatus: 'running'}, textContent: '', after: link => links.push(link)};
  let next = {dataset: {summaryStatus: 'running'}, childNodes: ['1/2']};
  const box = {checked: false, addEventListener() {}};
  const document = {
    querySelector: selector => selector === '[data-summary-status]' ? status : null,
    querySelectorAll: selector => selector === 'input[name=draft]' ? [box] : [],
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
  next = {dataset: {summaryStatus: 'done'}, childNodes: ['2/2']};
  await timers.shift()();
  assert.equal(reloads, interacted ? 0 : 1);
  assert.equal(links.length, interacted ? 1 : 0);
  if (interacted) assert.equal(links[0].textContent, '有新的結果，重新整理');
});

for (const headerBottom of [80, 196]) test(`evidence alignment respects header bottom ${headerBottom} for initialization and citation`, () => {
  const listeners = {}, cardListeners = {};
  const panel = {scrollTop: 0, getBoundingClientRect: () => ({top: 100}), querySelectorAll: () => []};
  let focused = false, highlighted = false, prevented = false;
  const source = {
    getBoundingClientRect: () => ({top: 400}),
    matches: selector => selector === '.summary-original',
    closest: selector => selector === '.summary-card' ? card : panel,
    focus: options => { assert.equal(options.preventScroll, true); focused = true; },
    classList: {add: () => { highlighted = true; }}
  };
  const card = {
    open: false, dataset: {startSource: 'source'}, querySelector: selector => selector === 'summary' ? {getBoundingClientRect: () => ({bottom: headerBottom})} : panel,
    addEventListener: (event, callback) => { cardListeners[event] = callback; }
  };
  vm.runInNewContext(readFileSync('app/static/summary-review.js', 'utf8'), {
    document: {
      querySelector: () => null,
      querySelectorAll: selector => selector === '.summary-card' ? [card] : [],
      addEventListener: (event, callback) => { listeners[event] = callback; },
      getElementById: () => source
    }
  });
  assert.equal(panel.scrollTop, 0);
  card.open = true;
  cardListeners.toggle();
  assert.equal(panel.scrollTop, 400 - Math.max(100, headerBottom));
  panel.scrollTop = 50;
  cardListeners.toggle();
  assert.equal(panel.scrollTop, 50);
  listeners.click({target: {closest: () => ({getAttribute: () => '#source'})}, preventDefault: () => { prevented = true; }});
  assert.equal(panel.scrollTop, 450 - Math.max(100, headerBottom));
  assert.ok(focused && highlighted && prevented);
});
