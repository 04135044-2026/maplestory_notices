(() => {
  const panel = document.querySelector('#discovery-progress');
  if (!panel || panel.dataset.active !== 'true') return;
  document.querySelector('#discovery-refresh')?.remove();
  let leaving = false;
  window.addEventListener('pagehide', () => { leaving = true; });
  async function poll() {
    if (leaving) return;
    try {
      const response = await fetch('/discover/status.json', {
        credentials: 'same-origin', cache: 'no-store',
      });
      if (!response.ok) throw new Error('Progress unavailable');
      const data = await response.json();
      if (leaving) return;
      const state = document.querySelector('#discovery-state');
      if (data.active) state.setAttribute('aria-current', 'step');
      else state.removeAttribute('aria-current');
      document.querySelector('#discovery-status-text').textContent =
        (data.active ? '背景處理中' : '全部處理完成') + '：' + data.processed + ' / ' + data.total + ' 篇' +
        (data.failed ? '，失敗 ' + data.failed + ' 篇' : '');
      const bar = document.querySelector('#discovery-bar');
      bar.max = data.total || 1;
      bar.value = data.processed;
      document.querySelector('#discovery-percent').textContent = data.percent + '%';
      const current = document.querySelector('#discovery-current');
      current.hidden = !data.current_title;
      if (data.current_title) current.setAttribute('aria-current', 'step');
      else current.removeAttribute('aria-current');
      document.querySelector('#discovery-current-text').textContent = '正在處理：' + (data.current_title || '');
      const items = data.recent.map(item => {
        const line = document.createElement('li');
        line.textContent = item.title + '：' + item.result;
        return line;
      });
      document.querySelector('#discovery-results').replaceChildren(...items);
      if (!data.active) { window.location.reload(); return; }
    } catch {
      // The durable worker continues even if this tab loses its connection.
    }
    if (!leaving) window.setTimeout(poll, 2000);
  }
  window.setTimeout(poll, 2000);
})();
