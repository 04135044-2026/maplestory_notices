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


test('group submissions restore the previous scroll position once',()=>{
  const listeners={}, saved={}; let restored;
  const form={matches:s=>s==='[data-preserve-scroll]'};
  const document={querySelector:()=>null,querySelectorAll:()=>[],addEventListener:(n,fn)=>{const prev=listeners[n];listeners[n]=e=>{prev?.(e);fn(e);};}};
  const context={document,window:{scrollY:1234,scrollTo:(x,y)=>{restored=y;},matchMedia:()=>({matches:true}),addEventListener:()=>{}},sessionStorage:{getItem:k=>saved[k]??null,setItem:(k,v)=>{saved[k]=v;},removeItem:k=>{delete saved[k];}},requestAnimationFrame:fn=>fn()};
  const source=readFileSync('app/static/image-review.js','utf8');
  vm.runInNewContext(source,context);
  listeners.submit({target:form});
  vm.runInNewContext(source,{...context});
  assert.equal(restored,1234);
  assert.equal(saved['image-selection-scroll'],undefined);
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
