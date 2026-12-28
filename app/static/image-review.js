"use strict";
const selection = document.querySelector("#image-selection");
const readButton = document.querySelector("#read-images");
function countImages() {
  if (readButton) readButton.textContent = `讀取勾選的 ${selection.querySelectorAll(':checked').length} 張`;
}
selection?.addEventListener("change", countImages);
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
document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.adopt) {
    const field = document.getElementsByName(button.dataset.adopt)[0];
    if (!field && button.dataset.adopt.includes('-rows-')) {
      const [sha, , index] = button.dataset.adopt.split('-');
      let marker = [...document.getElementsByName(`${sha}-row`)].find(input => input.value === index);
      if (!button.dataset.value) { marker?.closest('tr').remove(); dirtyCards.add(sha); return; }
      let data;
      try { data = JSON.parse(button.dataset.value); } catch { return; }
      if (!marker) {
        document.querySelector(`[data-add-row="${sha}"]`).click();
        marker = document.querySelector(`[data-rows="${sha}"] tbody tr:last-child input[type="hidden"]`);
      }
      for (const [key, value] of Object.entries(data)) {
        const input = document.getElementsByName(`${sha}-${marker.value}-${key}`)[0];
        if (input) { input.value = value || ''; input.dispatchEvent(new Event('input', {bubbles:true})); }
      }
      dirtyCards.add(sha);
    }
    if (field) { field.value = button.dataset.value; field.dispatchEvent(new Event('input', {bubbles:true})); }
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
      const input = document.createElement('textarea'); input.rows = 1; input.cols = 1; input.name = `${sha}-${index}-${key}`; input.setAttribute('form','image-confirm'); input.setAttribute('aria-label', table.tHead.rows[0].cells[i].textContent); td.append(input);
    });
    const remove = document.createElement('button'); remove.type = 'button'; remove.dataset.removeRow = ''; remove.textContent = '移除'; row.insertCell().append(remove);
  }
});

// Grow editable cells to keep complete names and currencies visible.
function sizeImageCells() {
  document.querySelectorAll('[data-rows] textarea').forEach(field => {
    field.style.height = 'auto';
    field.style.height = field.scrollHeight + 2 + 'px';
  });
}
document.addEventListener('input', sizeImageCells);
document.addEventListener('click', () => requestAnimationFrame(sizeImageCells));
document.addEventListener('toggle', sizeImageCells, true);
window.addEventListener('resize', sizeImageCells);
sizeImageCells();
const reviewArea = document.querySelector('#image-review-area');
const confirmBar = document.querySelector('.image-confirm-bar');
if (reviewArea && confirmBar) {
  confirmBar.hidden = true;
  new IntersectionObserver(entries => {
    confirmBar.hidden = !entries[0].isIntersecting;
  }).observe(reviewArea);
}
