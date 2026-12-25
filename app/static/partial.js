/* Progressive enhancement: every destination remains a server-rendered page. */
(() => {
  'use strict';
  const pending = new Map();
  let displayedURL = new URL(location.href);
  let overlay;
  let activeOverlay;
  let inertElements = [];
  let shownAt = 0;
  function newEntry() { return `${Date.now()}-${Math.random()}`; }
  let entry = history.state?.partialEntry || newEntry();
  history.replaceState({...history.state, partialEntry: entry}, '', location.href);
  function storedView() {
    try { return JSON.parse(sessionStorage.getItem(`partial:${entry}:${location.href}`)); }
    catch { return null; }
  }
  let restoring = storedView() || history.state?.partialView || null;
  let viewGeneration = 0;
  let restorationCancelled = false;
  function otherActivityPanels() {
    return [...document.querySelectorAll('.home-notice')]
      .filter(card => card.querySelector('h2')?.textContent === '其他活動')
      .flatMap(card => [...card.querySelectorAll('.home-methods')]);
  }
  function saveView() {
    const currentURL = new URL(location.href);
    if (restoring || currentURL.origin !== displayedURL.origin || currentURL.pathname !== displayedURL.pathname || currentURL.search !== displayedURL.search) return;
    displayedURL = currentURL;
    const view = {x: scrollX, y: scrollY, other: otherActivityPanels().map(panel => panel.open)};
    // Session storage is independent of history mutation quotas and survives reload.
    try { sessionStorage.setItem(`partial:${entry}:${displayedURL.href}`, JSON.stringify(view)); }
    catch { /* Leave native restoration in charge when storage is unavailable. */ }

  }
  function restoreView(view, region = null) {
    if (!view) return;
    otherActivityPanels().forEach((panel, i) => { panel.open = !!view.other?.[i]; });
    const generation = viewGeneration;
    // The card layout observer runs before these frames.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (generation !== viewGeneration || restoring !== view) return;
      if (region) focusHeading(region);
      scrollTo({left: view.x, top: view.y, behavior: 'instant'});
      restoring = null;
    }));
  }
  function stopRestoring(event) {
    if (event.type === 'keydown' && !['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) return;
    if (event.type === 'pointerdown' && event.target !== document.documentElement) return;
    restoring = null;
    restorationCancelled = true;
    viewGeneration++;
  }
  for (const type of ['wheel', 'touchmove', 'keydown', 'pointerdown']) addEventListener(type, stopRestoring, {passive: true});
  // Save at navigation boundaries, never at scroll-event frequency.
  document.addEventListener('click', event => {
    if (!event.defaultPrevented && event.target.closest?.('a[href]')) saveView();
  }, true);
  document.addEventListener('submit', saveView, true);
  addEventListener('scroll', saveView, {passive: true});
  addEventListener('beforeunload', saveView);
  addEventListener('pagehide', saveView);
  function syncCalendarSelection(form) {
    const toggle = form.querySelector('[data-calendar-select-all]');
    if (!toggle) return;
    const activities = [...form.querySelectorAll('input[name="activity"]')];
    const count = activities.filter(input => input.checked).length;
    toggle.checked = activities.length > 0 && count === activities.length;
    toggle.indeterminate = count > 0 && count < activities.length;
    toggle.disabled = activities.length === 0;
  }
  function enhanceCalendar() {
    document.querySelectorAll('.calendar-select-all').forEach(label => {
      label.hidden = false;
      syncCalendarSelection(label.closest('form'));
    });
  }
  function focusCalendarExportError() {
    const error = document.querySelector('[data-calendar-export-error]');
    if (!error) return;
    error.focus({preventScroll: true});
    error.scrollIntoView({block: 'center', behavior: 'instant'});
  }
  enhanceCalendar();
  // Start downloads while the page is idle, before a slow request needs a card.
  const icons = [...new Set([...document.querySelectorAll('[data-loading]')].map(e => e.dataset.loading))]
    .map(kind => { const img = new Image(); img.src = `/loading/${kind}.svg`; return img; });

  function loadingCopy(kind, url) {
    const month = Number(url.searchParams.get('month')?.split('-')[1]);
    return {
      calendar: `正在整理 ${month || ''} 月活動`,
      filter: '正在篩選活動', chest: '正在篩選獎勵', chat: '正在找問答紀錄',
      'chat-search': '正在查詢活動資料', notice: '正在檢查官方公告',
    }[kind] || '正在載入';
  }

  function showLoading(job) {
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.className = 'partial-overlay';
      overlay.hidden = true;
      overlay.innerHTML = '<div class="partial-loading-card" tabindex="-1"><img alt=""><div class="partial-dots" aria-hidden="true"><span></span><span></span><span></span></div><p role="status" aria-live="polite"></p></div>';
      document.body.append(overlay);
    }
    if (!activeOverlay) {
      shownAt = performance.now();
      inertElements = [...document.body.children].filter(e => e !== overlay && !e.inert);
      inertElements.forEach(e => { e.inert = true; });
    }
    activeOverlay = job;
    overlay.querySelector('img').src = `/loading/${job.kind}.svg`;
    overlay.querySelector('[role="status"]').textContent = loadingCopy(job.kind, job.url);
    overlay.hidden = false;
    overlay.querySelector('[tabindex]').focus({preventScroll: true});
  }

  async function finish(job) {
    clearTimeout(job.delay);
    clearTimeout(job.timeout);
    if (activeOverlay === job) {
      await new Promise(resolve => setTimeout(resolve, Math.max(0, 500 - (performance.now() - shownAt))));
      if (activeOverlay !== job) return false;
      overlay.hidden = true;
      inertElements.forEach(e => { e.inert = false; });
      inertElements = [];
      activeOverlay = null;
    }
    if (pending.get(job.selector) === job) pending.delete(job.selector);
    return true;
  }

  function cancel(selector, successor) {
    const job = pending.get(selector);
    if (job) {
      pending.delete(selector); job.cancelled = true; job.controller?.abort();
      if (successor && activeOverlay === job) showLoading(successor);
      finish(job);
    }
  }

  function focusHeading(region) {
    const heading = region.querySelector('h1, h2, h3');
    if (heading) { heading.tabIndex = -1; heading.focus({preventScroll: true}); }
  }

  function setURL(url, selector, kind, push) {
    if (push) {
      history.replaceState({...history.state, partial: {selector, kind}}, '', location.href);
      entry = newEntry();
      history.pushState({partial: {selector, kind}, partialEntry: entry}, '', url);
    }
    displayedURL = new URL(url);
  }

  function sameCalendar(a, b) {
    if (a.origin !== b.origin || a.pathname !== b.pathname) return false;
    const state = (u, current = false) => {
      const p = new URLSearchParams(u.search);
      // The entry URL /calendar omits the month selected by the server.
      if (current && !p.get('month')) p.set('month', document.querySelector('#calendar-content').dataset.calendarMonth);
      p.delete('day');
      for (const [k, v] of [...p]) if (!v) p.delete(k);
      p.sort();
      return p.toString();
    };
    return state(a) === state(b, true);
  }

  function selectDay(url, push) {
    const region = document.querySelector('#calendar-content');
    if (!region || !sameCalendar(url, displayedURL)) return false;
    const day = url.searchParams.get('day') || region.dataset.calendarDefaultDay;
    const panel = [...region.querySelector('template[data-calendar-days]').content.children]
      .find(e => e.dataset.calendarPanel === day);
    if (!panel) return false;
    if (push) { restoring = null; viewGeneration++; }
    cancel('#calendar-content');
    region.querySelector('.calendar-details > [data-calendar-panel]').replaceWith(panel.cloneNode(true));
    region.querySelectorAll('.calendar-date').forEach(link => {
      link.closest('.calendar-cell').classList.toggle('is-selected', link.dataset.calendarDay === day);
    });
    region.querySelectorAll('.calendar-more, .calendar-periods-toggle, [data-calendar-export-link]').forEach(link => {
      const target = new URL(link.href);
      if (day) target.searchParams.set('day', day); else target.searchParams.delete('day');
      link.setAttribute('href', target.pathname + target.search);
    });
    region.querySelectorAll('.calendar-filters, .calendar-export form').forEach(form => {
      form.querySelector('[name="day"]')?.remove();
      if (day) {
        const input = document.createElement('input');
        input.type = 'hidden'; input.name = 'day'; input.value = day;
        form.querySelector('[name="month"]').after(input);
      }
    });
    if (push) history.replaceState(history.state, '', url);
    displayedURL = new URL(url);
    focusHeading(region.querySelector('.calendar-details'));
    if (push && matchMedia('(max-width: 900px)').matches) {
      region.querySelector('.calendar-details h2').scrollIntoView({
        behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start',
      });
    }
    return true;
  }

  async function update(url, selector, kind, push = true) {
    if (push) {
      saveView();
      restoring = null;
      viewGeneration++;
    }
    const view = restoring;
    const job = {url, selector, kind, controller: new AbortController()};
    cancel(selector, job);
    pending.set(selector, job);
    job.delay = setTimeout(() => showLoading(job), 300);
    // The deadline includes response body transfer, not just response headers.
    job.timeout = setTimeout(() => job.controller.abort(), 10000);
    try {
      const response = await fetch(url, {signal: job.controller.signal});
      if (response.status !== 200 || response.redirected) throw Error('Unexpected page response');
      const html = await response.text();
      if (pending.get(selector) !== job) return;
      const page = new DOMParser().parseFromString(html, 'text/html');
      const region = page.querySelector(selector);
      const current = document.querySelector(selector);
      if (!region || !current) throw Error('Missing page region');
      current.replaceWith(region);
      enhanceCalendar();
      document.title = page.title;
      setURL(url, selector, kind, push);
      if (await finish(job) && !job.cancelled) {
        if (!push && view && restoring === view) restoreView(view, region);
        else if (push) focusHeading(region);
      }
    } catch {
      if (pending.get(selector) === job) {
        await finish(job);
        if (job.cancelled) return;
        location.assign(url.href);
      }
    }
  }

  async function toggleWatch(form, event) {
    const controls = form.closest('[data-watch-id]');
    if (!controls || location.pathname !== '/') return false;
    event.preventDefault();
    const key = controls.dataset.watchId;
    const peers = [...document.querySelectorAll('[data-watch-id]')].filter(e => e.dataset.watchId === key);
    if (peers.some(e => e.dataset.busy)) return true;
    const body = new URLSearchParams(new FormData(form, event.submitter));
    // Unwatching in "only watched" still needs the server's unsaved controls.
    const back = new URL(location.href); back.searchParams.delete('watched');
    body.set('back', back.pathname + back.search);
    const errorHost = e => e.closest('.result-with-watch') || e;
    peers.forEach(e => { errorHost(e).querySelector('[data-watch-error]')?.remove(); });
    const originals = peers.map(e => e.innerHTML);
    peers.forEach(e => {
      e.dataset.busy = '1';
      e.querySelectorAll('button').forEach(b => { b.disabled = true; });
      e.querySelector(`form[action="${form.getAttribute('action')}"] button`).textContent = '處理中…';
    });
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(new URL(form.getAttribute('action'), document.baseURI), {method: 'POST', body, signal: controller.signal});
      if (response.status !== 200 || new URL(response.url).origin !== location.origin) throw Error('Watch failed');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const fresh = [...page.querySelectorAll('[data-watch-id]')].find(e => e.dataset.watchId === key);
      if (!fresh) throw Error('Missing watch controls');
      peers.forEach(e => {
        e.innerHTML = fresh.innerHTML;
        e.querySelectorAll('[name=back]').forEach(input => { input.value = location.pathname + location.search; });
        e.closest('.result-with-watch').classList.toggle('has-watch-updates', !!e.querySelector('form[action="/watch/seen"]'));
      });
    } catch {
      peers.forEach((e, i) => {
        e.innerHTML = originals[i];
        const error = document.createElement('p'); error.dataset.watchError = '';
        error.setAttribute('role', 'alert'); error.textContent = '沒有更新成功，請重新整理頁面'; errorHost(e).append(error);
      });
    } finally {
      clearTimeout(timeout); peers.forEach(e => { delete e.dataset.busy; });
      const button = controls.querySelector(`form[action="${form.getAttribute('action')}"] button`) || controls.querySelector('button');
      button?.focus({preventScroll: true});
    }
    return true;
  }

  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a');
    if (!link || link.target || link.hasAttribute('download')) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin) return;
    if (link.matches('.calendar-date, .calendar-count, .calendar-sunday') && selectDay(url, true)) {
      event.preventDefault(); return;
    }
    if (!link.dataset.partial) return;
    event.preventDefault();
    update(url, link.dataset.partial, link.dataset.loading || 'calendar');
  });

  document.addEventListener('change', event => {
    const input = event.target;
    if (!input.matches('.export-download input')) return;
    const form = input.closest('form');
    if (input.matches('[data-calendar-select-all]')) {
      form.querySelectorAll('input[name="activity"]').forEach(activity => { activity.checked = input.checked; });
    }
    if (input.matches('[data-calendar-select-all], [name="activity"]')) syncCalendarSelection(form);
  });

  document.addEventListener('submit', event => {
    const form = event.target;
    if (event.defaultPrevented) return;
    if (form.closest('[data-watch-id]') && location.pathname === '/') {
      toggleWatch(form, event); return;
    }
    if (form.matches('form[data-loading]:not([data-partial])')) {
      if (form.dataset.submitting) { event.preventDefault(); return; }
      form.dataset.submitting = '1';
      // Named controls (for example discover's input[name=action]) can shadow
      // HTMLFormElement.action, so read the attribute rather than that property.
      const job = {selector: 'submission', url: new URL(form.getAttribute('action'), document.baseURI), kind: form.dataset.loading};
      pending.set(job.selector, job);
      job.delay = setTimeout(() => showLoading(job), 300);
      return; // Preserve the browser's ordinary POST and redirect flow.
    }
    if (event.defaultPrevented || !form.matches('form[data-partial]') || form.method !== 'get') return;
    const url = new URL(form.getAttribute('action'), document.baseURI);
    if (url.origin !== location.origin) return;
    event.preventDefault();
    url.search = new URLSearchParams(new FormData(form, event.submitter)).toString();
    update(url, form.dataset.partial, form.dataset.loading || 'filter');
  });

  addEventListener('popstate', event => {
    const url = new URL(location.href);
    for (const selector of [...pending.keys()]) cancel(selector);
    viewGeneration++;
    restorationCancelled = false;
    entry = event.state?.partialEntry || newEntry();
    restoring = storedView() || event.state?.partialView || null;
    if (url.origin === displayedURL.origin && url.pathname === displayedURL.pathname && url.search === displayedURL.search) {
      displayedURL = url;
      restoreView(restoring);
      return;
    }
    if (selectDay(url, false)) { restoreView(restoring); return; }
    const state = event.state?.partial;
    if (state) update(url, state.selector, state.kind, false);
    else location.reload();
  });
  addEventListener('pageshow', event => {
    if (event.persisted) for (const selector of [...pending.keys()]) cancel(selector);
    document.querySelectorAll('[data-submitting]').forEach(e => { delete e.dataset.submitting; });
    restoring = restorationCancelled ? null : storedView() || history.state?.partialView || null;
    restoreView(restoring);
    enhanceCalendar();
    focusCalendarExportError();
  });
})();

// Place cards by measured height while retaining chronological DOM order.
(() => {
  function layout() {
    document.querySelectorAll('.home-cards, .qa-card-grid').forEach(container => {
      const cards = [...container.children];
      const desktop = window.innerWidth > 700;
      const columns = container.matches('.home-cards') ? 3 : 2;
      const width = (container.clientWidth - 18 * (columns - 1)) / columns;
      const heights = Array(columns).fill(0);
      cards.forEach((card, index) => {
        card.style.position = desktop ? 'absolute' : '';
        card.style.width = desktop ? `${width}px` : '';
        const col = columns === 2 ? index % 2 : heights.indexOf(Math.min(...heights));
        card.style.left = desktop ? `${col * (width + 18)}px` : '';
        card.style.top = desktop ? `${heights[col]}px` : '';
        heights[col] += card.offsetHeight + 18;
      });
      container.style.height = desktop ? `${Math.max(0, ...heights)}px` : '';
    });
  }
  new MutationObserver(layout).observe(document.body, {childList: true, subtree: true});
  window.addEventListener('resize', layout);
  document.addEventListener('toggle', layout, true);
  document.fonts.ready.then(layout);
  layout();
})();
