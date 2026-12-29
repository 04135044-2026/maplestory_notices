(() => {
  const badges = document.querySelectorAll('.admin-count');
  const storageKey = 'admin-counts';
  const inAdmin = document.querySelector('.admin-bar');
  function showCounts(values) {
    badges.forEach(b => b.textContent = values[b.dataset.count] || '');
  }
  let timer;
  let version = 0;
  async function updateCounts() {
    const current = ++version;
    try {
      const response = await fetch('/admin/counts', {cache:'no-store'});
      if (!response.ok) return;
      const counts = await response.json();
      if (version !== current) return;
      showCounts(counts);
      sessionStorage.setItem(storageKey, JSON.stringify({time:Date.now(), counts}));
    } catch { /* Keep the navigation usable offline. */ }
  }
  document.addEventListener('admin-change', () => {
    clearTimeout(timer);
    timer = setTimeout(updateCounts, 100);
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted && location.pathname === '/admin') location.reload();
    else if (location.pathname !== '/admin') {
      try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        if (inAdmin) sessionStorage.removeItem(storageKey);
        else if (saved && Date.now() - saved.time < 30000) return showCounts(saved.counts);
      } catch { /* Storage may be disabled. */ }
      updateCounts();
    } else {
      try { sessionStorage.removeItem(storageKey); } catch {}
    }
  });
})();

document.addEventListener('click', async event => {
  const button = event.target.closest('[data-copy-report]');
  if (!button) return;
  const feedback = button.nextElementSibling;
  try {
    await navigator.clipboard.writeText(button.dataset.copyReport);
    feedback.textContent = '已複製';
  } catch {
    feedback.textContent = '無法自動複製，請選取這段文字複製：' + button.dataset.copyReport;
  }
});
