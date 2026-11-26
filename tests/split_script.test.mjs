// Separate offline UI state tests; pytest never starts Node.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../app/static/split.js', import.meta.url), 'utf8');
function harness(own = ['B2'], shared = ['B1'], unmapped = [], hints = {}, narrow = false, supportsScrollEnd = true) {
  const element = () => ({textContent:'',
    addEventListener(event, fn) { this[event] = fn; },
    removeEventListener(event, fn) { if (this[event] === fn) delete this[event]; },
    emit(event) { this[event]?.({}); },
  });
  const count = element(), label = element(), clear = element();
  const list = {children:[], replaceChildren(...items) {this.children = items;}};
  const warning = {hidden:true, querySelector:()=>list};
  const summary = {...element(),hidden:true}, sharedOnly = {...element(),hidden:true};
  const method = {value:'', focus(options) {this.focused = true; this.focusOptions = options;}};
  const form = {elements:{target:{value:''},parent:{value:''},title:{value:'New'},method}};
  const checks = ['B1','B2','B3'].flatMap(value => ['own','shared'].map(name => ({...element(),name,value,checked:false})));
  const link = {...element(),dataset:{method:'stable-method'}};
  const methods = [{id:'stable-method',parent:'activity',title:'<b>Method</b>',own,shared,unmapped,...hints},
    {id:'other-method',parent:'activity',title:'Other',own:['B1'],shared:[]},
    {id:'empty-method',parent:'activity',title:'Empty',own:[],shared:[]}];
  const data = {textContent:JSON.stringify(methods)};
  const pageScrolls = [];
  const blockElements = Object.fromEntries(['B1','B2','B3'].map((id,index) => {
    const classes = new Set();
    return [id,{classList:{add:name=>classes.add(name),remove:name=>classes.delete(name),contains:name=>classes.has(name)},
      getBoundingClientRect:()=>({top:100 + index * 200}),
      scrollIntoView:options=>pageScrolls.push({id,options,highlighted:classes.has('split-highlight')})}];
  }));
  const scrolls = [];
  const blocks = {...element(),scrollTop:50,scrollLeft:0,getBoundingClientRect:()=>({top:100}),
    scrollTo:options=>scrolls.push({...options,highlighted:Object.keys(blockElements).filter(id=>blockElements[id].classList.contains('split-highlight'))})};
  const timers = new Map();
  let timerID = 0, now = 0;
  const document = {
    ...element(),
    getElementById: id => ({'split-editor':form,'split-data':data,'selection-count':count,'editing-label':label,'clear-selections':clear,'unmapped-warning':warning,'summary-warning':summary,'shared-only-warning':sharedOnly,'split-blocks':blocks,...blockElements})[id],
    createElement: () => element(),
    querySelectorAll: selector => selector === '.split-edit' ? [link] : checks,
  };
  const window = {scrollX:0,scrollY:0,
    matchMedia(query) {assert.equal(query,'(max-width: 900px)'); return {matches:narrow};}};
  const scrollTarget = narrow ? document : blocks;
  if (supportsScrollEnd) scrollTarget.onscrollend = null;
  const advance = ms => {
    const until = now + ms;
    while (true) {
      const next = [...timers].sort((a,b)=>a[1].at-b[1].at || a[0]-b[0])[0];
      if (!next || next[1].at > until) break;
      const [id,timer] = next;
      timers.delete(id);
      now = timer.at;
      timer.fn();
    }
    now = until;
  };
  const move = (position, emit = true) => {
    if (narrow) window.scrollY = position;
    else blocks.scrollTop = position;
    if (emit) scrollTarget.emit('scroll');
  };
  vm.runInNewContext(source,{document,
    window,
    setTimeout(fn,delay) {timers.set(++timerID,{fn,delay,at:now+delay}); return timerID;},
    clearTimeout(id) {timers.delete(id);},
  });
  return {form,checks,link,count,label,clear,warning,list,summary,sharedOnly,blockElements,scrolls,timers,pageScrolls,scrollTarget,advance,move};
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
  assert.deepEqual(h.checks.filter(c=>c.checked).map(c=>[c.name,c.value]),[['shared','B1'],['own','B2']]);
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
  assert.equal(h.scrolls.length,0);
  assert.equal(h.timers.size,0);
});

test('desktop edit prioritizes method content and highlights before scrolling', () => {
  const h = harness(['B2'], ['B1']);
  h.link.click({preventDefault(){}});
  assert.equal(h.scrolls.length,1);
  assert.equal(h.scrolls[0].top,250);
  assert.equal(h.scrolls[0].behavior,'smooth');
  assert.equal(h.form.elements.method.focusOptions.preventScroll,true);
  assert.equal(h.pageScrolls.length,0);
  assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),false);
  assert.deepEqual(h.scrolls[0].highlighted,['B2']);
});

test('desktop edit without method content falls back to the first shared block in page order', () => {
  const h = harness([], ['B3','B1']);
  h.link.click({preventDefault(){}});
  assert.equal(h.scrolls[0].top,50);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),true);
  assert.equal(h.pageScrolls.length,0);
});

for (const own of [['B3','B2'], []]) test(`narrow screen uses page scrolling with own-first selection: ${own}`, () => {
  const h = harness(own, ['B3','B1'], [], {}, true);
  h.link.click({preventDefault(){}});
  const target = own.length ? 'B2' : 'B1';
  assert.equal(h.scrolls.length,0);
  assert.equal(h.pageScrolls.length,1);
  assert.equal(h.pageScrolls[0].id,target);
  assert.equal(h.pageScrolls[0].options.block,'start');
  assert.equal(h.pageScrolls[0].options.behavior,'smooth');
  assert.equal(h.pageScrolls[0].highlighted,true);
  assert.equal(h.blockElements[target].classList.contains('split-highlight'),true);
  assert.equal(h.form.elements.method.focusOptions.preventScroll,true);
});

test('switching edit removes the old highlight and cancels its timer', () => {
  const h = harness(['B3'], []);
  h.link.click({preventDefault(){}});
  assert.equal(h.blockElements.B3.classList.contains('split-highlight'),true);
  h.link.dataset.method = 'other-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.blockElements.B3.classList.contains('split-highlight'),false);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),true);
  assert.equal(h.timers.size,1);
});

test('switching to a method without selected blocks clears highlighting without scrolling', () => {
  const h = harness();
  h.link.click({preventDefault(){}});
  h.link.dataset.method = 'empty-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.scrolls.length,1);
  assert.equal(h.timers.size,0);
  assert.ok(Object.values(h.blockElements).every(b=>!b.classList.contains('split-highlight')));
});

test('historical view without an editor performs no interactions', () => {
  vm.runInNewContext(source,{document:{getElementById:()=>null}});
});

for (const narrow of [false,true]) {
  test(`highlight survives long scrolling and clears 1s after native scrollend; narrow=${narrow}`, () => {
    const h = harness(['B2'],['B1'],[],{},narrow);
    h.link.click({preventDefault(){}});
    for (let i = 1; i <= 20; i++) {
      h.move(i*100);
      h.advance(100);
      assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    }
    h.scrollTarget.emit('scrollend');
    h.advance(999);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    h.advance(1);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),false);
    assert.equal(h.timers.size,0);
    assert.equal(h.scrollTarget.scroll,undefined);
    assert.equal(h.scrollTarget.scrollend,undefined);
  });

  test(`without scrollend, position polling waits for 150ms of rest then 1s; narrow=${narrow}`, () => {
    const h = harness(['B2'],['B1'],[],{},narrow,false);
    h.link.click({preventDefault(){}});
    for (let i = 1; i <= 12; i++) {
      h.move(i*100,false);
      h.advance(150);
      assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    }
    h.advance(149);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    h.advance(1000);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    h.advance(1);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),false);
    assert.equal(h.timers.size,0);
  });

  for (const supported of [false,true]) test(`no scroll still clears highlight; narrow=${narrow}, native=${supported}`, () => {
    const h = harness(['B2'],['B1'],[],{},narrow,supported);
    h.link.click({preventDefault(){}});
    h.advance(1149);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
    h.advance(1);
    assert.equal(h.blockElements.B2.classList.contains('split-highlight'),false);
    assert.equal(h.timers.size,0);
    assert.equal(h.scrollTarget.scroll,undefined);
    assert.equal(h.scrollTarget.scrollend,undefined);
  });
}

test('a resumed scroll cancels the removal deadline until scrolling ends again', () => {
  const h = harness();
  h.link.click({preventDefault(){}});
  h.scrollTarget.emit('scrollend');
  h.advance(900);
  h.move(800);
  h.advance(500);
  assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
  h.scrollTarget.emit('scrollend');
  h.advance(999);
  assert.equal(h.blockElements.B2.classList.contains('split-highlight'),true);
  h.advance(1);
  assert.equal(h.blockElements.B2.classList.contains('split-highlight'),false);
});

test('rapid edits cancel old listeners and deadlines, including an already queued callback', () => {
  const h = harness();
  h.link.click({preventDefault(){}});
  const staleScrollEnd = h.scrollTarget.scrollend;
  h.scrollTarget.emit('scrollend');
  h.advance(900);
  h.link.dataset.method = 'other-method';
  h.link.click({preventDefault(){}});
  staleScrollEnd();
  h.advance(100);
  assert.equal(h.blockElements.B2.classList.contains('split-highlight'),false);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),true);
  h.scrollTarget.emit('scrollend');
  h.advance(999);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),true);
  h.advance(1);
  assert.equal(h.blockElements.B1.classList.contains('split-highlight'),false);
  assert.equal(h.timers.size,0);
  assert.equal(h.scrollTarget.scroll,undefined);
  assert.equal(h.scrollTarget.scrollend,undefined);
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

for (const summary_warning of [
  '這個方法目前有 10 條摘要。儲存後摘要會移除，在第 2 階段重新整理前不會恢復。',
  '這個方法目前有 9 條摘要。改變名稱或勾選的區塊後儲存，摘要會移除，在第 2 階段重新整理前不會恢復。',
]) test(`summary hint displays and clears when switching: ${summary_warning}`, () => {
  const h = harness(['B2'], ['B1'], [], {summary_warning});
  h.link.click({preventDefault(){}});
  assert.equal(h.summary.hidden,false);
  assert.equal(h.summary.textContent,summary_warning);
  assert.equal(h.sharedOnly.hidden,true);
  h.link.dataset.method = 'other-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.summary.hidden,true);
  assert.equal(h.summary.textContent,'');
  h.link.dataset.method = 'stable-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.summary.textContent,summary_warning);
});

test('shared-only hint uses text and clears or reappears when switching methods', () => {
  const text = '這個方法原本只有共用條件，儲存前至少要勾選一個方法內容。';
  const h = harness([], ['B1'], [], {shared_only_warning:text});
  h.link.click({preventDefault(){}});
  assert.equal(h.sharedOnly.hidden,false);
  assert.equal(h.sharedOnly.textContent,text);
  assert.equal(h.summary.hidden,true);
  h.link.dataset.method = 'other-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.sharedOnly.hidden,true);
  assert.equal(h.sharedOnly.textContent,'');
  h.link.dataset.method = 'stable-method';
  h.link.click({preventDefault(){}});
  assert.equal(h.sharedOnly.textContent,text);
});
