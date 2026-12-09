import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {readFile,writeFile,stat} from 'node:fs/promises';
import {resolve} from 'node:path';
// Usage: node tests/check_list_card_layout.mjs <isolated-preview-directory>
if (!process.argv[2]) throw Error('Pass a preview directory containing preview-manifest.json');
const out=resolve(process.argv[2]);
const manifest=JSON.parse(await readFile(resolve(out,'preview-manifest.json'),'utf8'));
const server=createServer(async(req,res)=>{try{
 const name=new URL(req.url,'http://127.0.0.1').pathname.slice(1);
 if(req.method!=='GET'||!manifest.views.some(v=>v.file===name)){res.writeHead(404);res.end();return;}
 res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});res.end(await readFile(resolve(out,name)));
}catch{res.writeHead(500);res.end();}});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const port=server.address().port;
const chrome=process.env.LIST_CARD_BROWSER || resolve(process.env.LOCALAPPDATA,'ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe');
await stat(chrome);
const child=spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--remote-debugging-port=0',`--user-data-dir=${out}/browser-profile-${Date.now()}`,'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','about:blank'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
let socket;
try{
 const ws=await new Promise((resolve,reject)=>{let text='';const timeout=setTimeout(()=>reject(Error('Browser timeout')),20000);child.on('error',reject);child.stderr.on('data',chunk=>{text+=chunk;const match=text.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/\S+)/);if(match){clearTimeout(timeout);resolve(match[1]);}});});
 socket=new WebSocket(ws);await new Promise((r,j)=>{socket.onopen=r;socket.onerror=j;});
 let seq=0;const pending=new Map(),requests=[];
 const send=(method,params={},sessionId)=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params,...(sessionId?{sessionId}:{})}));});
 socket.onmessage=e=>{const m=JSON.parse(e.data);if(m.id){const p=pending.get(m.id);pending.delete(m.id);if(p)m.error?p.reject(Error(JSON.stringify(m.error))):p.resolve(m.result);}else if(m.method==='Fetch.requestPaused'){
  const req=m.params.request,u=new URL(req.url),allowed=req.method==='GET'&&u.hostname==='127.0.0.1'&&u.port===String(port);
  requests.push({method:req.method,url:req.url,allowed});send(allowed?'Fetch.continueRequest':'Fetch.failRequest',{requestId:m.params.requestId,...(allowed?{}:{errorReason:'BlockedByClient'})},m.sessionId).catch(()=>{});
 }};
 const {targetId}=await send('Target.createTarget',{url:'about:blank'});
 const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true});
 const cmd=(m,p)=>send(m,p,sessionId);
 const evaluate=async expression=>{const r=await cmd('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
 await cmd('Page.enable');await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});
 const views=[];
 for(const entry of manifest.views)for(const [width,height] of [[1280,960],[390,844]]){
  await cmd('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
  await cmd('Page.navigate',{url:`http://127.0.0.1:${port}/${entry.file}`});
  for(let i=0;i<60;i++){if(await evaluate(`document.readyState==='complete'&&!!document.querySelector('main')`))break;await new Promise(r=>setTimeout(r,100));}
  await evaluate(`new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))`);
  const measure=()=>evaluate(`({documentWidth:document.documentElement.scrollWidth,documentHeight:Math.max(innerHeight,document.documentElement.scrollHeight),scrollY,text:document.querySelector('main').innerText,groups:[...document.querySelectorAll('.card-list-grid')].map(g=>({columns:getComputedStyle(g).gridTemplateColumns.split(' ').length,expected:Number(g.style.getPropertyValue('--card-columns')),cards:g.children.length})),titles:[...document.querySelectorAll('.list-card-title')].map(t=>({height:t.getBoundingClientRect().height,lineHeight:parseFloat(getComputedStyle(t).lineHeight),title:t.title})),headings:[...document.querySelectorAll('.overview-heading')].map(g=>g.innerText)})`);
  const alignment=await evaluate(`Array.from(document.querySelectorAll('.card-list-grid'),grid=>Array.from(grid.children,card=>{
    const content=card.querySelector('.list-card-rows'),rect=card.getBoundingClientRect();
    if(!content)throw Error('Missing fixed card rows');
    return {height:rect.height,rows:Array.from(content.children,slot=>({top:slot.getBoundingClientRect().top-rect.top,height:slot.getBoundingClientRect().height}))};
  }))`);
  for(const cards of alignment){
    if(cards.length<2)throw Error('Need mixed-length fixtures in each grid');
    for(const card of cards){
      if(Math.abs(card.height-cards[0].height)>.5)throw Error('Unequal card height '+entry.name+' '+width);
      if(card.rows.length!==cards[0].rows.length || card.rows.some((r,i)=>Math.abs(r.top-cards[0].rows[i].top)>.5 || Math.abs(r.height-cards[0].rows[i].height)>.5))throw Error('Unaligned slots '+entry.name+' '+width+' '+JSON.stringify({first:cards[0],card}));
    }
  }
  const expansion=[];
  if(entry.name==='terms')for(const selector of ['.term-matches','.term-editor']){
    const before=await evaluate(`Array.from(document.querySelectorAll('.term-row'),c=>c.getBoundingClientRect().height)`);
    const target=await evaluate(`(()=>{const e=document.querySelector(${JSON.stringify(selector)});e.open=true;return [...document.querySelectorAll('.term-row')].indexOf(e.closest('.term-row'))})()`);
    const after=await evaluate(`Array.from(document.querySelectorAll('.term-row'),c=>c.getBoundingClientRect().height)`);
    if(after[target]<=before[target] || after.some((h,i)=>i!==target&&Math.abs(h-before[i])>.5))throw Error('Expansion resized sibling '+selector+' '+width);
    const expanded=await measure();
    if(expanded.documentWidth>width||expanded.groups.some(g=>g.columns!==(width<=700?1:g.expected)))throw Error('Expanded layout overflow or columns');
    expansion.push({selector,changedCards:1,columnsUnchanged:true});
    await evaluate(`document.querySelector(${JSON.stringify(selector)}).open=false`);
  }
  if(entry.focus)await evaluate(`document.querySelector(${JSON.stringify(entry.focus)}).scrollIntoView()`);
  const info=await measure();
  if(info.documentWidth>width)throw Error('Overflow '+entry.name+' '+width);
  if(info.groups.some(g=>g.columns!==(width<=700?1:g.expected)))throw Error('Wrong columns '+entry.name);
  if(info.titles.some(t=>t.height>t.lineHeight*2+1 || !t.title))throw Error('Title clamp '+entry.name);
  if(width===1280 && info.groups.length){
    info.breakpoints=[];
    for(const boundary of [700,701]){
      await cmd('Emulation.setDeviceMetricsOverride',{width:boundary,height,deviceScaleFactor:1,mobile:false});
      const b=await measure();
      if(b.documentWidth>boundary||b.groups.some(g=>g.columns!==(boundary===700?1:g.expected)))throw Error('Breakpoint '+entry.name+' '+boundary);
      info.breakpoints.push({width:boundary,groups:b.groups,documentWidth:b.documentWidth});
    }
    await cmd('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
    if(entry.focus)await evaluate(`document.querySelector(${JSON.stringify(entry.focus)}).scrollIntoView()`);
  }
  await evaluate('scrollTo(0,0); new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))');
  const bounds=await evaluate(`({top:${entry.focus ? `document.querySelector(${JSON.stringify(entry.focus)}).getBoundingClientRect().top` : '0'},height:document.documentElement.scrollHeight})`);
  const filename=entry.name+'-'+(width===390?'narrow':'desktop')+'.png';
  const shot=await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true,clip:{x:0,y:0,width,height:bounds.height,scale:1}});
  await writeFile(resolve(out,filename),Buffer.from(shot.data,'base64'));views.push({name:entry.name,width,height,screenshot:filename,alignment,expansion,...info});
 }
 if(requests.some(r=>!r.allowed))throw Error('Unexpected external request');
 await writeFile(resolve(out,'browser-report.json'),JSON.stringify({views,requests,screenshots:views.length,external_requests:0,formal_requests:0,questions_submitted:0},null,2));
 console.log(JSON.stringify({screenshots:views.length,overflow:0,external_requests:0,formal_requests:0,questions_submitted:0}));
}finally{socket?.close();child.kill();server.close();}
