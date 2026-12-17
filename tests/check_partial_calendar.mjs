// Usage: node tests/check_partial_calendar.mjs <PARTIAL_PREVIEW_DIR>
// Only serves pytest-rendered fixtures and local static files; no live database.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {readFile, writeFile, stat} from 'node:fs/promises';
import {resolve} from 'node:path';

const out = resolve(process.argv[2] || '.scratch/python-rewrite/60-stage1/preview');
const manifest = JSON.parse(await readFile(resolve(out, 'preview-manifest.json'), 'utf8'));
const canonical = value => {
  const url = new URL(value, 'http://127.0.0.1');
  for (const [k,v] of [...url.searchParams]) if (!v) url.searchParams.delete(k);
  url.searchParams.sort();
  return url.pathname + '?' + url.searchParams;
};
const pages = new Map(await Promise.all(manifest.map(async p => [canonical(p.url), await readFile(resolve(out,p.file),'utf8')])));
const requests = [], checks = [];
let mode = 'fast', slowNumber = 0, releaseResponse, iconDelay = 0;
const server = createServer(async (req,res) => {
  try {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (url.pathname === '/favicon.ico') {res.writeHead(204); res.end(); return;}
    if (url.pathname === '/partial.js' || url.pathname === '/partial.css' || /^\/loading\/[a-z-]+\.svg$/.test(url.pathname)) {
      const file = resolve('app/static', url.pathname.slice(1));
      if (file.endsWith('.svg') && iconDelay) await new Promise(r => setTimeout(r, iconDelay));
      res.writeHead(200, {'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'image/svg+xml'});
      res.end(await readFile(file)); return;
    }
    const background = req.headers['sec-fetch-dest'] === 'empty';
    requests.push({url:req.url, background, mode});
    if (background) {
      if (mode === 'timeout') return;
      if (mode === 'network') { res.destroy(); return; }
      if (mode === 'status') { res.writeHead(503); res.end('Failed'); return; }
      if (mode === 'missing') { res.writeHead(200, {'Content-Type':'text/html'}); res.end('<title>Missing</title>'); return; }
      if (mode === 'slow') await new Promise(r => setTimeout(r, 800));
      if (mode === 'medium') await new Promise(r => setTimeout(r, 400));
      if (mode === 'hold') await new Promise(r => {releaseResponse = r;});
      if (mode === 'race') await new Promise(r => setTimeout(r, ++slowNumber === 1 ? 1000 : 50));
    }
    const html = pages.get(canonical(req.url));
    if (!html) throw Error('Missing fixture '+req.url);
    res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}); res.end(html);
  } catch (error) { res.writeHead(500); res.end(String(error)); }
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const port = server.address().port, origin = `http://127.0.0.1:${port}`;
const chrome = process.env.LIST_CARD_BROWSER || resolve(process.env.LOCALAPPDATA, 'ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe');
await stat(chrome);
const child = spawn(chrome, ['--headless','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--remote-debugging-port=0',`--user-data-dir=${out}/browser-profile-${Date.now()}`,'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','about:blank'], {windowsHide:true,stdio:['ignore','ignore','pipe']});
let socket;
const external = [];
try {
  const ws = await new Promise((r,j) => {
    let buffer = ''; const timeout = setTimeout(() => j(Error('Browser timeout')),20000);
    child.on('error',j); child.stderr.on('data', chunk => {
      buffer += chunk; const match = buffer.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/\S+)/);
      if (match) {clearTimeout(timeout); r(match[1]);}
    });
  });
  socket = new WebSocket(ws);
  await new Promise((r,j) => {socket.onopen = r; socket.onerror = j;});
  let seq = 0; const pending = new Map();
  const send = (method, params = {}, sessionId) => new Promise((r,j) => {
    const id = ++seq; const timeout = setTimeout(() => { pending.delete(id); j(Error('CDP timeout: '+method+' '+JSON.stringify(params))); }, 15000); pending.set(id, {r,j,timeout}); socket.send(JSON.stringify({id,method,params,...(sessionId ? {sessionId} : {})}));
  });
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const p = pending.get(message.id); pending.delete(message.id);
      if (p) { clearTimeout(p.timeout); message.error ? p.j(Error(JSON.stringify(message.error))) : p.r(message.result); }
    } else if (message.method === 'Fetch.requestPaused') {
      const req = message.params.request, url = new URL(req.url);
      const allowed = req.method === 'GET' && url.origin === origin;
      if (!allowed) external.push(req.url);
      send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest', {requestId:message.params.requestId,...(allowed ? {} : {errorReason:'BlockedByClient'})}, message.sessionId).catch(() => {});
    }
  };
  const {targetId} = await send('Target.createTarget',{url:'about:blank'});
  const {sessionId} = await send('Target.attachToTarget',{targetId,flatten:true});
  const cmd = (m,p) => send(m,p,sessionId);
  const evaluate = async expression => {
    const r = await cmd('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
    if (r.exceptionDetails) throw Error(JSON.stringify(r.exceptionDetails)); return r.result.value;
  };
  const waitFor = async (expression, timeout = 5000) => {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      if (await evaluate(expression)) return;
      await new Promise(r => setTimeout(r,50));
    }
    throw Error('Timed out: '+expression);
  };
  const navigate = async (query = 'month=2030-06&day=2030-06-09') => {
    await cmd('Page.navigate',{url:origin+'/calendar?'+query});
    await waitFor(`document.readyState === 'complete' && location.search === ${JSON.stringify(new URL(origin+'/calendar?'+query).search)} && !!document.querySelector('#calendar-content')`);
    await evaluate('window.pageToken = Math.random()');
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const assertSame = async url => {
    const html = pages.get(canonical(url)); assert.ok(html, 'Comparison fixture '+url);
    assert.equal(await evaluate(`(() => {
      const expected = new DOMParser().parseFromString(${JSON.stringify(html)}, 'text/html').querySelector('#calendar-content');
      function normalized(element) {
        const copy = element.cloneNode(true);
        const walker = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT), blanks = [];
        while(walker.nextNode()) if (!walker.currentNode.textContent.trim()) blanks.push(walker.currentNode);
        blanks.forEach(n => n.remove());
        copy.querySelectorAll('a[href]').forEach(a => {
          const u = new URL(a.getAttribute('href'), location.href); u.searchParams.sort();
          a.setAttribute('href', u.pathname + u.search + u.hash);
        });
        return copy.outerHTML;
      }
      return normalized(document.querySelector('#calendar-content')) === normalized(expected);
    })()`), true, 'Server and browser region differ: '+url);
  };
  await cmd('Page.enable');
  await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});
  await cmd('Emulation.setDeviceMetricsOverride',{width:1280,height:700,deviceScaleFactor:1,mobile:false});

  // A browser with scripts disabled still follows ordinary date links.
  await cmd('Emulation.setScriptExecutionDisabled',{value:true});
  await navigate();
  await click('.calendar-date[data-calendar-day="2030-06-16"]');
  await waitFor(`location.search.includes('day=2030-06-16') && document.readyState === 'complete'`);
  await assertSame('/calendar?month=2030-06&day=2030-06-16');
  checks.push('no-JavaScript navigation');
  await cmd('Emulation.setScriptExecutionDisabled',{value:false});
  await navigate('');
  let entryCount = requests.length;
  await click('.calendar-date[data-calendar-day="2030-06-09"]');
  assert.equal(requests.length,entryCount);
  await assertSame('/calendar?month=2030-06&day=2030-06-09');
  await evaluate('history.back()');
  await waitFor(`location.search === '' && document.querySelector('aside > [data-calendar-panel]').dataset.calendarPanel === ''`);
  checks.push('default month entry / zero-request date / back to entry URL');
  await navigate();
  let count = requests.length;
  const token = await evaluate('pageToken');
  await evaluate('scrollTo(0,250)');
  const scroll = await evaluate('scrollY');
  await click('.calendar-date[data-calendar-day="2030-06-16"]');
  assert.equal(requests.length,count);
  assert.equal(await evaluate('scrollY'),scroll);
  assert.equal(await evaluate('pageToken'),token);
  await assertSame('/calendar?month=2030-06&day=2030-06-16');
  await evaluate('history.back()');
  await waitFor(`location.search.includes('day=2030-06-09')`);
  await assertSame('/calendar?month=2030-06&day=2030-06-09');
  await evaluate('history.forward()');
  await waitFor(`location.search.includes('day=2030-06-16')`);
  await assertSame('/calendar?month=2030-06&day=2030-06-16');
  assert.equal(requests.length,count);
  checks.push('instant day / zero requests / scroll preserved / day back-forward / direct equality');

  await navigate();
  await click('.calendar-more[href*="expanded=2030-06-03"]');
  await waitFor(`location.search.includes('expanded=2030-06-03')`);
  await assertSame('/calendar?month=2030-06&day=2030-06-09&expanded=2030-06-03');
  assert.equal(await evaluate('typeof window.pageToken'), 'number');
  assert.equal(await evaluate(`!!document.querySelector('.partial-overlay:not([hidden])')`),false);
  checks.push('expansion / fast request skips overlay');

  await navigate();
  await evaluate(`document.querySelector('[name=watched]').checked = true; document.querySelector('.calendar-filters').requestSubmit()`);
  await waitFor(`location.search.includes('watched=1')`);
  await assertSame('/calendar?month=2030-06&day=2030-06-09&watched=1');
  await navigate(); mode = 'hold';
  await evaluate(`document.querySelector('[name=watched]').checked = true; document.querySelector('.calendar-filters').requestSubmit()`);
  await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
  assert.equal(await evaluate(`document.querySelector('[role=status]').textContent`),'正在篩選活動');
  releaseResponse();
  await waitFor(`location.search.includes('watched=1')`);
  mode = 'fast';
  await navigate();
  await click('.calendar-bar');
  await waitFor(`location.search.includes('notice=n0')`);
  await assertSame('/calendar?month=2030-06&day=2030-06-02&notice=n0');
  checks.push('filter and notice bars / direct equality');

  await navigate();
  const monthToken = await evaluate('pageToken');
  mode = 'hold';
  await click('[rel=next]');
  await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
  assert.equal(await evaluate(`document.querySelector('[role=status]').textContent`),'正在整理 7 月活動');
  assert.equal(await evaluate(`document.querySelector('main').inert && document.querySelector('header').inert`),true);
  const bounds = await evaluate(`(() => { const r = document.querySelector('nav a[href="/calendar"]').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()`);
  await cmd('Input.dispatchMouseEvent',{type:'mousePressed',button:'left',clickCount:1,...bounds});
  await cmd('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',clickCount:1,...bounds});
  await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Tab',windowsVirtualKeyCode:9});
  await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Tab',windowsVirtualKeyCode:9});
  assert.equal(await evaluate(`document.activeElement.closest('main, header') === null`),true);
  await cmd('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.partial-dots span')).animationName`),'none');
  const shot = await cmd('Page.captureScreenshot',{format:'png'});
  await writeFile(resolve(out,'loading-desktop.png'),Buffer.from(shot.data,'base64'));
  assert.equal(await evaluate(`!!document.querySelector('.partial-overlay:not([hidden])')`),true);
  releaseResponse();
  await waitFor(`location.search === '?month=2030-07'`);
  await waitFor(`!document.querySelector('main').inert`);
  assert.equal(await evaluate('pageToken'),monthToken);
  assert.equal(await evaluate(`document.querySelector('main').inert`),false);
  assert.equal(await evaluate(`document.activeElement.tagName`),'H1');
  await assertSame('/calendar?month=2030-07');
  mode = 'fast';
  await evaluate('history.back()');
  await waitFor(`location.search.includes('day=2030-06-09') && document.querySelector('[data-calendar-month]').dataset.calendarMonth === '2030-06'`);
  await assertSame('/calendar?month=2030-06&day=2030-06-09');
  await evaluate('history.forward()');
  await waitFor(`document.querySelector('[data-calendar-month]').dataset.calendarMonth === '2030-07'`);
  await assertSame('/calendar?month=2030-07');
  checks.push('slow overlay / inert mouse and keyboard / reduced motion / heading focus / month back-forward');

  await cmd('Network.enable');
  await cmd('Network.setCacheDisabled',{cacheDisabled:true});
  mode = 'fast'; iconDelay = 1500; await navigate(); mode = 'medium';
  await waitFor(`performance.getEntriesByName(location.origin+'/loading/calendar.svg').some(e => e.duration >= 1400)`);
  await click('[rel=next]');
  await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
  const shown = Date.now();
  assert.equal(await evaluate(`getComputedStyle(document.querySelector('.partial-loading-card')).outlineStyle`), 'none');
  assert.equal(await evaluate(`document.querySelector('.partial-loading-card img').complete && document.querySelector('.partial-loading-card img').naturalWidth > 0`), true);
  await waitFor(`!document.querySelector('main').inert`);
  assert.ok(Date.now() - shown >= 450, 'Overlay remains visible for 500ms (50ms polling tolerance)');
  assert.equal(await evaluate(`getComputedStyle(document.activeElement).outlineStyle`), 'none');
  checks.push('400ms response / minimum overlay duration / preloaded image / no focus outlines');
  iconDelay = 0;
  await cmd('Network.setCacheDisabled',{cacheDisabled:false});

  // A second request takes over the existing card without restarting its clock.
  mode = 'fast'; await navigate(); mode = 'hold';
  await click('[rel=next]');
  await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
  await evaluate(`window.overlayTransitions = []; new MutationObserver(() => overlayTransitions.push(document.querySelector('.partial-overlay').hidden)).observe(document.querySelector('.partial-overlay'), {attributes:true,attributeFilter:['hidden']})`);
  const releaseOld = releaseResponse;
  await new Promise(r => setTimeout(r,350));
  const takeover = Date.now(); mode = 'fast';
  await evaluate(`document.querySelector('[rel=next]').href = '/calendar?month=2030-08'; document.querySelector('[rel=next]').click()`);
  releaseOld();
  await waitFor(`location.search === '?month=2030-08' && !document.querySelector('main').inert`);
  assert.ok(Date.now()-takeover < 350, 'Taking over a card does not restart its 500ms clock');
  assert.deepEqual(await evaluate('overlayTransitions.filter(Boolean)'), [true]);
  checks.push('overlay handoff has no intermediate hide');

  await navigate(); mode = 'race'; slowNumber = 0;
  await click('[rel=next]');
  await new Promise(r => setTimeout(r,80));
  await evaluate(`document.querySelector('[rel=next]').href = '/calendar?month=2030-08'; document.querySelector('[rel=next]').click()`);
  await waitFor(`location.search === '?month=2030-08'`);
  await new Promise(r => setTimeout(r,1100));
  await assertSame('/calendar?month=2030-08');
  checks.push('out-of-order responses keep latest complete month');
  mode = 'fast'; await navigate(); mode = 'slow';
  await click('[rel=next]');
  await click('.calendar-date[data-calendar-day="2030-06-16"]');
  await new Promise(r => setTimeout(r,900));
  await assertSame('/calendar?month=2030-06&day=2030-06-16');
  checks.push('day click cancels pending month');

  for (const failure of ['status','network','missing','timeout']) {
    mode = 'fast'; await navigate(); const oldToken = await evaluate('pageToken');
    mode = failure; const started = Date.now();
    await click('[rel=next]');
    await waitFor(`location.search === '?month=2030-07' && document.readyState === 'complete' && window.pageToken === undefined`, failure === 'timeout' ? 12500 : 5000);
    assert.notEqual(await evaluate('window.pageToken'),oldToken);
    assert.equal(await evaluate(`!!document.querySelector('.partial-overlay:not([hidden])')`),false);
    await assertSame('/calendar?month=2030-07');
    if (failure === 'timeout') assert.ok(Date.now()-started >= 9900);
    checks.push(failure+' falls back to document navigation');
  }
  mode = 'fast';
  await cmd('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
  mode = 'fast'; await navigate();
  await evaluate(`window.dayScrolls = []; const originalScroll = Element.prototype.scrollIntoView; Element.prototype.scrollIntoView = function(options) { dayScrolls.push(options); originalScroll.call(this,options); }`);
  await click('.calendar-date[data-calendar-day="2030-06-16"]');
  await waitFor(`document.querySelector('.calendar-details h2').getBoundingClientRect().top >= -1 && document.querySelector('.calendar-details h2').getBoundingClientRect().top < innerHeight`);
  assert.deepEqual(await evaluate('dayScrolls.map(s => s.behavior)'), ['instant']);
  await evaluate('history.back()');
  await waitFor(`location.search.includes('day=2030-06-09')`);
  assert.equal(await evaluate('dayScrolls.length'), 1, 'History does not scroll to the day');
  await cmd('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'no-preference'}]});
  await click('.calendar-date[data-calendar-day="2030-06-16"]');
  assert.deepEqual(await evaluate('dayScrolls.map(s => s.behavior)'), ['instant','smooth']);
  checks.push('single-column day scroll / reduced motion / no history scroll');
  await navigate(); mode = 'hold'; await click('[rel=next]');
  await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
  assert.equal(await evaluate(`document.documentElement.scrollWidth <= innerWidth`),true);
  const narrow = await cmd('Page.captureScreenshot',{format:'png'});
  await writeFile(resolve(out,'loading-narrow.png'),Buffer.from(narrow.data,'base64'));
  releaseResponse();
  await waitFor(`location.search === '?month=2030-07'`);
  checks.push('mobile overlay fits viewport');
  assert.deepEqual(external,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,requests,external_requests:0,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks,external_requests:0,formal_requests:0}));
} finally {socket?.close(); child.kill(); server.closeAllConnections(); server.close();}
