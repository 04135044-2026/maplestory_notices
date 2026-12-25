import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

test('calendar selections replace the entry, keep state and mobile day behavior', () => {
  const source = readFileSync('app/static/partial.js', 'utf8');
  const body = source.slice(source.indexOf('  function selectDay'), source.indexOf('  async function update'));
  const calls = [], state = {partial: {selector: '#calendar-content', kind: 'calendar'}, marker: 42};
  const url = new URL('https://example.test/calendar?month=2027-04&day=2027-04-12');
  let displayedURL = new URL('https://example.test/calendar');
  const panel = {dataset: {calendarPanel: '2027-04-12'}, cloneNode() { return this; }};
  const heading = {scrollIntoView() { calls.push('scroll'); }};
  const region = {dataset: {}, querySelectorAll() { return []; }, querySelector(s) {
    if (s === 'template[data-calendar-days]') return {content: {children: [panel]}};
    if (s.includes('>')) return {replaceWith(p) { assert.equal(p, panel); }};
    return heading;
  }};
  const context = {URL, displayedURL, document: {querySelector() { return region; }}, sameCalendar() { return true; },
    cancel() {}, focusHeading() {}, matchMedia() { return {matches: true}; },
    location: {href: displayedURL.href}, history: {state,
      replaceState(s, _, u) { this.state = s; calls.push('replace'); this.url = u; },
      pushState() { calls.push('push'); }},
    setURL() { calls.push('push'); }};
  vm.runInNewContext(body + '\nselectDay(new URL(' + JSON.stringify(url.href) + '), true);', context);
  assert.ok(!calls.includes('push'), 'date must not add a history entry');
  assert.equal(context.history.url.href || context.history.url, url.href);
  assert.equal(context.history.state.marker, 42);
  assert.equal(context.history.state.partial, state.partial);
  assert.ok(calls.includes('scroll'));
  vm.runInNewContext(body + '\nselectDay(new URL(' + JSON.stringify(url.href) + '), true);', context);
  assert.ok(!calls.includes('push'), 'repeated day must also replace');
});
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
  ['https://example.test/calendar?month=2026-01', 'https://example.test/calendar?month=2026-01&notice=x', '#calendar-content', 'notice'],
  ['https://example.test/qa?page=1', 'https://example.test/qa?page=2', '#qa-history', 'chat'],
  ['https://example.test/rewards?q=a', 'https://example.test/rewards?q=b', '#reward-content', 'chest'],
]) test(`partial history restores ${kind} using its existing region`, () => {
  const p = page(initial);
  p.pop(next, {partial: {selector, kind}});
  assert.deepEqual(p.requests, [next]);
});
