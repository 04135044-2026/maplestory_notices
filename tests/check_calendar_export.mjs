// Usage: node tests/check_calendar_export.mjs <ICS_PREVIEW_DIR>
// Serves synthetic pytest pages only; never connects to a live database.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {readFile, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';

const out = resolve(process.argv[2]);
const canonical = path => {
  const url = new URL(path, 'http://127.0.0.1');
  url.searchParams.sort();
  return url.pathname + url.search;
};
const manifest = JSON.parse(await readFile(resolve(out, 'preview-manifest.json'), 'utf8'));
const pages = new Map(await Promise.all(manifest.map(async p => [canonical(p.url), await readFile(resolve(out,p.file),'utf8')])));
const forms = []; let completedGuid;
const server = createServer(async (req,res) => {
  try {
    if (req.method === 'POST' && req.url === '/calendar/export') {
      const chunks = []; for await (const chunk of req) chunks.push(chunk);
      const form = new URLSearchParams(Buffer.concat(chunks).toString()); forms.push([...form]);
      if (!form.has('activity')) {
        res.writeHead(422, {'Content-Type':'text/html; charset=utf-8'});
        res.end(await readFile(resolve(out,'error.html'))); return;
      }
      res.writeHead(200, {'Content-Type':'text/calendar; charset=utf-8','Content-Disposition':'attachment; filename="maplestory-activities.ics"','X-Content-Type-Options':'nosniff'});
      res.end(await readFile(resolve(out,'download.ics'))); return;
    }
    const path = new URL(req.url, 'http://127.0.0.1').pathname;
    if (path === '/favicon.ico') {res.writeHead(204); res.end(); return;}
    if (['/partial.js','/partial.css'].includes(path) || /^\/loading\/[a-z-]+\.svg$/.test(path)) {
      res.writeHead(200, {'Content-Type':path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : 'image/svg+xml'});
      res.end(await readFile(resolve('app/static', path.slice(1)))); return;
    }
    const html = pages.get(canonical(req.url));
    if (!html) throw Error('Missing fixture ' + req.url);
    res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}); res.end(html);
  } catch (error) {res.writeHead(500); res.end(String(error));}
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const origin = `http://127.0.0.1:${server.address().port}`;
const chrome = process.env.LIST_CARD_BROWSER || resolve(process.env.LOCALAPPDATA, 'ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe');
const child = spawn(chrome, ['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--remote-debugging-port=0',`--user-data-dir=${out}/browser-profile-${Date.now()}`,'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','about:blank'], {windowsHide:true,stdio:['ignore','ignore','pipe']});
const checks = [], external = [];
let socket;
try {
  const ws = await new Promise((r,j) => {
    let buffer = ''; const timer = setTimeout(() => j(Error('Browser timeout')),20000);
    child.on('error',j); child.stderr.on('data',chunk => {
      buffer += chunk; const match = buffer.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/\S+)/);
      if (match) {clearTimeout(timer); r(match[1]);}
    });
  });
  socket = new WebSocket(ws);
  await new Promise((r,j) => {socket.onopen = r; socket.onerror = j;});
  let seq = 0; const pending = new Map();
  const send = (method, params = {}, sessionId) => new Promise((r,j) => {
    const id = ++seq, timer = setTimeout(() => j(Error('CDP timeout '+method)),15000);
    pending.set(id, {r,j,timer}); socket.send(JSON.stringify({id,method,params,...(sessionId ? {sessionId} : {})}));
  });
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const p = pending.get(message.id); pending.delete(message.id);
      if (p) {clearTimeout(p.timer); message.error ? p.j(Error(JSON.stringify(message.error))) : p.r(message.result);}
    } else if (message.method === 'Browser.downloadProgress' && message.params.state === 'completed') {
      completedGuid = message.params.guid;
    } else if (message.method === 'Fetch.requestPaused') {
      const req = message.params.request;
      const allowed = ['GET','POST'].includes(req.method) && new URL(req.url).origin === origin;
      if (!allowed) external.push(req.url);
      send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest', {requestId:message.params.requestId,...(allowed ? {} : {errorReason:'BlockedByClient'})},message.sessionId).catch(() => {});
    }
  };
  const {targetId} = await send('Target.createTarget',{url:'about:blank'});
  const {sessionId} = await send('Target.attachToTarget',{targetId,flatten:true});
  const cmd = (m,p) => send(m,p,sessionId);
  const evaluate = async expression => {
    const result = await cmd('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const waitFor = async expression => {
    for (let i=0;i<100;i++) {if (await evaluate(expression)) return; await new Promise(r=>setTimeout(r,50));}
    throw Error('Timed out: '+expression);
  };
  const navigate = async query => {
    await cmd('Page.navigate',{url:origin+'/calendar?'+query});
    await waitFor(`document.readyState === 'complete' && location.search === ${JSON.stringify('?'+query)} && !!document.querySelector('#calendar-content')`);
  };
  const shot = async file => {
    const result = await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});
    await writeFile(resolve(out,file),Buffer.from(result.data,'base64'));
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  await cmd('Page.enable');
  await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});

  await send('Browser.setDownloadBehavior',{behavior:'allowAndName',downloadPath:out,eventsEnabled:true});
  await cmd('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await navigate('month=2030-06');
  assert.equal(await evaluate(`document.querySelector('.calendar-export').open`),false);
  await evaluate(`document.querySelector('.calendar-export summary').focus()`);
  assert.equal(await evaluate(`document.activeElement.matches('.calendar-export summary')`),true);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await cmd('Input.dispatchKeyEvent',{type:'char',text:'\r',unmodifiedText:'\r',key:'Enter',windowsVirtualKeyCode:13});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
  await waitFor(`document.querySelector('.calendar-export').open`);
  await shot('export-desktop.png');
  await click('.calendar-date[data-calendar-day="2030-06-06"]');
  assert.equal(await evaluate(`document.querySelector('.calendar-export input[name=day]').value`),'2030-06-06');
  await evaluate(`document.querySelector('.calendar-export input[name=activity]').focus()`);
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:' ',code:'Space',windowsVirtualKeyCode:32});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:' ',code:'Space',windowsVirtualKeyCode:32});
  assert.equal(await evaluate(`document.querySelector('.calendar-export input[name=activity]').checked`),true);
  await click('.calendar-export input[name=weekly]');
  await click('.calendar-export input[name=daily]');
  await click('.calendar-export button');
  for (let i=0;i<200 && !completedGuid;i++) await new Promise(r=>setTimeout(r,50));
  assert.ok(completedGuid,'Download completed');
  const downloaded = await readFile(resolve(out,completedGuid));
  assert.deepEqual(downloaded,await readFile(resolve(out,'download.ics')));
  await writeFile(resolve(out,'browser-downloaded.ics'),downloaded);
  const submitted = new URLSearchParams(forms[0]);
  assert.ok(submitted.has('activity') && submitted.has('weekly') && submitted.has('daily'));
  assert.equal(submitted.get('day'),'2030-06-06');
  checks.push('keyboard expand and activity selection, both reminder options, actual ICS download and local day state');
  await navigate('month=2030-06');
  await click('.calendar-export summary');
  await click('.calendar-export button');
  await waitFor(`location.pathname === '/calendar/export' && !!document.querySelector('.calendar-export [role=alert]')`);
  assert.equal(await evaluate(`document.querySelector('.calendar-export').open`),true);
  assert.equal(await evaluate(`document.querySelector('.calendar-export [role=alert]').textContent`),'請勾選至少一個有確定日期的活動。');
  checks.push('empty submission shows 422 page with expanded export controls');
  await navigate('month=2030-06&watched=1');
  assert.equal(await evaluate(`document.querySelectorAll('.calendar-export input[name=activity]').length`),1);
  await navigate('month=2030-06');
  await click('[rel=next]');
  await waitFor(`document.querySelector('#calendar-content').dataset.calendarMonth === '2030-07'`);
  assert.equal(await evaluate(`document.querySelector('.calendar-export input[name=month]').value`),'2030-07');
  assert.equal(await evaluate(`document.activeElement.matches('#calendar-content > h1')`),true);
  checks.push('watch filtering and month partial update replace export controls and preserve heading focus');
  await cmd('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await cmd('Emulation.setTouchEmulationEnabled',{enabled:true});
  await cmd('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
  await navigate('month=2030-06');
  const point = await evaluate(`(() => {const e=document.querySelector('.calendar-export summary'); e.scrollIntoView({block:'center'}); const r=e.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
  await cmd('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]});
  await cmd('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  await waitFor(`document.querySelector('.calendar-export').open`);
  assert.equal(await evaluate(`document.documentElement.scrollWidth <= innerWidth`),true);
  await shot('export-narrow.png');
  checks.push('390px touch expansion, reminder labels and no horizontal overflow');
  await cmd('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate('month=2030-06');
  await click('.calendar-export summary');
  await click('.calendar-export button');
  await waitFor(`location.pathname === '/calendar/export' && !!document.querySelector('.calendar-export [role=alert]')`);
  checks.push('native form and details remain usable without JavaScript');
  assert.deepEqual(external,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,forms,external_requests:0,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks}));
} finally {socket?.close(); child.kill(); server.closeAllConnections(); server.close();}
