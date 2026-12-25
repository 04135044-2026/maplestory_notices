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
  const context = {restoring: null, viewGeneration: 0, URL, displayedURL, document: {querySelector() { return region; }}, sameCalendar() { return true; },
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
  const handlers = {}, requests = [], signals = [];
  const history = {state: null, replaceState(state) { this.state = state; }};
  const location = {href: initial, reload() { requests.push('reload'); }};
  const document = {querySelectorAll() { return []; }, querySelector() { return null; }, addEventListener() {}};
  const source = readFileSync('app/static/partial.js', 'utf8').split('// Place cards')[0];
  vm.runInNewContext(source, {location, history, document, URL, URLSearchParams, Image: class {},
    AbortController, setTimeout() {}, clearTimeout() {},
    fetch(url, options) { signals.push(options.signal); requests.push(url.href); return new Promise(() => {}); },
    addEventListener(k,f) { handlers[k]=f; }});
  return {requests, signals, pop(url, state=null) { location.href=url; handlers.popstate({state}); }};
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

for (const direction of ['back', 'forward']) test(`pending history request is cancelled on ${direction} to displayed content`, () => {
  const initial = 'https://example.test/qa?page=3';
  const p = page(initial);
  p.pop('https://example.test/qa?page=4', {partial: {selector: '#qa-history', kind: 'chat'}});
  p.pop(initial + '#question');
  assert.equal(p.signals[0].aborted, true);
  assert.equal(p.requests.length, 1);
});

function deferredPage(initial, calendar = false, savedView = null, storage = new Map(), entry = null) {
  const handlers = {}, clicks = {}, requests = [], frames = [], scrolls = [];
  let height = 900, y = 0, replacements = 0, writes = 0;
  const panel = {dataset: {calendarPanel: '2028-02-17'}, cloneNode() { return this; }};
  const heading = {focus(options) { this.focused = options; }};
  const detail = {open: false};
  const card = {querySelector() { return {textContent: '其他活動'}; }, querySelectorAll() { return [detail]; }};
  const unrelated = {open: false};
  const otherCard = {querySelector() { return {textContent: '??'}; }, querySelectorAll() { return [unrelated]; }};
  const region = {dataset: {calendarMonth: '2028-02'},
    replaceWith() { replacements++; height = 6000; }, querySelectorAll() { return []; },
    querySelector(s) {
      if (s === 'template[data-calendar-days]') return {content: {children: [panel]}};
      if (s.includes('>')) return {replaceWith() {}};
      if (s === '.calendar-details') return region;
      if (s === 'h1, h2, h3') return heading;
      return null;
    }};
  const document = {querySelectorAll(s) { return s === '.home-notice' ? [card, otherCard] : []; },
    querySelector(s) { if (s === 'main h1, main h2, main h3') return {focus() { assert.fail('must use replaced region heading'); }}; if (s === '[data-calendar-export-error]') return null; return calendar || s !== '#calendar-content' ? region : null; }, addEventListener(k, f) { clicks[k] = f; }};
  const location = {href: initial, origin: new URL(initial).origin, assign() { assert.fail('unexpected fallback'); }, reload() { assert.fail('unexpected reload'); }};
  const history = {state: {marker: 42, partialView: savedView, partialEntry: entry}, replaceState(state, _, url) { writes++; this.state = state; location.href = String(url); },
    pushState(state, _, url) { this.state = state; location.href = String(url); }};
  const context = {sessionStorage: {getItem(k) { return storage.get(k) ?? null; }, setItem(k,v) { storage.set(k,v); }}, document, location, history, URL, URLSearchParams, AbortController, Image: class {},
    matchMedia() { return {matches: false}; },
    scrollX: 0, get scrollY() { return y; },
    scrollTo({top}) { y = Math.min(top, height - 600); scrolls.push(y); },
    requestAnimationFrame(f) { frames.push(f); }, setTimeout() {}, clearTimeout() {},
    addEventListener(k, f) { handlers[k] = f; },
    fetch(url, options) { return new Promise(resolve => requests.push({url, signal: options.signal,
      resolve() { resolve({status: 200, text: async () => ''}); }})); },
    DOMParser: class { parseFromString() { return {title: 'restored', querySelector() { return region; }}; } }};
  vm.runInNewContext(readFileSync('app/static/partial.js', 'utf8').split('// Place cards')[0], context);
  writes = 0;
  return {handlers, requests, detail, unrelated, history, scrolls, heading, storage,
    get writes() { return writes; },
    scroll(top) { y = top; handlers.scroll?.(); },
    clickDate(url) {
      const link = {href: url, hasAttribute() { return false; }, matches() { return true; }};
      clicks.click({button: 0, target: {closest() { return link; }}, preventDefault() {}});
    },
    get replacements() { return replacements; },
    pop(url, view) { location.href = url; history.state = {partial: {selector: calendar ? '#calendar-content' : '#region', kind: 'filter'}, partialView: view}; handlers.popstate({state: history.state}); },
    async complete(i) { requests[i].resolve(); for (let n = 0; n < 10; n++) await Promise.resolve(); },
    flush() { while (frames.length) frames.shift()(); },
  };
}

test('pending month request is cancelled when history selects a preloaded date', async () => {
  const p = deferredPage('https://example.test/calendar?month=2028-02', true);
  p.pop('https://example.test/calendar?month=2028-03');
  p.pop('https://example.test/calendar?month=2028-02&day=2028-02-17');
  assert.equal(p.requests[0].signal.aborted, true);
  await p.complete(0);
  assert.equal(p.replacements, 0, 'late response must not replace selected date');
});

for (const route of ['/?q=chair', '/qa?page=7', '/rewards?type=hat', '/calendar?month=2028-03']) {
  test(`scroll is restored after partial content has height: ${route}`, async () => {
    const p = deferredPage('https://example.test' + route);
    p.pop('https://example.test' + route + '&next=1', {x: 0, y: 3700});
    assert.deepEqual(p.scrolls, []);
    await p.complete(0); p.flush();
    assert.deepEqual(p.scrolls, [3700]);
  });
}

for (const input of [{type: 'wheel'}, {type: 'touchmove'}, {type: 'keydown', key: 'PageDown'}]) {
  test(`user ${input.type} prevents delayed scroll restoration`, async () => {
    const p = deferredPage('https://example.test/qa?page=7');
    p.pop('https://example.test/qa?page=8', {x: 0, y: 3700});
    p.handlers[input.type](input);
    await p.complete(0); p.flush();
    assert.deepEqual(p.scrolls, []);
  });
}

test('home history entry restores only other activity disclosures before scrolling', () => {
  const p = deferredPage('https://example.test/');
  p.detail.open = true;
  p.handlers.pagehide();
  assert.equal(p.history.state.marker, 42);
  const saved = JSON.parse([...p.storage.values()][0]);
  p.detail.open = false;
  p.handlers.pageshow({persisted: false});
  assert.equal(p.detail.open, true);
  assert.equal(p.unrelated.open, false);
  p.flush();
  p.history.state = null;
  p.storage.clear();
  p.detail.open = false;
  p.handlers.pageshow({persisted: false});
  assert.equal(p.detail.open, false, 'fresh entry remains collapsed');
  assert.equal(saved.other.length, 1);
});

test('clicking a preloaded date aborts a pending month and ignores its late response', async () => {
  const p = deferredPage('https://example.test/calendar?month=2028-02', true);
  p.pop('https://example.test/calendar?month=2028-03');
  p.clickDate('https://example.test/calendar?month=2028-02&day=2028-02-17');
  assert.equal(p.requests[0].signal.aborted, true);
  await p.complete(0);
  assert.equal(p.replacements, 0);
});

for (const direction of ['back', 'forward']) test(`late response after ${direction} cannot replace displayed content`, async () => {
  const p = deferredPage('https://example.test/qa?page=7');
  p.pop('https://example.test/qa?page=8');
  p.pop('https://example.test/qa?page=7#question');
  await p.complete(0);
  assert.equal(p.replacements, 0);
});

test('R1 continuous scrolling does not consume history mutation budget', () => {
  const p = deferredPage('https://example.test/rewards/classes');
  for (let i = 0; i < 720; i++) p.scroll(i);
  assert.equal(p.writes, 0, 'scroll events must not mutate history');
  p.handlers.pagehide();
  assert.equal(JSON.parse([...p.storage.values()][0]).y, 719);
});
test('R2 early native restoration scroll cannot overwrite saved home view', () => {
  const saved = {x: 0, y: 1282, other: [true]};
  const p = deferredPage('https://example.test/', false, saved);
  p.scroll(153);
  assert.equal(p.history.state.partialView, saved);
  p.handlers.pageshow({persisted: false});
  assert.equal(p.detail.open, true);
  p.flush();
});

test('R4 restored partial page focuses its heading without scrolling', async () => {
  const p = deferredPage('https://example.test/qa?page=7');
  p.pop('https://example.test/qa?page=8', {x: 0, y: 3700});
  await p.complete(0); p.flush();
  assert.equal(p.heading.tabIndex, -1);
  assert.equal(p.heading.focused.preventScroll, true);
  assert.deepEqual(p.scrolls, [3700]);
});

for (const boundary of ['popstate', 'pagehide', 'beforeunload']) test(`R5 latest scroll survives ${boundary} without history writes`, () => {
  const p = deferredPage('https://example.test/qa?page=2');
  p.scroll(500);
  const entry = p.history.state.partialEntry;
  if (boundary === 'popstate') p.pop('https://example.test/qa?page=1');
  else p.handlers[boundary]?.();
  const restored = deferredPage('https://example.test/qa?page=2', false, null, p.storage, entry);
  restored.handlers.pageshow({persisted: false}); restored.flush();
  assert.deepEqual(restored.scrolls, [300], 'mock page clamps saved 500 to its current height');
});
for (const mode of ['pageshow', 'hash']) test(`R6 ${mode} restoration preserves focus`, () => {
  const p = deferredPage('https://example.test/qa?page=2');
  if (mode === 'pageshow') {
    p.history.state.partialView = {x: 0, y: 200};
    p.handlers.pageshow({persisted: false});
  } else p.pop('https://example.test/qa?page=2#question', {x: 0, y: 200});
  p.flush();
  assert.equal(p.heading.focused, undefined);
});

test('R2 user scroll before pageshow cancels restoration and permits fresh saving', () => {
  const p = deferredPage('https://example.test/', false, {x: 0, y: 1282, other: [true]});
  p.handlers.wheel({type: 'wheel'});
  p.scroll(220);
  p.handlers.pageshow({persisted: false}); p.flush();
  assert.deepEqual(p.scrolls, []);
  assert.equal(JSON.parse([...p.storage.values()][0]).y, 220);
});
