"use strict";
const selection = document.querySelector("#image-selection");
const readButton = document.querySelector("#read-images");
function countImages() {
  if (readButton) readButton.textContent = `讀取勾選的 ${document.querySelectorAll('[form="image-selection"]:checked').length} 張`;
}
document.addEventListener("change", event => {
  if (event.target.matches?.('[form="image-selection"]')) countImages();
});
countImages();
const status = document.querySelector('[data-image-status]');
let interacted = false;
['input', 'click', 'toggle', 'scroll'].forEach(event => document.addEventListener(event, () => { interacted = true; }, {capture: true, passive: true}));
async function refreshProgress() {
  try {
    const response = await fetch(location.href, {cache: 'no-store'});
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const next = page.querySelector('[data-image-status]');
    if (!next) return;
    status.textContent = next.textContent;
    status.dataset.imageStatus = next.dataset.imageStatus;
    if (next.dataset.imageStatus === 'running') {
      setTimeout(refreshProgress, 3000);
    } else if (interacted) {
      const link = document.createElement('a');
      link.href = location.href;
      link.textContent = '有新的結果，重新整理';
      status.after(link);
    } else {
      location.reload();
    }
  } catch { setTimeout(refreshProgress, 3000); }
}
if (status?.dataset.imageStatus === 'running') setTimeout(refreshProgress, 3000);

const confirmForm = document.querySelector('#image-confirm');
const reviewFields = () => [...document.querySelectorAll('[form="image-confirm"][name]')];
const storageKey = 'image-review-edits';
let edits = {};
try { edits = JSON.parse(sessionStorage.getItem(storageKey) || '{}'); } catch {}
for (const field of reviewFields()) {
  if (field.type !== 'checkbox' && Object.hasOwn(edits, field.name)) field.value = edits[field.name];
}
function persistEdits() {
  try { sessionStorage.setItem(storageKey, JSON.stringify(edits)); } catch {}
}
function countConfirm() {
  const button = document.querySelector('#confirm-images');
  if (button) button.textContent = `確認勾選的 ${document.querySelectorAll('[name="confirm"]:checked').length} 張圖片`;
}
document.addEventListener('input', event => {
  const field = event.target;
  if (field.getAttribute('form') === 'image-confirm' && field.type !== 'checkbox') {
    dirtyCards.add(field.name.split('-')[0]);
    edits[field.name] = field.value;
    persistEdits();
  }
  countConfirm();
});
countConfirm();
let submitting = false;
const dirtyCards = new Set(Object.keys(edits).map(key => key.split("-")[0]));
confirmForm?.addEventListener('submit', event => {
  const selected = new Set([...document.querySelectorAll('[name="confirm"]:checked')].map(b => b.value));
  if ([...dirtyCards].some(sha => !selected.has(sha)) && !confirm('其他未勾選圖片有尚未送出的修改，仍要繼續？')) {
    event.preventDefault(); return;
  }
  for (const field of document.querySelectorAll('[name="confirm"]:checked:not(:disabled)')) {
    for (const key of Object.keys(edits)) if (key.startsWith(field.value + '-')) delete edits[key];
  }
  persistEdits();
  submitting = true;
});
// Warn before navigation or another action can discard unsent changes.
window.addEventListener('beforeunload', event => {
  if (!submitting && (Object.keys(edits).length || dirtyCards.size)) { event.preventDefault(); event.returnValue = ''; }
});
function markAdopted(button) {
  button.closest('.image-diff').querySelectorAll('[data-adopt]').forEach(choice => {
    const selected = choice === button;
    choice.setAttribute('aria-pressed', String(selected));
    choice.textContent = `${selected ? '已採用' : '採用'} ${choice.dataset.provider}`;
  });
}

function revealImageField(field) {
  const cell = field.closest('td[data-field]');
  if (!cell?.dataset?.field) return;
  const table = cell.closest('table');
  const key = cell.dataset.field;
  const index = ['name','pack','price','currency','limit','limit_marker','section'].indexOf(key);
  table.tHead.rows[0].cells[index].hidden = false;
  table.querySelectorAll(`td[data-field="${key}"]`).forEach(td => { td.hidden = false; });
}

document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.adopt) {
    const target = button.dataset.adopt.replace(/-rows-(\d+)-/, '-$1-');
    const field = document.getElementsByName(target)[0];
    if (!field && /^.+-rows-\d+$/.test(button.dataset.adopt)) {
      const [sha, , index] = button.dataset.adopt.split('-');
      let marker = [...document.getElementsByName(`${sha}-row`)].find(input => input.value === index || input.dataset.adoptIndex === index);
      if (!button.dataset.value) { marker?.closest('tr').remove(); dirtyCards.add(sha); markAdopted(button); return; }
      let data;
      try { data = JSON.parse(button.dataset.value); } catch { return; }
      if (!marker) {
        document.querySelector(`[data-add-row="${sha}"]`).click();
        marker = document.querySelector(`[data-rows="${sha}"] tbody tr:last-child input[type="hidden"]`);
        marker.dataset.adoptIndex = index;
      }
      for (const [key, value] of Object.entries(data)) {
        const input = document.getElementsByName(`${sha}-${marker.value}-${key}`)[0];
        if (input) { input.value = value || ''; if (input.value) revealImageField(input); input.dispatchEvent(new Event('input', {bubbles:true})); }
      }
      dirtyCards.add(sha);
      markAdopted(button);
    }
    if (field) {
      field.value = button.dataset.value;
      revealImageField(field);
      const details = field.closest('details');
      if (details) details.open = true;
      field.dispatchEvent(new Event('input', {bubbles:true}));
      markAdopted(button);
    }
  }
  if (button.dataset.confirmOne) {
    const boxes = [...document.querySelectorAll('[name="confirm"]')];
    const previous = boxes.map(b => b.checked);
    boxes.forEach(b => { b.checked = b.value === button.dataset.confirmOne; });
    confirmForm.requestSubmit();
    boxes.forEach((b, i) => { b.checked = previous[i]; });
  }
  if (button.hasAttribute('data-show-fields')) {
    button.closest('[data-review-card]').querySelectorAll('th,td').forEach(cell => { if (!cell.querySelector('[type="hidden"]')) cell.hidden = false; });
  }
  if (button.hasAttribute('data-remove-row')) {
    if (confirm('移除這一列？尚未確認前可重新整理復原。')) { dirtyCards.add(button.closest('[data-review-card]').dataset.reviewCard); button.closest('tr').remove(); }
  }
  if (button.dataset.addRow) {
    const sha = button.dataset.addRow;
    dirtyCards.add(sha);
    const table = document.querySelector(`[data-rows="${sha}"]`);
    const index = 'new' + Date.now();
    const row = table.tBodies[0].insertRow();
    const hidden = document.createElement('input');
    hidden.type = 'hidden'; hidden.name = `${sha}-row`; hidden.value = index; hidden.setAttribute('form', 'image-confirm');
    const cell = row.insertCell(); cell.hidden = true; cell.append(hidden);
    const keys = ['name','pack','price','currency','limit','limit_marker','section'];
    keys.forEach((key, i) => {
      const td = row.insertCell(); td.hidden = table.tHead.rows[0].cells[i].hidden;
      td.dataset.field = key; td.dataset.label = table.tHead.rows[0].cells[i].textContent;
      const input = document.createElement('textarea'); input.rows = 1; input.cols = 1; input.placeholder = '—'; input.name = `${sha}-${index}-${key}`; input.setAttribute('form','image-confirm'); input.setAttribute('aria-label', table.tHead.rows[0].cells[i].textContent); td.append(input);
    });
    const remove = document.createElement('button'); remove.type = 'button'; remove.dataset.removeRow = ''; remove.textContent = '移除'; row.insertCell().append(remove);
  }
});

// Desktop columns fit their longest value; mobile cells grow vertically.
let imageMeasure;
function imageTextWidth(field) {
  imageMeasure ||= document.createElement('canvas').getContext('2d');
  const style = window.getComputedStyle(field);
  imageMeasure.font = style.font;
  const textWidth = Math.max(...(field.value || field.placeholder || '—').split('\n').map(line => imageMeasure.measureText(line).width));
  return Math.ceil(textWidth + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + parseFloat(style.borderLeftWidth) + parseFloat(style.borderRightWidth));
}
function sizeImageCells(root = document) {
  const desktop = window.matchMedia('(min-width:701px)').matches;
  root.querySelectorAll('[data-rows]').forEach(table => {
    const fields = [...table.querySelectorAll('textarea')];
    for (const field of fields) {
      field.wrap = desktop ? 'off' : 'soft';
      field.style.width = desktop ? 'auto' : '100%';
      field.style.height = desktop ? '2.2em' : 'auto';
      if (desktop) {
        field.style.width = Math.max(24, imageTextWidth(field)) + 'px';
      } else {
        field.style.height = field.scrollHeight + 2 + 'px';
      }
    }
    if (desktop) {
      for (const key of ['name','pack','price','currency','limit','limit_marker','section']) {
        const column = fields.filter(field => field.name.endsWith('-' + key));
        const width = Math.max(24, ...column.map(field => parseFloat(field.style.width)));
        column.forEach(field => { field.style.width = width + 'px'; });
      }
    }
  });
  root.querySelectorAll('[data-compact-field]').forEach(field => {
    field.style.width = desktop ? Math.min(root.clientWidth || 600, Math.max(48, imageTextWidth(field))) + 'px' : '100%';
    field.style.height = 'auto';
    field.style.height = field.scrollHeight + 2 + 'px';
  });
}

function sizeChangedCard(event) {
  const card = event.target.closest('[data-review-card]');
  if (card?.querySelectorAll) sizeImageCells(card);
}
document.addEventListener('input', sizeChangedCard);
document.addEventListener('click', event => requestAnimationFrame(() => sizeChangedCard(event)));
document.addEventListener('toggle', sizeChangedCard, true);
window.addEventListener('resize', () => sizeImageCells());
sizeImageCells();
const reviewArea = document.querySelector('#image-review-area');
const confirmBar = document.querySelector('.image-confirm-bar');
if (reviewArea && confirmBar) {
  confirmBar.hidden = true;
  new IntersectionObserver(entries => {
    confirmBar.hidden = !entries[0].isIntersecting;
  }).observe(reviewArea);
}

// Preserve the viewport for individual grouping and naming submissions.
document.addEventListener('submit', event => {
  if (event.target.matches?.('[data-preserve-scroll]')) {
    sessionStorage.setItem('image-selection-scroll', String(window.scrollY));
  }
});
const selectionScroll = sessionStorage.getItem('image-selection-scroll');
if (selectionScroll !== null) {
  sessionStorage.removeItem('image-selection-scroll');
  requestAnimationFrame(() => window.scrollTo(0, Number(selectionScroll)));
}
