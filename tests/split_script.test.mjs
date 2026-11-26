// Separate offline UI state tests; pytest never starts Node.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../app/static/split.js', import.meta.url), 'utf8');
function harness(own = ['B2'], shared = ['B1'], unmapped = []) {
  const element = () => ({textContent:'', addEventListener(event, fn) { this[event] = fn; }});
  const count = element(), label = element(), clear = element();
  const list = {children:[], replaceChildren(...items) {this.children = items;}};
  const warning = {hidden:true, querySelector:()=>list};
  const method = {value:'', focus() {this.focused = true;}};
  const form = {elements:{target:{value:''},parent:{value:''},title:{value:'New'},method}};
  const checks = ['own','shared'].flatMap(name => ['B1','B2','B3'].map(value => ({...element(),name,value,checked:false})));
  const link = {...element(),dataset:{method:'stable-method'}};
  const data = {textContent:JSON.stringify([{id:'stable-method',parent:'activity',title:'<b>Method</b>',own,shared,unmapped}])};
  const document = {
    getElementById: id => ({'split-editor':form,'split-data':data,'selection-count':count,'editing-label':label,'clear-selections':clear,'unmapped-warning':warning})[id],
    createElement: () => element(),
    querySelectorAll: selector => selector === '.split-edit' ? [link] : checks,
  };
  vm.runInNewContext(source,{document});
  return {form,checks,link,count,label,clear,warning,list};
}

test('edit preselects method blocks, retains identity and counts both roles', () => {
  const h = harness();
  let prevented = false;
  h.link.click({preventDefault(){prevented=true;}});
  assert.equal(prevented,true);
  assert.equal(h.form.elements.target.value,'stable-method');
  assert.equal(h.form.elements.parent.value,'activity');
  assert.equal(h.form.elements.method.value,'<b>Method</b>');
  assert.equal(h.form.elements.method.focused,true);
  assert.equal(h.form.elements.title.value,'');
  assert.deepEqual(h.checks.filter(c=>c.checked).map(c=>[c.name,c.value]),[['own','B2'],['shared','B1']]);
  assert.match(h.count.textContent,/1 個方法內容、1 個共用條件/);
  assert.equal(h.label.textContent,'正在編輯：<b>Method</b>');
});

test('clear removes checks without clearing the edited name or method ID', () => {
  const h = harness();
  h.link.click({preventDefault(){}});
  h.clear.click({preventDefault(){}});
  assert.equal(h.checks.filter(c=>c.checked).length,0);
  assert.match(h.count.textContent,/0 個方法內容、0 個共用條件/);
  assert.equal(h.form.elements.method.value,'<b>Method</b>');
  assert.equal(h.form.elements.target.value,'stable-method');
});

test('stale-source edit receives no old selections', () => {
  const h = harness([],[]);
  h.checks.forEach(c=>{c.checked=true;});
  h.link.click({preventDefault(){}});
  assert.equal(h.checks.filter(c=>c.checked).length,0);
});

test('historical view without an editor performs no interactions', () => {
  vm.runInNewContext(source,{document:{getElementById:()=>null}});
});

test('unmapped sources are shown as text and cleared when editing a mapped method', () => {
  const h = harness(['B2'], [], ['<b>Unmapped original</b>']);
  h.link.click({preventDefault(){}});
  assert.equal(h.warning.hidden, false);
  assert.equal(h.list.children[0].textContent, '<b>Unmapped original</b>');
  const mapped = harness();
  mapped.warning.hidden = false;
  mapped.list.children = ['previous warning'];
  mapped.link.click({preventDefault(){}});
  assert.equal(mapped.warning.hidden, true);
  assert.deepEqual(mapped.list.children, []);
});
