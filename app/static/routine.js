(() => {
  let opener;
  function focusHere(element) {
    element.focus({preventScroll: true});
    element.scrollIntoView({block: 'nearest'});
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('#routine-time button[type=button]');
    if (!button) return;
    const form = button.form;
    const editor = form.querySelector('#time-editor');
    if (button.hasAttribute('data-calendar')) {
      const picker = button.nextElementSibling;
      const field = button.previousElementSibling.querySelector('input');
      const match = field.value.trim().match(/^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$/);
      picker.value = match ? [match[1], match[2].padStart(2, '0'), match[3].padStart(2, '0')].join('-') : '';
      picker.onchange = () => {
        field.value = picker.value;
        focusHere(field);
      };
      if (picker.showPicker) picker.showPicker();
      else picker.click();
    } else if (button.hasAttribute('data-edit-time')) {
      opener = button;
      editor.hidden = false;
      focusHere(editor.querySelector('input'));
    } else if (button.hasAttribute('data-cancel-time')) {
      form.reset();
      editor.hidden = true;
      form.querySelector('#time-error').textContent = '';
      form.querySelector('[aria-invalid]')?.removeAttribute('aria-invalid');
      focusHere(opener);
    }
  });

  document.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && event.target.matches('#time-editor input')) {
      event.preventDefault();
      const form = event.target.form;
      form.requestSubmit(form.querySelector('button[value=manual]'));
    }
  });

  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('#routine-time form')) return;
    event.preventDefault();
    if (form.ariaBusy === 'true') return;
    const body = new URLSearchParams(new FormData(form));
    body.set('source', event.submitter?.value || 'manual');
    const error = form.querySelector('#time-error');
    error.textContent = '';
    form.querySelector('[aria-invalid]')?.removeAttribute('aria-invalid');
    form.ariaBusy = 'true';
    const buttons = form.querySelectorAll('button');
    buttons.forEach(button => button.disabled = true);
    try {
      const response = await fetch(form.action, {method: 'POST', body});
      if (response.status === 422) {
        const result = await response.json();
        const field = form.elements.namedItem(result.field);
        error.textContent = result.message;
        field.setAttribute('aria-invalid', 'true');
        field.setAttribute('aria-describedby', error.id);
        field.closest('.time-row').before(error);
        focusHere(field);
        return;
      }
      if (!response.ok && response.status !== 409) throw Error();
      const next = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (!next.querySelector('dl.activity-meta')) throw Error();
      for (const selector of ['.activity-state', 'dl.activity-meta', '#routine-time']) {
        const replacement = next.querySelector(selector);
        if (replacement) document.querySelector(selector).replaceWith(replacement);
        else document.querySelector(selector)?.remove();
      }
      const status = document.querySelector('#time-update, #time-status') ||
        document.querySelector('.activity-state');
      status.tabIndex = -1;
      focusHere(status);
    } catch {
      form.append(error);
      error.textContent = '無法確認儲存結果，請重新整理後核對時間。';
    } finally {
      form.ariaBusy = 'false';
      buttons.forEach(button => button.disabled = false);
    }
  });
})();
