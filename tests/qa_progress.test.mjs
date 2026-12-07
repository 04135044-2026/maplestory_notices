import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const script=readFileSync(new URL('../app/static/qa-progress.js',import.meta.url),'utf8');
function harness(responses){
  const live={textContent:''};
  const steps=['queued','searching','thinking'].map(step=>({dataset:{step},attrs:{},icon:{textContent:''},label:{textContent:''},classes:new Set(),classList:{toggle(name,enabled){if(enabled)this.owner.classes.add(name);else this.owner.classes.delete(name);}},querySelector(q){return q==='[data-step-icon]'?this.icon:this.label;},setAttribute(k,v){this.attrs[k]=v;},removeAttribute(k){delete this.attrs[k];}}));
  for(const step of steps)step.classList.owner=step;
  const root={dataset:{statusUrl:'/qa/example/status'},querySelector:()=>live,querySelectorAll:()=>steps};
  const timers=[],requests=[];let reloads=0;
  const context={document:{getElementById:()=>root},window:{setTimeout:(callback,delay)=>timers.push({callback,delay}),location:{reload:()=>reloads++}},fetch:async(url,options)=>{requests.push({url,options});const next=responses.shift();return typeof next==='function'?next():{ok:true,status:200,json:async()=>next};}};
  vm.runInNewContext(script,context);
  return {live,steps,timers,requests,get reloads(){return reloads;},async next(){const timer=timers.shift();assert.equal(timer.delay,2000);await timer.callback();}};
}
test('serial two-second polling updates steps and reloads once at completion',async()=>{
  const h=harness([{status:'pending',step:'queued',queue_position:2},{status:'running',step:'searching',queue_position:0},{status:'running',step:'thinking',queue_position:0},{status:'done',step:'done',queue_position:0}]);
  await h.next();assert.equal(h.steps[0].label.textContent,'排隊中（前面還有 2 題）');assert.equal(h.steps[0].icon.textContent,'');assert.equal(h.reloads,0);
  await h.next();assert.equal(h.live.textContent,'搜尋官方公告中…');assert.equal(h.steps[1].attrs['aria-current'],'step');assert.equal(h.steps[0].label.textContent,'已排入（前面還有 0 題）');assert.equal(h.steps[0].icon.textContent,'✓');assert.ok(h.steps[0].classes.has('is-complete'));assert.equal(h.steps[2].icon.textContent,'');
  await h.next();assert.match(h.live.textContent,/10～30/);assert.equal(h.steps[2].attrs['aria-current'],'step');assert.equal(h.steps[1].label.textContent,'已搜尋官方公告');assert.equal(h.steps[1].icon.textContent,'✓');assert.equal(h.steps[2].icon.textContent,'');assert.equal(h.steps[0].attrs['aria-current'],undefined);
  await h.next();assert.equal(h.reloads,1);assert.equal(h.timers.length,0);
  assert.equal(h.requests.length,4);assert.ok(h.requests.every(r=>r.url==='/qa/example/status'&&r.options.cache==='no-store'&&r.options.credentials==='same-origin'));
});
test('failure reloads once and deleted questions stop without reload',async()=>{
  for(const terminal of ['done','failed']){const h=harness([{status:terminal,step:terminal,queue_position:0}]);await h.next();assert.equal(h.reloads,1);assert.equal(h.timers.length,0);}
  const h=harness([()=>({status:404})]);await h.next();assert.equal(h.reloads,0);assert.equal(h.timers.length,0);assert.match(h.live.textContent,/問題已不存在/);
});
test('a slow request cannot create overlapping polls',async()=>{
  let release;const h=harness([()=>new Promise(resolve=>{release=resolve;})]);
  const waiting=h.next();assert.equal(h.requests.length,1);assert.equal(h.timers.length,0);
  release({ok:true,status:200,json:async()=>({status:'running',step:'thinking',queue_position:0})});
  await waiting;assert.equal(h.timers.length,1);assert.equal(h.reloads,0);
});
test('network errors and invalid payloads retry without exposing error content',async()=>{
  const h=harness([()=>{throw new Error('fake-secret');},{status:'running',step:'<script>bad</script>',queue_position:-1}]);
  await h.next();assert.match(h.live.textContent,/重新連線/);assert.ok(!h.live.textContent.includes('secret'));
  await h.next();assert.equal(h.reloads,0);assert.equal(h.timers.length,1);assert.ok(!h.live.textContent.includes('<script>'));
});
