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
