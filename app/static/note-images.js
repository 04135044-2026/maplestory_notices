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
