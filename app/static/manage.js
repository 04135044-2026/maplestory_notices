// Progressive enhancement: the server always renders working edit forms.
(() => {
  const methods = [...document.querySelectorAll('.manage-method')];
  let active = null;

  function closeEditor() {
    if (!active) return true;
    const textarea = active.querySelector('textarea');
    if (textarea.value !== textarea.defaultValue &&
        !window.confirm('修正內容尚未儲存，確定要放棄修改嗎？')) return false;
    active.reset();
    active.hidden = true;
    active.closest('.correction-field').querySelector('.edit-toggle')
      .setAttribute('aria-expanded', 'false');
    active = null;
    return true;
  }

  for (const field of document.querySelectorAll('.correction-field')) {
    const editor = field.querySelector('.correction-editor');
    const toggle = field.querySelector('.edit-toggle');
    const cancel = field.querySelector('.edit-cancel');
    editor.hidden = true;
    toggle.hidden = false;
    toggle.setAttribute('aria-expanded', 'false');
    cancel.hidden = false;
    toggle.addEventListener('click', () => {
      if (active === editor || !closeEditor()) return;
      active = editor;
      editor.hidden = false;
      toggle.setAttribute('aria-expanded', 'true');
      editor.querySelector('textarea').focus();
    });
    cancel.addEventListener('click', () => {
      if (closeEditor()) toggle.focus();
    });
  }

  const controls = document.querySelector('.manage-controls');
  controls.hidden = false;
  controls.querySelector('[data-methods-open]').addEventListener('click', () => {
    for (const method of methods) method.open = true;
  });
  controls.querySelector('[data-methods-close]').addEventListener('click', () => {
    if (!closeEditor()) return;
    for (const method of methods) method.open = false;
  });

  // Native detail toggles also protect an unsaved editor inside the method.
  for (const method of methods) {
    method.addEventListener('toggle', () => {
      if (!method.open && active && method.contains(active) && !closeEditor()) {
        method.open = true;
      }
    });
  }
  let target;
  try { target = document.getElementById(decodeURIComponent(location.hash.slice(1))); }
  catch { return; }
  if (target?.classList.contains('manage-method')) {
    target.open = true;
    target.scrollIntoView();
  }
})();
