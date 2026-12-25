import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
function page(initial) {
  const handlers = {}, requests = [];
  const location = {href: initial, reload() { requests.push('reload'); }};
  const document = {querySelectorAll() { return []; }, querySelector() { return null; }, addEventListener() {}};
  const source = readFileSync('app/static/partial.js', 'utf8').split('// Place cards')[0];
  vm.runInNewContext(source, {location, document, URL, URLSearchParams, Image: class {},
    AbortController, setTimeout() {}, clearTimeout() {},
    fetch(url) { requests.push(url.href); return new Promise(() => {}); },
    addEventListener(k,f) { handlers[k]=f; }});
  return {requests, pop(url, state=null) { location.href=url; handlers.popstate({state}); }};
}
test('hash navigation and its back/forward entries never reload', () => {
  const p=page('https://example.test/activity/1');
  for (const hash of ['#one','#two','#one','']) p.pop('https://example.test/activity/1'+hash);
  assert.deepEqual(p.requests, []);
});
test('different query still uses the ordinary history fallback', () => {
  const p=page('https://example.test/?filter=one');
  p.pop('https://example.test/?filter=two');
  assert.deepEqual(p.requests, ['reload']);
});

for (const [initial, next, selector, kind] of [
  ['https://example.test/?filter=one', 'https://example.test/?filter=two', '#home-content', 'filter'],
  ['https://example.test/calendar?month=2026-01', 'https://example.test/calendar?month=2026-02', '#calendar-content', 'calendar'],
]) test(`partial history restores ${kind} using its existing region`, () => {
  const p = page(initial);
  p.pop(next, {partial: {selector, kind}});
  assert.deepEqual(p.requests, [next]);
});
