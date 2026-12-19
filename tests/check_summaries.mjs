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
    const file = asset ? resolve('app/static',url.pathname.slice(1)) : resolve(out, url.pathname === '/summaries' ? 'home.html' : ['/pending','/running','/stopped','/interrupted','/failed'].includes(url.pathname) ? url.pathname.slice(1) + '.html' : 'review.html');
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
  await evaluate(`document.querySelectorAll('.summary-card').forEach(d=>d.open=true)`);
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.summary-columns')).gridTemplateColumns.trim().split(/\\s+/).length`),2);
  await shot('review-desktop.png');
  await cmd('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.summary-columns')).gridTemplateColumns.trim().split(/\\s+/).length`),1);
  assert.equal(await evaluate(`document.documentElement.scrollWidth <= innerWidth`),true);
  await shot('review-narrow.png');
  await navigate('/summaries');
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.card-list-grid')).gridTemplateColumns.trim().split(/\\s+/).length`),1);
  await shot('summaries-narrow.png');
  checks.push('390px single column cards and comparison without overflow');
  await cmd('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate('/review');
  assert.equal(await evaluate(`!!document.querySelector('a[href^="/summaries/"]')`),true);
  checks.push('Manual refresh available without JavaScript');
  await cmd('Emulation.setScriptExecutionDisabled',{value:false});
  for (const state of ['stopped','interrupted','failed']) {
    await navigate('/'+state);
    assert.equal(await evaluate(`!!document.querySelector('button[value="resume"]')`),true);
  }
  await navigate('/running');
  assert.equal(await evaluate(`!!document.querySelector('button[value="stop"]')`),true);
  checks.push('Stop and resume controls for running, stopped, interrupted and failed jobs');
  await evaluate(`window.__reviewMarker = true; const box=document.querySelector('input[name=draft]'); box.checked=false; box.dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('.summary-card').open=true; window.fetch=async()=>({ok:true,text:async()=>document.documentElement.outerHTML.replace('data-summary-status="running"','data-summary-status="done"')});`);
  await waitFor(`Array.from(document.querySelectorAll('a')).some(a=>a.textContent==='有新的結果，重新整理')`);
  assert.equal(await evaluate(`window.__reviewMarker && !document.querySelector('input[name=draft]').checked && document.querySelector('.summary-card').open`),true);
  checks.push('Progress completion preserves review selection and expanded cards');
  assert.deepEqual(blocked,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,blocked,requests,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks}));
} finally {socket?.close();child.kill();server.closeAllConnections();server.close();}
