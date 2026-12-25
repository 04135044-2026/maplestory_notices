import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function page(hash = '') {
  const listeners = {};
  const rows = Array.from({length: 55}, () => ({hidden: false}));
  const button = {hidden: true, textContent: '顯示全部 55 次獎勵 ＋', attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(k, fn) { this[k] = fn; }};
  const block = {
    querySelector(selector) { return selector === '.reward-toggle' ? button : null; },
    querySelectorAll(selector) { return selector === '.reward-row' ? rows : []; },
    contains(target) { return rows.includes(target); },
  };
  const method = {querySelectorAll() { return [block]; }, parentElement: null};
  const detail = {tagName: 'DETAILS', open: false, parentElement: null};
  const question = {id: 'activity-question', open: true};
  const questionLink = {dataset: {disclosure: 'activity-question'}, attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(k, fn) { this[k] = fn; }};
  rows[39].parentElement = detail;
  const document = {
    querySelector() { return null; },
    addEventListener(k, fn) { listeners[k] = fn; },
    querySelectorAll(selector) { return selector === '[data-reward-block]' ? [block] : selector === '[data-disclosure]' ? [questionLink] : []; },
    getElementById(id) { return {'method': method, 'row40': rows[39], 'original-method': detail, 'activity-question': question}[id]; },
  };
  vm.runInNewContext(readFileSync('app/static/note-images.js', 'utf8'), {
    document, location: {hash}, addEventListener(k, fn) { listeners[k] = fn; },
    HTMLDetailsElement: class {},
  });
  return {rows, button, detail, listeners, question, questionLink};
}

test('long rewards progressively enhance to 18 rows and keyboard-native toggle expands all', () => {
  const {rows, button} = page();
  assert.equal(rows.filter(row => !row.hidden).length, 18);
  assert.equal(button.hidden, false);
  assert.equal(button.attrs['aria-expanded'], 'false');
  button.click();
  assert.equal(rows.filter(row => !row.hidden).length, 55);
  assert.equal(button.attrs['aria-expanded'], 'true');
  button.click();
  assert.equal(rows.filter(row => !row.hidden).length, 18);
});

test('question link toggles one progressively enhanced form', () => {
  const {question, questionLink} = page();
  assert.equal(question.open, false);
  questionLink.click({preventDefault() {}});
  assert.equal(question.open, true);
  assert.equal(questionLink.attrs['aria-expanded'], 'true');
  questionLink.click({preventDefault() {}});
  assert.equal(question.open, false);
  assert.equal(page('#activity-question').question.open, true);
});

test('initial hidden row hash expands rewards and opens ancestor original', () => {
  const {rows, detail} = page('#row40');
  assert.equal(rows[39].hidden, false);
  assert.equal(detail.open, true);
});

test('shared method anchor expands all its rewards', () => {
  const {rows} = page('#method');
  assert.equal(rows.filter(row => !row.hidden).length, 55);
});

test('original links reopen the same closed target on every click', () => {
  const {detail, listeners} = page();
  const link = {getAttribute() { return '#original-method'; }};
  const event = {target: {closest() { return link; }}};
  assert.equal(typeof listeners.click, 'function');
  listeners.click(event);
  assert.equal(detail.open, true);
  detail.open = false;
  listeners.click(event);
  assert.equal(detail.open, true);
});

test('comparison controls preserve heading position and synchronize native details', () => {
  const summary = {}, attrs = {}, handlers = {}, classes = new Set();
  let button, shift;
  const panel = {id: 'original-one', open: false,
    querySelector() { return summary; }, addEventListener(k, fn) { handlers[k] = fn; }};
  const method = {id: 'one', classList: {toggle(k, on) { on ? classes.add(k) : classes.delete(k); }},
    querySelector(s) { return s === '[data-method-original]' ? panel : {append(b) { button = b; }}; },
    getBoundingClientRect() { return {top: panel.open ? 130 : 100}; }};
  const document = {querySelector() { return null; },
    querySelectorAll() { return [method]; },
    documentElement: {style: {setProperty() {}}, scrollHeight: 1000},
    body: {append() {}},
    createElement() { return {style: {}, setAttribute(k,v) { attrs[k]=v; }, addEventListener(k,fn) { this[k]=fn; }}; }};
  const source = readFileSync('app/static/note-images.js', 'utf8').split('// Native details')[1];
  vm.runInNewContext(source.slice(source.indexOf('(() =>')), {document, location: {hash: ''},
    innerHeight: 600, scrollY: 0, addEventListener() {}, scrollBy(v) { shift=v.top; }});
  assert.equal(summary.hidden, true);
  assert.equal(attrs['aria-expanded'], 'false');
  button.click();
  assert.equal(panel.open, true);
  assert.equal(button.textContent, '收合官方原文 −');
  assert.equal(shift, 30);
  assert.ok(classes.has('original-open'));
  button.click();
  assert.equal(attrs['aria-expanded'], 'false');
  assert.equal(shift, -30);
  panel.open = true;
  handlers.toggle();
  assert.equal(attrs['aria-expanded'], 'true');
});

test('sticky navigation selects the last visible method at page end and reveals its tab', () => {
  const listeners = {}, attrs = [{}, {}];
  const links = attrs.map((a, i) => ({hash: `#m${i}`, hasAttribute(k) { return k in a; },
    setAttribute(k,v) { a[k]=v; }, removeAttribute(k) { delete a[k]; },
    addEventListener() {},
    getBoundingClientRect() { return {left: i*120, right: i*120+120}; }}));
  const nav = {scrollLeft: 0, querySelectorAll() { return links; },
    getBoundingClientRect() { return {height: 45, left: 0, right: 120}; }};
  const methods = [0,1].map(i => ({id: `m${i}`, querySelector() { return null; },
    getBoundingClientRect() { return {top: i === 0 ? -200 : 150}; }}));
  const document = {querySelector() { return nav; }, querySelectorAll() { return methods; },
    documentElement: {scrollHeight: 1000, style: {setProperty() {}}}};
  const source = readFileSync('app/static/note-images.js', 'utf8').split('// Native details')[1];
  const context = {document, location: {hash: ''}, innerHeight: 600, scrollY: 0,
    addEventListener(k,f) { listeners[k]=f; }};
  vm.runInNewContext(source.slice(source.indexOf('(() =>')), context);
  assert.equal(attrs[0]['aria-current'], 'location');
  context.scrollY = 400;
  listeners.scroll();
  assert.equal(attrs[1]['aria-current'], 'location');
  assert.equal(attrs[0]['aria-current'], undefined);
  assert.equal(nav.scrollLeft, 120);
});

test('original images are requested only after their details open', () => {
  let toggle;
  class Details {}
  const detail = new Details();
  const image = {dataset: {src: '/images/example'}, closest() { return detail; },
    removeAttribute(k) { delete this.dataset[k.slice(5)]; }};
  detail.querySelectorAll = () => [image];
  const source = readFileSync('app/static/note-images.js', 'utf8').split('// Keep the complete')[0];
  vm.runInNewContext(source, {HTMLDetailsElement: Details,
    document: {addEventListener(k,f) { toggle=f; }}});
  toggle({target: detail});
  assert.equal(image.src, undefined);
  detail.open = true;
  toggle({target: detail});
  assert.equal(image.src, '/images/example');
  assert.equal(image.dataset.src, undefined);
});

// Model document height and scroll clamping so page-end compensation is exercised.
function comparisonPage(hash = '') {
  const listeners = {}, frames = [], attrs = [{}, {}, {}];
  let y = 400, contentHeight = 1000, spacer, alignmentCount = 0;
  const links = attrs.map((a, i) => ({hash: `#m${i}`,
    addEventListener(k, f) { this[k] = f; }, hasAttribute(k) { return k in a; },
    setAttribute(k,v) { a[k] = v; }, removeAttribute(k) { delete a[k]; },
    getBoundingClientRect() { return {left: 0, right: 100}; }}));
  const nav = {querySelectorAll() { return links; }, getBoundingClientRect() { return {height: 48, left: 0, right: 300}; }};
  let button;
  const panel = {id: 'original-m0', open: false, matches() { return true; },
    closest() { return methods[0]; }, querySelector() { return {}; }, addEventListener() {}};
  const methods = [0, 1, 2].map(i => ({id: `m${i}`, matches() { return false; },
    classList: {toggle(k, open) { if (i === 0) contentHeight = open ? 700 : 1000; }},
    querySelector(s) { return i === 0 ? s === '[data-method-original]' ? panel : {append(b) { button = b; }} : null; },
    style: {outline: ''}, addEventListener(k, f) { this[k] = f; },
    focus(options) { this.focused = options; },
    scrollIntoView() { alignmentCount++; y = 352; },
    getBoundingClientRect() { return {top: (i === 2 ? 900 : panel.open ? 700 : 400) - y}; }}));
  const root = {style: {setProperty() {}}, get scrollHeight() { return contentHeight + Number.parseFloat(spacer?.style.height || 0); }};
  const document = {documentElement: root, body: {append(el) { spacer = el; }},
    createElement() { return {style: {}, setAttribute() {}, addEventListener(k, f) { this[k] = f; }}; },
    querySelector() { return nav; }, querySelectorAll() { return methods; },
    getElementById(id) { return id === panel.id ? panel : methods.find(m => m.id === id); }};
  const history = {state: {marker: 42}, replaceState(state, _, hash) { this.state = state; context.location.hash = hash; }};
  const context = {document, history, location: {hash}, innerHeight: 600,
    get scrollY() { return y; },
    addEventListener(k, f) { listeners[k] = f; }, requestAnimationFrame(f) { frames.push(f); },
    scrollBy({top}) { y = Math.max(0, Math.min(root.scrollHeight - 600, y + top)); }};
  const source = readFileSync('app/static/note-images.js', 'utf8').split('// Native details')[1];
  vm.runInNewContext(source.slice(source.indexOf('(() =>')), context);
  return {listeners, links, attrs, methods, panel, button, root, context,
    get spacer() { return spacer; }, get y() { return y; },
    get alignmentCount() { return alignmentCount; },
    flush() { while (frames.length) frames.shift()(); }};
}

test('method clicks replace URL and explicitly align without native hash navigation', () => {
  const p = comparisonPage();
  let prevented = false;
  p.links[1].click({button: 0, preventDefault() { prevented = true; }});
  assert.equal(prevented, true, 'prevent native hash history entry');
  assert.equal(p.context.location.hash, '#m1');
  assert.equal(p.context.history.state.marker, 42);
  p.flush();
  assert.ok(p.alignmentCount > 0);
  assert.equal(p.attrs[1]['aria-current'], 'location');
});

test('original hash aligns after native load and restored history scrolling', () => {
  const p = comparisonPage('#original-m0');
  for (const type of ['load', 'pageshow', 'hashchange']) {
    const before = p.alignmentCount;
    p.listeners[type]();
    assert.equal(p.alignmentCount, before);
    p.flush();
    assert.equal(p.alignmentCount, before + 1);
    assert.equal(p.methods[0].getBoundingClientRect().top, 48);
  }
});

test('same-row navigation picks first unless clicked, including at page end', () => {
  const p = comparisonPage();
  // Page-end selection normally wins, but the clicked card has priority.
  assert.equal(p.attrs[2]['aria-current'], 'location');
  p.links[1].click();
  p.listeners.scroll();
  assert.equal(p.attrs[1]['aria-current'], 'location');
  p.listeners.wheel({type: 'wheel'});
  p.listeners.scroll();
  assert.equal(p.attrs[2]['aria-current'], 'location');
  // Move away from the end, retaining two headings in the same row.
  p.methods[0].scrollIntoView();
  p.listeners.scroll();
  assert.equal(p.attrs[0]['aria-current'], 'location');
  p.links[1].click();
  p.listeners.scroll();
  assert.equal(p.attrs[1]['aria-current'], 'location');
  p.listeners.keydown({type: 'keydown', key: 'ArrowDown'});
  p.listeners.scroll();
  assert.equal(p.attrs[0]['aria-current'], 'location');
});

test('page-end expansion and collapse reserve only required room until user scrolls', () => {
  const p = comparisonPage();
  const top = p.methods[0].getBoundingClientRect().top;
  p.button.click();
  assert.equal(p.methods[0].getBoundingClientRect().top, top);
  assert.ok(Number.parseFloat(p.spacer.style.height) > 0);
  p.button.click();
  assert.equal(p.methods[0].getBoundingClientRect().top, top);
  p.listeners.touchmove({type: 'touchmove'});
  assert.equal(p.spacer.style.height, '0px');
});

test('completed and unfinished original panels share comparison selectors', () => {
  const css = readFileSync('app/templates/activity_style.html', 'utf8');
  assert.match(css, /\.original-open > \[data-method-original\] \{[^}]*position: sticky/);
  assert.match(css, /\.note-method > \[data-method-original\] \{ margin: 0/);
  assert.doesNotMatch(css, /\.method-originals/);
  assert.equal(readFileSync('tests/partial_history.test.mjs', 'utf8').charCodeAt(0) === 0xFEFF, false);
});

test('modified method clicks retain native navigation', () => {
  for (const options of [{ctrlKey: true}, {metaKey: true}, {shiftKey: true}, {altKey: true}, {button: 1}]) {
    const p = comparisonPage();
    p.links[1].click({...options, preventDefault() { assert.fail('native click intercepted'); }});
    assert.equal(p.context.location.hash, '');
  }
});

test('method activation moves keyboard focus into the selected content', () => {
  const p = comparisonPage();
  p.links[1].click();
  p.flush();
  assert.equal(p.methods[1].tabIndex, -1);
  assert.equal(p.methods[1].focused?.preventScroll, true);
});

test('R3 method container outline is suppressed only until blur', () => {
  const p = comparisonPage();
  p.links[1].click({preventDefault() {}});
  assert.equal(p.methods[1].style.outline, 'none');
  p.methods[1].blur();
  assert.equal(p.methods[1].style.outline, '');
});
