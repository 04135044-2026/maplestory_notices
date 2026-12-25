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
    const original = target.matches?.('[data-method-original]') ? target : null;
    (original?.closest('.note-method') || target).scrollIntoView?.({block: 'start'});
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

// Native details remain available without scripting; the enhanced control stays
// beside the heading while its panel participates in the comparison grid.
(() => {
  const nav = document.querySelector('.method-jumps');
  const links = [...(nav?.querySelectorAll('a') || [])];
  const methods = [...document.querySelectorAll('.note-method')];
  if (!methods.length) return;
  const syncPanels = [];
  let selectedMethod;
  let spacer;
  function userScroll(event) {
    if (event.type === 'pointerdown' && event.target !== document.documentElement) return;
    if (event.type === 'keydown' && !['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) return;
    selectedMethod = null;
    if (spacer) spacer.style.height = '0px';
  }
  for (const type of ['wheel', 'touchmove', 'keydown', 'pointerdown']) addEventListener(type, userScroll, {passive: true});
  for (const link of links) link.addEventListener('click', (event = {}) => {
    if (event.defaultPrevented || (event.button !== undefined && event.button !== 0) || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.target || link.hasAttribute('download')) return;
    event.preventDefault?.();
    history.replaceState(history.state, '', link.hash);
    selectedMethod = methods.find(method => link.hash === `#${method.id}`);
    if (selectedMethod) {
      // Keep the keyboard entry point without drawing a new container outline.
      const method = selectedMethod;
      const outline = method.style.outline;
      if (outline !== 'none') {
        method.style.outline = 'none';
        method.addEventListener('blur', () => { method.style.outline = outline; }, {once: true});
      }
      selectedMethod.tabIndex = -1;
      selectedMethod.focus({preventScroll: true});
    }
    settleHash();
    track();
  });
  const navHeight = () => nav?.getBoundingClientRect().height || 0;
  function track() {
    document.documentElement.style.setProperty('--method-nav-height', `${navHeight()}px`);
    let current;
    for (const method of methods) {
      const top = method.getBoundingClientRect().top;
      if (top <= navHeight() + 24 && (!current || top > current.getBoundingClientRect().top + 2)) current = method;
    }
    if (innerHeight + scrollY >= document.documentElement.scrollHeight - 2) {
      current = methods.filter(method => method.getBoundingClientRect().top < innerHeight).at(-1);
    }
    current = selectedMethod || current;
    const active = links.find(link => link.hash === `#${current?.id}`);
    for (const link of links) {
      if (link === active) {
        if (!link.hasAttribute('aria-current')) {
          link.setAttribute('aria-current', 'location');
          const box = link.getBoundingClientRect(), frame = nav.getBoundingClientRect();
          if (box.left < frame.left) nav.scrollLeft -= frame.left - box.left;
          if (box.right > frame.right) nav.scrollLeft += box.right - frame.right;
        }
      } else link.removeAttribute('aria-current');
    }
  }
  for (const method of methods) {
    const panel = method.querySelector('[data-method-original]');
    if (!panel) continue;
    const summary = panel.querySelector('summary');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'original-toggle';
    button.setAttribute('aria-controls', panel.id);
    summary.hidden = true;
    method.querySelector('.method-heading').append(button);
    const sync = () => {
      method.classList.toggle('original-open', panel.open);
      button.setAttribute('aria-expanded', String(panel.open));
      button.textContent = panel.open ? '收合官方原文 −' : '看官方原文 ＋';
    };
    button.addEventListener('click', () => {
      const top = method.getBoundingClientRect().top;
      // Reserve room before layout can shrink and clamp the current scroll offset.
      if (!spacer) {
        spacer = document.createElement('div');
        spacer.setAttribute('aria-hidden', 'true');
        document.body.append(spacer);
      }
      const previousY = scrollY;
      spacer.style.height = `${innerHeight}px`;
      panel.open = !panel.open;
      sync();
      const desiredY = previousY + method.getBoundingClientRect().top - top;
      const contentHeight = document.documentElement.scrollHeight - innerHeight;
      spacer.style.height = `${Math.max(0, desiredY + innerHeight - contentHeight)}px`;
      scrollBy({top: method.getBoundingClientRect().top - top, behavior: 'instant'});
    });
    panel.addEventListener('toggle', sync);
    syncPanels.push(sync);
    sync();
  }
  track();
  addEventListener('scroll', track, {passive: true});
  addEventListener('resize', track);
  if (nav && typeof ResizeObserver !== 'undefined') new ResizeObserver(track).observe(nav);
  // Initial hash scrolling above happened before the comparison grid was ready.
  function alignHash() {
    if (!location.hash) return;
    syncPanels.forEach(sync => sync());
    let target;
    try { target = document.getElementById(decodeURIComponent(location.hash.slice(1))); } catch { return; }
    const anchor = target?.matches('[data-method-original]') ? target.closest('.note-method') : target;
    anchor?.scrollIntoView({block: 'start'});
  }
  alignHash();
  function settleHash() {
    requestAnimationFrame(() => requestAnimationFrame(alignHash));
  }
  addEventListener('load', settleHash);
  addEventListener('pageshow', settleHash);
  addEventListener('hashchange', settleHash);
})();
