/* Progressive enhancement: every destination remains a server-rendered page. */
(() => {
  'use strict';
  const pending = new Map();
  let displayedURL = new URL(location.href);
  let overlay;
  let activeOverlay;
  let inertElements = [];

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
      inertElements = [...document.body.children].filter(e => e !== overlay && !e.inert);
      inertElements.forEach(e => { e.inert = true; });
    }
    activeOverlay = job;
    overlay.querySelector('img').src = `/loading/${job.kind}.svg`;
    overlay.querySelector('[role="status"]').textContent = loadingCopy(job.kind, job.url);
    overlay.hidden = false;
    overlay.querySelector('[tabindex]').focus({preventScroll: true});
  }

  function finish(job) {
    clearTimeout(job.delay);
    clearTimeout(job.timeout);
    if (activeOverlay === job) {
      overlay.hidden = true;
      inertElements.forEach(e => { e.inert = false; });
      inertElements = [];
      activeOverlay = null;
    }
    if (pending.get(job.selector) === job) pending.delete(job.selector);
  }

  function cancel(selector) {
    const job = pending.get(selector);
    if (job) { pending.delete(selector); job.controller.abort(); finish(job); }
  }

  function focusHeading(region) {
    const heading = region.querySelector('h1, h2, h3');
    if (heading) { heading.tabIndex = -1; heading.focus({preventScroll: true}); }
  }

  function setURL(url, selector, kind, push) {
    if (push) {
      history.replaceState({...history.state, partial: {selector, kind}}, '', location.href);
      history.pushState({partial: {selector, kind}}, '', url);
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
    const day = url.searchParams.get('day') || '';
    const panel = [...region.querySelector('template[data-calendar-days]').content.children]
      .find(e => e.dataset.calendarPanel === day);
    if (!panel) return false;
    cancel('#calendar-content');
    region.querySelector('.calendar-details > [data-calendar-panel]').replaceWith(panel.cloneNode(true));
    region.querySelectorAll('.calendar-date').forEach(link => {
      link.closest('.calendar-cell').classList.toggle('is-selected', link.dataset.calendarDay === day);
    });
    region.querySelectorAll('.calendar-more').forEach(link => {
      const target = new URL(link.href);
      if (day) target.searchParams.set('day', day); else target.searchParams.delete('day');
      link.setAttribute('href', target.pathname + target.search);
    });
    const form = region.querySelector('.calendar-filters');
    form.querySelector('[name="day"]')?.remove();
    if (day) {
      const input = document.createElement('input');
      input.type = 'hidden'; input.name = 'day'; input.value = day;
      form.querySelector('[name="month"]').after(input);
    }
    setURL(url, '#calendar-content', 'calendar', push);
    focusHeading(region.querySelector('.calendar-details'));
    return true;
  }

  async function update(url, selector, kind, push = true) {
    cancel(selector);
    const job = {url, selector, kind, controller: new AbortController()};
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
      document.title = page.title;
      setURL(url, selector, kind, push);
      finish(job);
      focusHeading(region);
    } catch {
      if (pending.get(selector) === job) {
        finish(job);
        location.assign(url.href);
      }
    } finally { finish(job); }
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

  document.addEventListener('submit', event => {
    const form = event.target;
    if (event.defaultPrevented || !form.matches('form[data-partial]') || form.method !== 'get') return;
    const url = new URL(form.action);
    if (url.origin !== location.origin) return;
    event.preventDefault();
    url.search = new URLSearchParams(new FormData(form, event.submitter)).toString();
    update(url, form.dataset.partial, form.dataset.loading || 'filter');
  });

  addEventListener('popstate', event => {
    for (const selector of [...pending.keys()]) cancel(selector);
    const url = new URL(location.href);
    if (selectDay(url, false)) return;
    const state = event.state?.partial;
    if (state) update(url, state.selector, state.kind, false);
    else location.reload();
  });
  addEventListener('pageshow', event => {
    if (event.persisted) for (const selector of [...pending.keys()]) cancel(selector);
  });
})();
