import assert from 'node:assert/strict';
import {test} from 'node:test';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function setup(missing=false) {
  const listeners = {}, fields = new Map(), saved = {}, details = {open:false};
  const marker = {value:'2', dataset:{}, closest:() => ({remove:() => {marker.removed=true;}})};
  function field(name, value='old') {
    const f = {name, value, type:'textarea', style:{}, scrollHeight:20,
      getAttribute:()=>'image-confirm', closest:()=>details,
      dispatchEvent:()=>listeners.input({target:f})};
    fields.set(name, f); return f;
  }
  for (const key of ['name','pack','price','currency','limit','limit_marker','section']) field('abc-2-'+key);
  for (const key of ['title','text','kind','unreadable']) field('abc-'+key);
  const buttons = [];
  const document = {
    querySelector:s=>s==='[data-add-row="abc"]' ? {click:()=>{
      marker.value='new1'; missing=false;
      for(const key of ['name','pack','price','currency','limit','limit_marker','section']) field('abc-new1-'+key,'');
    }} : s.includes('tr:last-child') ? marker : null,
    querySelectorAll:s=>s === '[form="image-confirm"][name]' ? [...fields.values()] : [],
    getElementsByName:n=>n==='abc-row' ? (missing ? [] : [marker]) : fields.has(n) ? [fields.get(n)] : [],
    addEventListener:(n,fn)=>{const prev=listeners[n]; listeners[n]=e=>{prev?.(e);fn(e);};}
  };
  const context = {document, window:{addEventListener:()=>{},matchMedia:()=>({matches:true})},
    sessionStorage:{getItem:()=>null,setItem:(k,v)=>{saved[k]=JSON.parse(v);}},
    requestAnimationFrame:fn=>fn(), Event:class {}, confirm:()=>true};
  vm.runInNewContext(readFileSync('app/static/image-review.js','utf8'),context);
  function adopt(path,value,provider='Codex') {
    const button = {dataset:{adopt:'abc-'+path,value,provider}, textContent:'採用 '+provider,
      hasAttribute:()=>false, setAttribute(k,v){this[k]=v;},
      closest:()=>({querySelectorAll:()=>buttons})};
    buttons.push(button);
    listeners.click({target:{closest:()=>button}}); return button;
  }
  return {fields,marker,adopt,saved,details};
}
for (const key of ['name','pack','price','currency','limit','limit_marker','section']) {
  for (const value of ['new','']) test(`cell ${key} adopts ${JSON.stringify(value)} only`,()=>{
    const s=setup(), b=s.adopt('rows-2-'+key,value);
    assert.equal(s.fields.get('abc-2-'+key).value,value);
    assert.ok(!s.marker.removed);
    assert.equal(s.fields.get('abc-title').value,'old');
    assert.equal(s.saved['image-review-edits']['abc-2-'+key],value);
    assert.equal(b['aria-pressed'],'true');
  });
}
for (const key of ['title','text','kind','unreadable']) {
  for (const value of ['new','']) test(`${key} adopts ${JSON.stringify(value)}`,()=>{
    const s=setup(), b=s.adopt(key,value);
    assert.equal(s.fields.get('abc-'+key).value,value);
    assert.equal(s.fields.get('abc-2-name').value,'old');
    assert.equal(b['aria-pressed'],'true');
    if(key==='text') assert.equal(s.details.open,true);
  });
}
test('whole row updates only that row and records provider',()=>{
  const s=setup(), b=s.adopt('rows-2',JSON.stringify({name:'new',pack:null}));
  assert.equal(s.fields.get('abc-2-name').value,'new');
  assert.equal(s.fields.get('abc-2-pack').value,'');
  assert.equal(s.fields.get('abc-title').value,'old');
  assert.equal(b['aria-pressed'],'true');
});
test('missing whole row can be added',()=>{
  const s=setup(true);
  s.adopt('rows-3',JSON.stringify({name:'added',price:'0'}));
  assert.equal(s.fields.get('abc-new1-name').value,'added');
  assert.equal(s.fields.get('abc-new1-price').value,'0');
  assert.equal(s.fields.get('abc-2-name').value,'old');
  s.adopt('rows-3',JSON.stringify({name:'replacement'}),'Claude');
  assert.equal(s.fields.get('abc-new1-name').value,'replacement');
  assert.equal(s.fields.get('abc-new1-price').value,'0');
});
test('empty whole row removes only that row',()=>{
  const s=setup();
  const b=s.adopt('rows-2','');
  assert.equal(s.marker.removed,true);
  assert.equal(s.fields.get('abc-title').value,'old');
  assert.equal(b['aria-pressed'],'true');
});
test('switching provider clears previous adoption mark',()=>{
  const s=setup();
  const first=s.adopt('title','one','Claude');
  const second=s.adopt('title','two','Codex');
  assert.equal(first['aria-pressed'],'false');
  assert.equal(second.textContent,'已採用 Codex');
  assert.equal(s.fields.get('abc-title').value,'two');
});

test('sizing an input touches only its card and includes both paddings and borders',()=>{
  const listeners = {}, field = {value:'long name', placeholder:'', name:'abc-0-name', style:{}};
  let globalScans = 0;
  const table = {querySelectorAll:()=>[field]};
  const card = {querySelectorAll:s=>s==='[data-rows]' ? [table] : []};
  const document = {
    querySelectorAll:()=>{globalScans++;return [];},
    createElement:()=>({getContext:()=>({measureText:line=>({width:line.length*10})})}),
    addEventListener:(event,fn)=>{listeners[event]=fn;}
  };
  const window = {matchMedia:()=>({matches:true}), addEventListener:()=>{},
    getComputedStyle:()=>({font:'16px sans-serif',paddingLeft:'4',paddingRight:'4',borderLeftWidth:'1',borderRightWidth:'1'})};
  const source = readFileSync('app/static/image-review.js','utf8');
  vm.runInNewContext(source.slice(source.indexOf('let imageMeasure;'),source.indexOf('const reviewArea')), {document,window,requestAnimationFrame:fn=>fn()});
  const scansBefore = globalScans;
  listeners.input({target:{closest:()=>card}});
  assert.equal(globalScans,scansBefore);
  assert.equal(field.style.width,'100px');
  field.value='x';
  listeners.input({target:{closest:()=>card}});
  assert.equal(field.style.width,'24px');
});


test('external selection controls refresh the read count',()=>{
  const listeners={}, button={textContent:''}; let checked=[];
  const selection={addEventListener:()=>{}};
  const document={querySelector:s=>s==='#read-images'?button:s==='#image-selection'?selection:null,querySelectorAll:s=>s==='[form="image-selection"]:checked'?checked:[],addEventListener:(n,fn)=>{listeners[n]=fn;}};
  vm.runInNewContext(readFileSync('app/static/image-review.js','utf8'),{document,window:{addEventListener:()=>{},matchMedia:()=>({matches:true})},sessionStorage:{getItem:()=>null}});
  checked=[{}];
  listeners.change?.({target:{matches:()=>true}});
  assert.match(button.textContent,/1/);
});

function groupSetup(fail=false) {
  let finish, calls=0, moved=0;
  const original={append(){moved++;},insertBefore(node,next){moved++;this.restoredNext=next;}};
  const sibling={parentNode:original};
  const destination={append(){moved++;card.parentNode=this;}};
  const name={value:'new',defaultValue:'old',disabled:false};
  const controls=[name,{disabled:false}];
  const buttons=[];
  const status={parentElement:{append(){}},textContent:'',classList:{add(){},remove(){}},append(button){buttons.push(button);}};
  const checkbox={checked:true,disabled:false};
  const choices={};
  const conflictId={textContent:''};
  const conflict={hidden:true,querySelector:()=>conflictId};
  const card={classList:{toggle(){}},parentNode:original,nextSibling:sibling,querySelectorAll:()=>[],dataset:{group:'text',groupCard:'abc'},querySelector(s){if(s==='[name=selected]')return checkbox;if(s==='[data-rule-conflict]')return conflict;return choices[s] ||= {};}};
  const form={dataset:{},elements:{title:name},action:{value:'group'},getAttribute:()=>'/image-text/action',closest:()=>card,setAttribute(){},querySelector:()=>({classList:{add(){},remove(){}}}),querySelectorAll:s=>s==='button,input'?controls:[]};
  const counts=['text','appearance','unused'].map(group=>({dataset:{groupCount:group},textContent:0}));
  const document={querySelector:s=>s==='[data-group-notice]'?status:['#image-names','[data-conflict-notice]','[data-conflict-summary]','[data-conflict-list]'].includes(s)?null:(s.includes('text')?original:destination),querySelectorAll:s=>s==='[data-group-count]'?counts:s.startsWith('[data-group-card]')?(s.includes('"'+card.dataset.group+'"')?[card]:[]):[],createElement(){return {setAttribute(){},append(node){if(node.type)buttons.push(node);},addEventListener(n,fn){this.click=fn;}};}};
  const timers=new Map(); let timerId=0;
  const context={document,URLSearchParams,setTimeout(fn){timers.set(++timerId,fn);return timerId;},clearTimeout(id){timers.delete(id);},countImages(){},fetch(url, options){assert.equal(url,'/image-text/action');calls++;return new Promise(resolve=>{finish=()=>resolve({ok:!fail,json:async()=>({group:options.body.get('group'),title:options.body.get('title'),undoable:options.body.get('action')==='group'})});});}};
  const source=readFileSync('app/static/image-review.js','utf8');
  vm.runInNewContext(source.slice(source.indexOf('const groupLabels')),context);
  return {context,form,card,status,counts,buttons,controls,timers,original,sibling,finish:()=>finish(),calls:()=>calls,moved:()=>moved};
}
test('group save blocks duplicates, moves only its card, counts and offers undo',async()=>{
  const s=groupSetup();
  const pending=s.context.saveImageGroup(s.form,'appearance','new');
  assert.equal(s.form.dataset.busy,'true');
  assert.ok(s.controls.every(c=>c.disabled));
  await s.context.saveImageGroup(s.form,'unused','new');
  assert.equal(s.calls(),1);
  s.finish(); await pending;
  assert.equal(s.card.dataset.group,'appearance');
  assert.equal(s.moved(),1);
  assert.equal(s.counts[1].textContent,1);
  assert.equal(s.buttons[0].textContent,'復原');
  assert.ok(s.controls.every(c=>!c.disabled));
});
test('failed save stays in its group and offers retry',async()=>{
  const s=groupSetup(true), pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  assert.equal(s.card.dataset.group,'text'); assert.equal(s.moved(),0);
  assert.equal(s.buttons[0].textContent,'再試一次');
});

test('saving a name reports the saved name rather than a group move',async()=>{
  const s=groupSetup();
  s.card.dataset.group='appearance';
  const pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  assert.equal(s.status.textContent,'名稱已儲存');
});


test('F8 rename keeps its position',async()=>{
  const s=groupSetup(); s.card.dataset.group='appearance';
  const pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  assert.equal(s.moved(),0);
});

test('F9 success expires after six seconds',async()=>{
  const s=groupSetup();
  const pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  assert.equal(s.timers.size,1);
  [...s.timers.values()][0]();
  assert.equal(s.status.textContent,'');
});


test('F8 undo returns to the original sibling',async()=>{
  const s=groupSetup();
  let pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  pending=s.buttons[0].click();
  s.finish(); await pending;
  assert.equal(s.card.dataset.group,'text');
  assert.equal(s.original.restoredNext,s.sibling);
});

test('F9 hover and keyboard focus pause expiry and resume on leaving',async()=>{
  const s=groupSetup();
  const pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  s.status.onmouseenter(); assert.equal(s.timers.size,0);
  s.status.onmouseleave({}); assert.equal(s.timers.size,1);
  s.status.onfocusin(); assert.equal(s.timers.size,0);
  s.status.onfocusout({}); assert.equal(s.timers.size,1);
});

test('F9 consecutive success replaces the previous timer',async()=>{
  const s=groupSetup();
  let pending=s.context.saveImageGroup(s.form,'appearance','new');
  s.finish(); await pending;
  const first=[...s.timers.keys()][0];
  pending=s.context.saveImageGroup(s.form,'appearance','second');
  s.finish(); await pending;
  assert.equal(s.timers.size,1);
  assert.ok(!s.timers.has(first));
  assert.equal(s.status.textContent,'\u540d\u7a31\u5df2\u5132\u5b58');
});
