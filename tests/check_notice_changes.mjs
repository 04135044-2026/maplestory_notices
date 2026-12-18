// Usage: node tests/check_notice_changes.mjs <NOTICE_PREVIEW_DIR>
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
    const asset = ['/partial.js','/partial.css','/discover.js'].includes(url.pathname) || /^\/loading\/[a-z-]+\.svg$/.test(url.pathname);
    const file = asset ? resolve('app/static',url.pathname.slice(1)) : resolve(out,url.searchParams.has('empty') ? 'empty.html' : url.searchParams.has('ignored') ? 'ignored.html' : 'populated.html');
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
  const navigate=async path=>{await cmd('Page.navigate',{url:origin+path});await waitFor(`document.readyState==='complete' && location.pathname === ${JSON.stringify(path.split('?')[0])} && !!document.querySelector('.recent-notice-changes')`);};
  const shot=async file=>{const r=await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});await writeFile(resolve(out,file),Buffer.from(r.data,'base64'));};
  const checkIgnoredPadding=async ()=>{
    assert.equal(await evaluate(`(() => {
      const link = document.querySelector('.recent-notice-changes a[href*="ignored=1"]');
      const padding = parseFloat(getComputedStyle(link.parentElement).paddingLeft);
      const cardPadding = parseFloat(getComputedStyle(document.querySelector('.recent-notice-card')).paddingLeft);
      return padding > 0 && padding === cardPadding;
    })()`),true);
  };
  await cmd('Page.enable');await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});
  await cmd('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await navigate('/discover');
  assert.equal(await evaluate(`document.querySelectorAll('.recent-notice-card').length`),3);
  assert.equal(await evaluate(`document.querySelector('.recent-notice-card').textContent.includes('需要人工拆分')`),true);
  await evaluate(`document.querySelector('.recent-notice-card a').focus()`);
  assert.equal(await evaluate(`document.activeElement.matches('.recent-notice-card a')`),true);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await waitFor(`location.pathname === '/discover/card-needs-split'`);
  checks.push('Keyboard opens the source detail link');
  await navigate('/discover');
  await evaluate(`document.querySelector('.recent-notice-changes a[href*="ignored=1"]').click()`);
  await waitFor(`location.search.includes('ignored=1') && location.hash === '#saved-related'`);
  await waitFor(`!!document.querySelector('#saved-related') && [...document.querySelectorAll('.notice-entry')].some(e=>e.textContent.includes('已忽略'))`);
  checks.push('Ignored count links to the related ignored list');
  await navigate('/discover?empty=1');
  await waitFor(`document.querySelector('.recent-notice-changes').textContent.includes('最近 7 天沒有新增或變更的公告。')`);
  checks.push('Empty state is visible');
  await navigate('/discover');await checkIgnoredPadding();await shot('notices-desktop.png');
  await cmd('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await navigate('/discover');
  assert.equal(await evaluate(`document.documentElement.scrollWidth <= innerWidth`),true);
  await checkIgnoredPadding();
  checks.push('Ignored count has the same inset as card content at desktop and 390px');
  const columns=await evaluate(`getComputedStyle(document.querySelector('.recent-notice-changes .card-list-grid')).gridTemplateColumns`);
  assert.equal(columns.trim().split(/\s+/).length,1);
  await shot('notices-narrow.png');
  checks.push('390px single column without horizontal overflow');
  await cmd('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate('/discover');
  assert.equal(await evaluate(`document.querySelector('.recent-notice-card a').getAttribute('href')`),'/discover/card-needs-split');
  checks.push('Cards and status remain readable without JavaScript');
  assert.deepEqual(blocked,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,blocked,requests,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks}));
} finally {socket?.close();child.kill();server.closeAllConnections();server.close();}
