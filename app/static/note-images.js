// Hidden original sources do not request images until their details are opened.
document.addEventListener('toggle', event => {
  if (!(event.target instanceof HTMLDetailsElement) || !event.target.open) return;
  for (const image of event.target.querySelectorAll('img[data-src]')) {
    let parent = image.closest('details');
    let visible = true;
    while (parent) {
      if (!parent.open) { visible = false; break; }
      parent = parent.parentElement?.closest('details');
    }
    if (visible) {
      image.src = image.dataset.src;
      image.removeAttribute('data-src');
    }
  }
}, true);

// Keep the complete HTML usable without JavaScript, then shorten long rewards.
(() => {
  const blocks = [];
  for (const block of document.querySelectorAll('[data-reward-block]')) {
    const button = block.querySelector('.reward-toggle');
    if (!button) continue;
    let rows = [...block.querySelectorAll('.reward-row')];
    if (!rows.length) {
      rows = [...block.querySelectorAll('tbody > tr')];
      if (rows[0]?.querySelector('th')) rows.shift();
    }
    if (rows.length <= 18) continue;
    const label = `顯示全部 ${rows.length} 次獎勵 ＋`;
    const setOpen = open => {
      rows.forEach((row, i) => { row.hidden = !open && i >= 18; });
      button.setAttribute('aria-expanded', String(open));
      button.textContent = open ? '收合獎勵 −' : label;
    };
    let open = false;
    setOpen(open);
    button.hidden = false;
    button.addEventListener('click', () => { open = !open; setOpen(open); });
    blocks.push({block, expand() { open = true; setOpen(true); }});
  }
  function revealHash(hash = location.hash) {
    let id;
    try { id = decodeURIComponent(hash.slice(1)); } catch { return; }
    const target = document.getElementById(id);
    if (!target) return;
    for (const item of blocks) {
      if (item.block.contains(target) || [...(target.querySelectorAll?.('[data-reward-block]') || [])].includes(item.block)) item.expand();
    }
    for (let node = target; node; node = node.parentElement) {
      if (node.tagName === 'DETAILS') node.open = true;
    }
    target.scrollIntoView?.({block: 'start'});
  }
  revealHash();
  addEventListener('hashchange', () => revealHash());
  document.addEventListener('click', event => {
    const link = event.target.closest?.('a[href^="#"]');
    if (link) revealHash(link.getAttribute('href'));
  });
  for (const link of document.querySelectorAll('[data-disclosure]')) {
    const panel = document.getElementById(link.dataset.disclosure);
    if (!panel) continue;
    panel.open = location.hash === `#${panel.id}`;
    link.setAttribute('aria-expanded', String(panel.open));
    link.addEventListener('click', event => {
      event.preventDefault();
      panel.open = !panel.open;
      link.setAttribute('aria-expanded', String(panel.open));
    });
  }
})();
