// Usage: node tests/check_partial_pages.mjs <PARTIAL_PAGES_DIR>
// Only serves pytest-rendered fixtures and local static files; no live database.
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {spawn} from 'node:child_process';
import {readFile, writeFile, stat} from 'node:fs/promises';
import {resolve} from 'node:path';

const out = resolve(process.argv[2] || '.scratch/python-rewrite/60-stage2/pages');
const manifest = (await Promise.all(['qa','reward','watch','discover'].map(async g => JSON.parse(await readFile(resolve(out, g+'-manifest.json'), 'utf8'))))).flat();
const canonical = value => {
  const url = new URL(value, 'http://127.0.0.1');
  for (const [k,v] of [...url.searchParams]) if (!v) url.searchParams.delete(k);
  url.searchParams.sort();
  return url.pathname + '?' + url.searchParams;
};
const pages = new Map(await Promise.all(manifest.map(async p => [canonical(p.url), await readFile(resolve(out,p.file),'utf8')])));
const requests = [], checks = [];
let mode = 'fast', slowNumber = 0, releaseResponse;
let watchState = false, postCount = 0;
let submitSnapshot;
let postedFields;
const server = createServer(async (req,res) => {
  try {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (url.pathname === '/observe') {
      submitSnapshot = JSON.parse(url.searchParams.get('state'));
      res.writeHead(204); res.end(); return;
    }
    if (url.pathname === '/favicon.ico') {res.writeHead(204); res.end(); return;}
    if (url.pathname === '/partial.js' || url.pathname === '/partial.css' || /^\/loading\/[a-z-]+\.svg$/.test(url.pathname)) {
      const file = resolve('app/static', url.pathname.slice(1));
      res.writeHead(200, {'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'image/svg+xml'});
      res.end(await readFile(file)); return;
    }
    const background = req.headers['sec-fetch-dest'] === 'empty';
    if (req.method === 'POST') {
      postCount++;
      let body = '';
      for await (const chunk of req) body += chunk;
      postedFields = Object.fromEntries(new URLSearchParams(body));
      if (mode === 'status') { res.writeHead(503); res.end('Failed'); return; }
      if (mode === 'hold-status') {
        await new Promise(r => {releaseResponse = r;});
        res.writeHead(503); res.end('Failed'); return;
      }
      if (mode === 'hold') await new Promise(r => {releaseResponse = r;});
      if (url.pathname === '/watch' || url.pathname === '/watch/seen') {
        watchState = url.pathname === '/watch' ? !watchState : watchState;
        res.writeHead(303, {Location:watchState ? '/saved' : '/?q=%E6%A4%85%E5%AD%90'}); res.end(); return;
      }
      res.writeHead(200, {'Content-Type':'text/html'}); res.end('<h1 id="posted">Queued</h1>'); return;
    }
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
      const allowed = ['GET','POST'].includes(req.method) && url.origin === origin;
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
  const navigate = async url => {
    mode = 'fast'; console.log('navigate', url);
    await cmd('Page.navigate',{url:origin+url});
    await waitFor(`document.readyState === 'complete' && location.pathname === ${JSON.stringify(url.split('?')[0])} && !!document.querySelector('script[src="/partial.js"]')`);
    await evaluate('window.pageToken = Math.random()');
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const assertSame = async (url, selector) => {
    const html = pages.get(canonical(url)); assert.ok(html, 'Comparison fixture '+url);
    assert.equal(await evaluate(`(() => {
      const expected = new DOMParser().parseFromString(${JSON.stringify(html)}, 'text/html').querySelector(${JSON.stringify(selector)});
      const normalize = element => {
        const copy = element.cloneNode(true);
        copy.querySelectorAll('h1[tabindex="-1"],h2[tabindex="-1"],h3[tabindex="-1"]').forEach(e => e.removeAttribute('tabindex'));
        return copy.outerHTML;
      };
      return normalize(document.querySelector(${JSON.stringify(selector)})) === normalize(expected);
    })()`), true, 'Direct server region matches '+url);
  };
  await cmd('Page.enable');
  await cmd('Fetch.enable',{patterns:[{urlPattern:'http://*'},{urlPattern:'https://*'}]});
  await cmd('Emulation.setDeviceMetricsOverride',{width:1280,height:700,deviceScaleFactor:1,mobile:false});

  const exampleCheck = async (keyboard = false) => {
    await evaluate(`document.querySelector('#qa-question').value = 'old draft'; document.querySelector('[name=include_all]').checked = true`);
    const before = await evaluate(`({history:document.querySelector('#qa-history').outerHTML, count:document.querySelector('.qa-form + p').textContent})`);
    const requestCount = requests.length, posts = postCount;
    const selector = keyboard ? '[data-qa-example]:last-child' : '[data-qa-example]';
    if (keyboard) {
      await evaluate(`document.querySelector(${JSON.stringify(selector)}).focus()`);
      await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13,text:'\r'});
      await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
    } else {
      const point = await evaluate(`(() => {const r=document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
      await cmd('Input.dispatchMouseEvent',{type:'mousePressed',...point,button:'left',clickCount:1});
      await cmd('Input.dispatchMouseEvent',{type:'mouseReleased',...point,button:'left',clickCount:1});
    }
    await waitFor(`document.activeElement === document.querySelector('#qa-question')`);
    assert.equal(await evaluate(`document.querySelector('#qa-question').value === document.querySelector(${JSON.stringify(selector)}).textContent && document.querySelector('[name=include_all]').checked`),true);
    await new Promise(r => setTimeout(r,200));
    assert.deepEqual(await evaluate(`({history:document.querySelector('#qa-history').outerHTML, count:document.querySelector('.qa-form + p').textContent})`),before);
    assert.equal(requests.length,requestCount); assert.equal(postCount,posts);
  };
  await navigate('/qa');
  for (const width of [1280,390]) {
    await cmd('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});
    await exampleCheck(); await exampleCheck(true);
    assert.equal(await evaluate('document.documentElement.scrollWidth <= innerWidth'),true);
    const shot = await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});
    await writeFile(resolve(out,`qa-examples-${width}.png`),Buffer.from(shot.data,'base64'));
  }
  await evaluate(`document.querySelector('.qa-history-filters [name=q]').value='椅子'; document.querySelector('.qa-history-filters').requestSubmit()`);
  await waitFor(`location.search.includes('q=') && !document.querySelector('#qa-history').hasAttribute('aria-busy')`);
  await exampleCheck(true);
  for (const group of ['qa-no-key','qa-exhausted']) {
    const fixture = JSON.parse(await readFile(resolve(out,group+'-manifest.json'),'utf8'))[0];
    const original = pages.get(canonical('/qa'));
    pages.set(canonical('/qa'),await readFile(resolve(out,fixture.file),'utf8'));
    await navigate('/qa'); await exampleCheck();
    assert.equal(await evaluate(`document.querySelector('.qa-form button').disabled`),true);
    pages.set(canonical('/qa'),original);
  }
  checks.push('examples mouse / keyboard / no requests / draft replacement / checkbox / disabled submit / partial history / 1280 and 390 screenshots');
  await cmd('Emulation.setDeviceMetricsOverride',{width:1280,height:700,deviceScaleFactor:1,mobile:false});

  for (const [url, selector, form, query, kind, text] of [
    ['/qa', '#qa-history', '.qa-history-filters', '椅子', 'chat', '正在找問答紀錄'],
    ['/rewards/classes', '#reward-classes', '.reward-class-filters', '椅子01', 'chest', '正在篩選獎勵'],
  ]) {
    console.log('no-js', url);
    await cmd('Emulation.setScriptExecutionDisabled',{value:true});
    await navigate(url);
    await evaluate(`document.querySelector(${JSON.stringify(form)}).querySelector('[name=q]').value = ${JSON.stringify(query)}; document.querySelector(${JSON.stringify(form)}).requestSubmit()`);
    await waitFor(`document.readyState === 'complete' && location.search.includes('q=')`);
    await assertSame(url+'?q='+encodeURIComponent(query), selector);
    await cmd('Emulation.setScriptExecutionDisabled',{value:false});
    await navigate(url);
    if (kind === 'chat') await evaluate(`document.querySelector('.qa-form textarea').value = 'keep my draft'`);
    const token = await evaluate('pageToken');
    mode = 'hold';
    await evaluate(`document.querySelector(${JSON.stringify(form)}).querySelector('[name=q]').value = ${JSON.stringify(query)}; document.querySelector(${JSON.stringify(form)}).requestSubmit()`);
    await waitFor(`!!document.querySelector('.partial-overlay:not([hidden])')`);
    assert.equal(await evaluate(`document.querySelector('.partial-overlay [role=status]').textContent`), text);
    assert.equal(await evaluate(`document.querySelector('.partial-overlay img').getAttribute('src')`), '/loading/'+kind+'.svg');
    assert.equal(await evaluate(`document.querySelector('main').inert`), true);
    releaseResponse();
    await waitFor(`location.search.includes('q=') && !document.querySelector('main').inert`);
    await assertSame(url+'?q='+encodeURIComponent(query), selector);
    assert.equal(await evaluate('pageToken'), token);
    if (kind === 'chat') assert.equal(await evaluate(`document.querySelector('.qa-form textarea').value`), 'keep my draft');
    mode = 'fast';
    await evaluate('history.back()');
    await waitFor(`location.search === '' && !document.querySelector(${JSON.stringify(form)}).querySelector('[name=q]').value`);
    await assertSame(url, selector);
    await evaluate('history.forward()');
    await waitFor(`location.search.includes('q=') && document.querySelector(${JSON.stringify(form)}).querySelector('[name=q]').value === ${JSON.stringify(query)}`);
    await assertSame(url+'?q='+encodeURIComponent(query), selector);
    await navigate(url);
    await click('[rel=next]');
    await waitFor(`location.search.includes('page=2')`);
    await assertSame(url+'?page=2', selector);
    checks.push(kind+' no-JS / filter / overlay / direct equality / back-forward / pagination');

    await navigate(url); mode = 'race'; slowNumber = 0;
    await evaluate(`document.querySelector(${JSON.stringify(form)}).querySelector('[name=q]').value = ${JSON.stringify(query)}; document.querySelector(${JSON.stringify(form)}).requestSubmit()`);
    await click('[rel=next]');
    await waitFor(`location.search.includes('page=2')`);
    await new Promise(r => setTimeout(r,1100));
    await assertSame(url+'?page=2', selector);
    checks.push(kind+' latest response wins');
  }

  const home = '/?q='+encodeURIComponent('椅子');
  await navigate(home); watchState = false;
  const token = await evaluate('pageToken');
  mode = 'hold';
  let posts = postCount;
  await click('[data-watch-id] .watch-form button');
  await waitFor(`document.querySelector('[data-watch-id]').dataset.busy === '1'`);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').disabled`), true);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').textContent`), '處理中…');
  await evaluate(`document.querySelector('[data-watch-id] form').requestSubmit()`);
  await waitFor('true');
  releaseResponse(); mode = 'fast';
  await waitFor(`!document.querySelector('[data-watch-id]').dataset.busy`);
  assert.equal(postCount-posts, 1);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').textContent`), '取消關注');
  assert.equal(await evaluate('pageToken'), token);
  assert.equal(await evaluate('location.pathname+location.search'), home);
  assert.equal(await evaluate(`!!document.querySelector('.partial-overlay:not([hidden])')`), false);
  checks.push('watch disabled / duplicate submit blocked / one POST / server controls / no overlay');

  await navigate(home+'&watched=1'); watchState = true;
  posts = postCount;
  await click('[data-watch-id] .watch-form button');
  await waitFor(`!document.querySelector('[data-watch-id]').dataset.busy`);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').textContent`), '關注獎勵');
  assert.equal(await evaluate(`!!document.querySelector('[data-watch-id] form[action="/watch/seen"]')`), false);
  assert.equal(await evaluate(`document.querySelector('.result-with-watch').classList.contains('has-watch-updates')`), false);
  assert.equal(postCount-posts, 1);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] [name=back]').value`), home+'&watched=1');
  checks.push('unwatch in watched filter updates controls and source hint');

  await navigate(home); mode = 'status'; posts = postCount;
  await click('[data-watch-id] .watch-form button');
  await waitFor(`!!document.querySelector('[data-watch-error]')`);
  assert.equal(await evaluate(`document.querySelector('[data-watch-error]').textContent`), '沒有更新成功，請重新整理頁面');
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').disabled`), false);
  assert.equal(await evaluate(`document.querySelector('[data-watch-id] button').textContent`), '關注獎勵');
  assert.equal(postCount-posts, 1, 'Failed mutation is never retried');
  await click('[data-watch-id] .watch-form button');
  await waitFor(`!document.querySelector('[data-watch-id]').dataset.busy`);
  assert.equal(await evaluate(`document.querySelectorAll('[data-watch-error]').length`), 1, 'Repeated failure keeps one error message');
  checks.push('watch failure restores controls and reports error without replay');

  for (const [label, url, action, saved, failed] of [
    ['watch success', home, '/watch', false, false],
    ['watch failure', home, '/watch', false, true],
    ['unwatch success', '/saved', '/watch', true, false],
    ['seen success', '/changed', '/watch/seen', true, false],
    ['seen failure', '/changed', '/watch/seen', true, true],
  ]) {
    await navigate(home); watchState = saved;
    if (url !== home) {
      await evaluate(`document.querySelector('.results').replaceWith(new DOMParser().parseFromString(${JSON.stringify(pages.get(canonical(url)))}, 'text/html').querySelector('.results'))`);
    }
    // Submit the second copy so a different control group cannot steal focus.
    await evaluate(`(() => {
      const original = document.querySelector('[data-watch-id]');
      const copy = original.closest('.result-with-watch').cloneNode(true);
      copy.querySelectorAll('[id]').forEach(e => e.removeAttribute('id'));
      copy.querySelector('[data-watch-id]').dataset.focusOrigin = '';
      original.closest('.results').append(copy);
      copy.querySelector('form[action="${action}"] button').focus();
    })()`);
    mode = failed ? 'hold-status' : 'hold'; posts = postCount;
    await cmd('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13,text:'\r'});
    await cmd('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
    await waitFor(`document.querySelector('[data-focus-origin]').dataset.busy === '1'`);
    await evaluate(`scrollTo(0, 0)`);
    const scroll = await evaluate('scrollY');
    releaseResponse(); mode = 'fast';
    await waitFor(`!document.querySelector('[data-focus-origin]').dataset.busy`);
    assert.equal(postCount-posts, 1, label+' sends one POST');
    const expectedAction = action === '/watch/seen' && !failed ? '/watch' : action;
    assert.equal(await evaluate(`document.activeElement === document.querySelector('[data-focus-origin] form[action="${expectedAction}"] button')`), true, label+' restores focus within submitted group');
    assert.equal(await evaluate('scrollY'), scroll, label+' restores focus without scrolling');
    assert.equal(await evaluate(`!!document.querySelector('[data-focus-origin]').closest('.result-with-watch').querySelector('[data-watch-error]')`), failed);
    if (action === '/watch/seen' && !failed) {
      assert.equal(await evaluate(`!!document.querySelector('[data-focus-origin] form[action="/watch/seen"]')`), false, 'Seen action disappears after acknowledgement');
    }
    checks.push('keyboard Enter / '+label+' / original group focus / no scroll');
  }

  for (const width of [1280, 390]) {
    await cmd('Emulation.setDeviceMetricsOverride',{width,height:844,deviceScaleFactor:1,mobile:false});
    await navigate(home); mode = 'status';
    await click('[data-watch-id] .watch-form button');
    await waitFor(`!!document.querySelector('[data-watch-error]')`);
    const layout = await evaluate(`(() => {
      const error = document.querySelector('[data-watch-error]');
      const card = error.closest('.result-with-watch');
      const rect = error.getBoundingClientRect();
      const text = [...card.querySelectorAll('.card-slot, button, .card-watch-controls p')];
      return {
        font: parseFloat(getComputedStyle(error).fontSize),
        bodyFont: Math.max(...[...card.querySelectorAll('article p')].map(e => parseFloat(getComputedStyle(e).fontSize))),
        overlaps: text.some(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && rect.left < r.right && rect.right > r.left && rect.top < r.bottom && rect.bottom > r.top; }),
        fits: rect.left >= 0 && rect.right <= innerWidth,
      };
    })()`);
    assert.ok(layout.font >= layout.bodyFont, 'Watch error at least as large as card body');
    assert.equal(layout.overlaps, false, 'Watch error does not overlap card text or controls');
    assert.equal(layout.fits, true, 'Watch error fits viewport');
    const {data} = await cmd('Page.captureScreenshot',{format:'png',captureBeyondViewport:true});
    await writeFile(resolve(out,`watch-error-${width}.png`),Buffer.from(data,'base64'));
    await click('[data-watch-id] .watch-form button');
    await waitFor(`!document.querySelector('[data-watch-id]').dataset.busy`);
    assert.equal(await evaluate(`document.querySelectorAll('[data-watch-error]').length`), 1);
    mode = 'fast'; watchState = false;
    await click('[data-watch-id] .watch-form button');
    await waitFor(`!document.querySelector('[data-watch-id]').dataset.busy`);
    assert.equal(await evaluate(`document.querySelectorAll('[data-watch-error]').length`), 0, 'Success clears prior error');
    checks.push('watch error readable without overlap / retry cleanup at '+width+'px');
  }
  await cmd('Emulation.setDeviceMetricsOverride',{width:1280,height:700,deviceScaleFactor:1,mobile:false});

  // Keep native POST navigation for question and discovery submissions.
  for (const [url, form, kind, text] of [
    ['/qa', '.qa-form', 'chat-search', '正在查詢活動資料'],
    ['/discover', 'form[action="/discover/check"]', 'notice', '正在檢查官方公告'],
  ]) {
    await navigate(url); mode = 'hold'; posts = postCount;
    if (kind === 'chat-search') await evaluate(`document.querySelector('.qa-form textarea').value = '測試問題'; document.querySelector('.qa-form [name=include_all]').checked = true`);
    // Chrome can defer Runtime.evaluate until a native navigation commits.
    // Capture the outgoing document from its timer, without blocking that load.
    submitSnapshot = undefined;
    await evaluate(`setTimeout(() => {
      const card = document.querySelector('.partial-overlay:not([hidden])');
      fetch('/observe?state='+encodeURIComponent(JSON.stringify({
        text:card?.querySelector('[role=status]').textContent,
        image:card?.querySelector('img').getAttribute('src'),
        inert:document.querySelector('main').inert,
      })));
    }, 900); document.querySelector(${JSON.stringify(form)}).requestSubmit()`);
    const deadline = Date.now()+5000;
    while (!submitSnapshot) {
      assert.ok(Date.now()<deadline, 'Outgoing submission overlay appears');
      await new Promise(r => setTimeout(r,50));
    }
    assert.deepEqual(submitSnapshot, {text,image:'/loading/'+kind+'.svg',inert:true});
    releaseResponse(); mode = 'fast';
    await waitFor(`!!document.querySelector('#posted') && document.readyState === 'complete'`);
    assert.equal(await evaluate('window.pageToken'), undefined);
    assert.equal(postCount-posts, 1);
    if (kind === 'chat-search') assert.deepEqual(postedFields,{question:'測試問題',include_all:'1'});
    checks.push(kind+' native POST / submit overlay / one write');
  }
  assert.deepEqual(external,[]);
  await writeFile(resolve(out,'browser-report.json'),JSON.stringify({checks,requests,postCount,external_requests:0,formal_requests:0},null,2));
  console.log(JSON.stringify({passed:checks.length,checks,external_requests:0,formal_requests:0}));
} finally {socket?.close(); child.kill(); server.closeAllConnections(); server.close();}
