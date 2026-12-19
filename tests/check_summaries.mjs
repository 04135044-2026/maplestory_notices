// Usage: node tests/check_summaries.mjs <SUMMARY_PREVIEW_DIR>
// Serve pytest-generated synthetic pages only; no live website or database.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {readFile, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';

const out = resolve(process.argv[2]);
const requests = [], blocked = [];
const server = createServer(async (req,res) => {
  try {
    requests.push(req.url);
    const url = new URL(req.url,'http://127.0.0.1');
    if (url.pathname === '/favicon.ico') {res.writeHead(204);res.end();return;}
    const asset = ['/partial.js','/partial.css','/summary-review.js'].includes(url.pathname) || /^\/loading\/[a-z-]+\.svg$/.test(url.pathname);
    const file = asset ? resolve('app/static',url.pathname.slice(1)) : resolve(out, url.pathname === '/summaries' ? 'home.html' : ['/layout','/layout-short','/layout-running','/pending','/running','/stopped','/interrupted','/failed'].includes(url.pathname) ? url.pathname.slice(1) + '.html' : 'review.html');
    res.writeHead(200,{'Content-Type':asset ? (file.endsWith('.js')?'text/javascript':file.endsWith('.svg')?'image/svg+xml':'text/css') : 'text/html; charset=utf-8'});
    res.end(await readFile(file));
  } catch(error) {res.writeHead(500);res.end(String(error));}
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const origin = `http://127.0.0.1:${server.address().port}`;
const chrome = process.env.LIST_CARD_BROWSER || resolve(process.env.LOCALAPPDATA,'ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe');
const child = spawn(chrome,['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--remote-debugging-port=0',`--user-data-dir=${out}/browser-${Date.now()}`,'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','about:blank'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
let socket;
const checks = [];
try {
  const ws = await new Promise((r,j)=>{
    let buffer='';const timer=setTimeout(()=>j(Error('Browser timeout')),20000);
    child.on('error',j);child.stderr.on('data',chunk=>{
      buffer+=chunk;const match=buffer.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/\S+)/);
      if(match){clearTimeout(timer);r(match[1]);}
    });
  });
  socket=new WebSocket(ws);await new Promise((r,j)=>{socket.onopen=r;socket.onerror=j;});
  let seq=0;const pending=new Map();
  const send=(method,params={},sessionId)=>new Promise((r,j)=>{
    const id=++seq,timer=setTimeout(()=>j(Error('CDP timeout '+method)),15000);
    pending.set(id,{r,j,timer});socket.send(JSON.stringify({id,method,params,...(sessionId?{sessionId}:{})}));
  });
  socket.onmessage=event=>{
    const msg=JSON.parse(event.data);
    if(msg.id){const p=pending.get(msg.id);pending.delete(msg.id);if(p){clearTimeout(p.timer);msg.error?p.j(Error(JSON.stringify(msg.error))):p.r(msg.result);}}
    else if(msg.method==='Fetch.requestPaused'){
      const req=msg.params.request,allowed=req.method==='GET'&&new URL(req.url).origin===origin;
      if(!allowed)blocked.push(req.url);
      send(allowed?'Fetch.continueRequest':'Fetch.failRequest',{requestId:msg.params.requestId,...(allowed?{}:{errorReason:'BlockedByClient'})},msg.sessionId).catch(()=>{});
    }
  };
  const {targetId}=await send('Target.createTarget',{url:'about:blank'});
  const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true});
  const cmd=(m,p)=>send(m,p,sessionId);
  const evaluate=async expression=>{
    const r=await cmd('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result.value;
  };
  const waitFor=async expression=>{for(let i=0;i<100;i++){if(await evaluate(expression))return;await new Promise(r=>setTimeout(r,50));}throw Error('Timeout '+expression);};
  const navigate=async path=>{await cmd('Page.navigate',{url:origin+path});await waitFor(`document.readyState==='complete' && location.pathname === ${JSON.stringify(path.split('?')[0])} && !!document.querySelector('h1')`);};
  const shot=async file=>{const r=await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});await writeFile(resolve(out,file),Buffer.from(r.data,'base64'));};
  await cmd('Page.enable');await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});
  await cmd('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await navigate('/summaries');
  assert.equal(await evaluate(`document.querySelectorAll('.overview-group').length`),2);
  await shot('summaries-desktop.png');
  await navigate('/review');
  assert.equal(await evaluate(`!!document.querySelector('#apply-count')`),true);
  const initial=await evaluate(`document.querySelectorAll('input[name=draft]:checked').length`);
  await evaluate(`document.querySelector('input[name=draft]').focus()`);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:' ',code:'Space',windowsVirtualKeyCode:32});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:' ',code:'Space',windowsVirtualKeyCode:32});
  assert.notEqual(await evaluate(`document.querySelectorAll('input[name=draft]:checked').length`),initial);
  assert.equal(await evaluate(`document.querySelector('#apply-count').textContent.includes(String(document.querySelectorAll('input[name=draft]:checked').length))`),true);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',code:'Tab',windowsVirtualKeyCode:9});
  assert.equal(await evaluate(`document.activeElement !== document.body`),true);
  checks.push('Keyboard checkbox and Tab; selected count updates');
  await navigate('/layout');
  assert.equal(await evaluate(`document.querySelectorAll('.summary-card').length`),3);
  assert.equal(await evaluate(`document.querySelectorAll('.summary-heading small').length`),2);
  assert.equal(await evaluate(`document.querySelector('.summary-evidence').scrollTop > 0`),true);
  assert.equal(await evaluate(`document.querySelector('.summary-columns section').getBoundingClientRect().height > innerHeight*2`),true);
  await evaluate(`document.querySelector('.summary-card').scrollIntoView(); window.scrollBy(0,250)`);
  assert.equal(await evaluate(`Math.abs(document.querySelector('.summary-card>summary').getBoundingClientRect().top)<2`),true);
  assert.equal(await evaluate(`document.querySelector('.summary-evidence').getBoundingClientRect().top >= document.querySelector('.summary-card>summary').getBoundingClientRect().bottom-1`),true);
  const pageY = await evaluate(`scrollY`);
  await evaluate(`document.querySelector('.summary-columns a').focus({preventScroll:true})`);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  assert.equal(await evaluate(`scrollY`),pageY);
  assert.equal(await evaluate(`document.activeElement.id`),'source-0-body');
  assert.equal(await evaluate(`document.activeElement.classList.contains('is-cited') && Math.abs(document.activeElement.getBoundingClientRect().top-document.querySelector('.summary-evidence').getBoundingClientRect().top)<2`),true);
  await evaluate(`document.querySelectorAll('.summary-methods a')[1].click()`);
  assert.equal(await evaluate(`document.querySelectorAll('.summary-card')[1].open`),true);
  assert.equal(await evaluate(`(()=>{const p=document.querySelectorAll('.summary-evidence')[1];return p.scrollHeight===p.clientHeight && p.clientHeight<innerHeight/2})()`),true);
  checks.push('Synthetic methods: sticky title, own source start, keyboard citation, method expansion');
  await evaluate(`document.querySelectorAll('.summary-card').forEach(d=>d.open=true)`);
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.summary-columns')).gridTemplateColumns.trim().split(/\\s+/).length`),2);
  await shot('review-desktop.png');
  await navigate('/layout-short');
  await evaluate(`const c=document.querySelector('.summary-card'); scrollBy(0,c.getBoundingClientRect().bottom-innerHeight+200)`);
  assert.equal(await evaluate(`document.querySelector('.summary-evidence').getBoundingClientRect().top < document.querySelector('.summary-card>summary').getBoundingClientRect().bottom`),true);
  const tailY = await evaluate('scrollY');
  await evaluate(`document.querySelector('.summary-columns a').click()`);
  assert.equal(await evaluate('scrollY'),tailY);
  assert.equal(await evaluate(`(()=>{const t=document.querySelector('.is-cited').getBoundingClientRect(), p=document.querySelector('.summary-evidence').getBoundingClientRect(), h=document.querySelector('.summary-card>summary').getBoundingClientRect();return t.top>=Math.max(p.top,h.bottom)-2 && t.top<Math.min(p.bottom,innerHeight)-2})()`),true);
  checks.push('Short draft tail citation stays below sticky header without moving page');
  await navigate('/layout');
  await cmd('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.summary-columns')).gridTemplateColumns.trim().split(/\\s+/).length`),1);
  assert.equal(await evaluate(`document.documentElement.scrollWidth <= innerWidth`),true);
  assert.equal(await evaluate(`(()=>{let n=0;for(const c of document.querySelectorAll('.summary-card')){c.open=true;for(const a of c.querySelectorAll('.summary-columns section:first-child a')){scrollBy(0,a.getBoundingClientRect().top-innerHeight*.35);const y=scrollY;a.click();const t=document.getElementById(a.hash.slice(1)).getBoundingClientRect(),p=c.querySelector('.summary-evidence').getBoundingClientRect(),h=c.querySelector('summary').getBoundingClientRect();if(scrollY!==y||t.top<Math.max(p.top,h.bottom)-2||t.top>=Math.min(p.bottom,innerHeight)-2)return false;n++;}}return n===240})()`),true);
  checks.push('390px all 240 citations visible inside dock below header; page position preserved');
  await shot('review-narrow.png');
  assert.equal(await evaluate(`document.querySelector('.summary-card>summary').getBoundingClientRect().height <= innerHeight/4+1 && document.querySelector('.summary-evidence').clientHeight <= innerHeight*.4+1`),true);
  await navigate('/summaries');
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.card-list-grid')).gridTemplateColumns.trim().split(/\\s+/).length`),1);
  await shot('summaries-narrow.png');
  checks.push('390px single column cards and comparison without overflow');
  await cmd('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate('/layout');
  assert.equal(await evaluate(`!!document.querySelector('a[href^="/summaries/"]')`),true);
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.summary-card>summary')).position === 'sticky' && getComputedStyle(document.querySelector('.summary-evidence')).overflowY === 'auto' && getComputedStyle(document.querySelector('.summary-evidence')).bottom === '0px' && document.querySelector('.summary-evidence').clientHeight <= innerHeight*.4+1`),true);
  await evaluate(`document.querySelector('.summary-methods a[href="#method-1"]').click()`);
  assert.equal(await evaluate(`location.hash`),'#method-1');
  checks.push('Manual refresh available without JavaScript');
  await cmd('Emulation.setScriptExecutionDisabled',{value:false});
  for (const state of ['stopped','interrupted','failed']) {
    await navigate('/'+state);
    assert.equal(await evaluate(`!!document.querySelector('button[value="resume"]')`),true);
  }
  await navigate('/running');
  assert.equal(await evaluate(`!!document.querySelector('button[value="stop"]')`),true);
  checks.push('Stop and resume controls for running, stopped, interrupted and failed jobs');
  await navigate('/layout-running');
  await evaluate(`window.__reviewMarker = true; const box=document.querySelector('input[name=draft]'); box.checked=false; box.dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('.summary-card').open=true; document.querySelector('.summary-evidence').scrollTop=20; window.__scrollBefore=document.querySelector('.summary-evidence').scrollTop; window.__pageBefore=scrollY; const table=document.querySelector('.source-table'); table.scrollLeft=25; window.__tableBefore=table.scrollLeft; window.fetch=async()=>({ok:true,text:async()=>document.documentElement.outerHTML.replace('data-summary-status="running"','data-summary-status="done"')});`);
  await waitFor(`Array.from(document.querySelectorAll('a')).some(a=>a.textContent==='有新的結果，重新整理')`);
  assert.equal(await evaluate(`window.__reviewMarker && !document.querySelector('input[name=draft]').checked && document.querySelector('.summary-card').open`),true);
  assert.equal(await evaluate(`document.querySelector('.summary-evidence').scrollTop===window.__scrollBefore && scrollY===window.__pageBefore && document.querySelector('.source-table').scrollLeft===window.__tableBefore`),true);
  checks.push('Progress completion preserves review selection and expanded cards');
  assert.deepEqual(blocked,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,blocked,requests,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks}));
} finally {socket?.close();child.kill();server.closeAllConnections();server.close();}
