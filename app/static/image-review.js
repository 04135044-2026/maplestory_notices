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
    for (const job of document.querySelectorAll('[data-image-job]')) {
      const updated = [...page.querySelectorAll('[data-image-job]')].find(item => item.dataset.imageJob === job.dataset.imageJob);
      if (updated) job.querySelector('[data-job-summary]').textContent = updated.querySelector('[data-job-summary]').textContent;
    }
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


const groupLabels = {text: '辨識文字', appearance: '只放圖', unused: '不放圖'};
function updateRuleConflicts() {
  const summary = document.querySelector('[data-conflict-summary]');
  const list = document.querySelector('[data-conflict-list]');
  if (!summary || !list) return;
  const cards = [...document.querySelectorAll('[data-group-card]')].filter(card => !card.querySelector('[data-rule-conflict]').hidden);
  const rules = new Set(cards.map(card => card.querySelector('[data-conflict-id]').textContent));
  summary.textContent = `有衝突的規則：${rules.size} 條`;
  list.replaceChildren();
  for (const card of cards) {
    const link = document.createElement('a');
    link.href = '#' + card.id;
    link.textContent = `和規則 ${card.querySelector('[data-conflict-id]').textContent} 不同：${card.querySelector('[name=title]').value || '未命名圖片'}`;
    const row = document.createElement('p'); row.append(link); list.append(row);
  }
}
function showGroup(group) {
  document.querySelectorAll('[data-group-panel]').forEach(panel => { panel.hidden = panel.dataset.groupPanel !== group; });
  document.querySelectorAll('[data-group-tab]').forEach(tab => tab.setAttribute('aria-selected', String(tab.dataset.groupTab === group)));
}
document.querySelectorAll('[data-group-tab]').forEach(tab => tab.addEventListener('click', () => showGroup(tab.dataset.groupTab)));
let groupMessage;
function showGroupMessage(status, notice) {
  groupMessage?.clear();
  const nodes = [status, notice].filter(Boolean);
  let timer;
  const paused = new Set();
  const cancel = () => clearTimeout(timer);
  const clear = () => { cancel(); nodes.forEach(node => { node.textContent = ''; }); };
  const schedule = () => { cancel(); if (!paused.size) timer = setTimeout(clear, 6000); };
  nodes.forEach(node => {
    const enter = () => { paused.add(node); cancel(); };
    const leave = event => {
      if (node.contains?.(event.relatedTarget) || node.matches?.(':hover, :focus-within')) return;
      paused.delete(node); schedule();
    };
    node.onmouseenter = enter; node.onmouseleave = leave;
    node.onfocusin = enter; node.onfocusout = leave;
    if (node.matches?.(':hover, :focus-within')) paused.add(node);
  });
  groupMessage = {clear};
  schedule();
}
let latestSave = 0;
async function saveImageGroup(form, group, title, position, command = 'group', confirmGroup = false) {
  if (form.dataset.busy) return;
  const card = form.closest('[data-group-card]');
  const previous = {group: card.dataset.group, title: form.elements.title.defaultValue, parent: card.parentNode, next: card.nextSibling};
  const status = form.querySelector('[data-group-status]');
  const sequence = ++latestSave;
  groupMessage?.clear();
  groupMessage = undefined;
  const notice = document.querySelector('[data-group-notice]');
  const box = document.querySelector('[data-conflict-notice]');
  const ownBox = box?.dataset.conflictNotice === card.dataset.groupCard ? box : null;
  const feedback = [status, notice, ownBox?.querySelector('[role=status]')].filter(Boolean);
  form.dataset.busy = 'true';
  form.setAttribute('aria-busy', 'true');
  const controls = [...form.querySelectorAll('button,input')];
  if (ownBox) controls.push(...ownBox.querySelectorAll('button'));
  controls.push(...card.querySelectorAll('[data-rule-conflict] button'));
  controls.forEach(control => { control.disabled = true; });
  status.classList.add('image-processing');
  feedback.forEach(node => { node.textContent = '處理中…'; });
  try {
    const body = new URLSearchParams({action:command, sha:card.dataset.groupCard, group, title, confirm_group:String(confirmGroup)});
    const response = await fetch(form.getAttribute('action'), {method:'POST', headers:{Accept:'application/json'}, body});
    if (!response.ok) throw new Error('save failed');
    const result = await response.json();
    const conflict = card.querySelector('[data-rule-conflict]');
    if (conflict) { conflict.hidden = !result.conflict; conflict.querySelector('[data-conflict-id]').textContent = result.conflict || ''; }
    const pending = card.querySelector('[data-image-pending]');
    if (pending) pending.hidden = !result.pending;
    const autoTitle = card.querySelector('[data-auto-title]');
    if (autoTitle) autoTitle.hidden = !result.auto_title;
    card.dataset.group = result.group;
    form.elements.title.value = result.title;
    form.elements.title.defaultValue = result.title;
    updateRuleConflicts();
    card.querySelector('[data-name-choice]').hidden = result.group !== 'appearance';
    card.querySelector('[data-read-choice]').hidden = result.group !== 'text';
    const checkbox = card.querySelector('[name=selected]');
    checkbox.disabled = result.group !== 'text';
    checkbox.checked = result.group === 'text';
    form.querySelectorAll('button[name=group]').forEach(button => button.setAttribute('aria-pressed', String(button.value === result.group)));
    if (previous.group !== result.group) {
      const destination = document.querySelector(`[data-group-panel="${result.group}"] .image-cards`);
      if (position?.parent === destination) {
        destination.insertBefore(card, position.next?.parentNode === destination ? position.next : null);
      } else destination.append(card);
    }
    document.querySelectorAll('[data-group-count]').forEach(count => { count.textContent = document.querySelectorAll(`[data-group-card][data-group="${count.dataset.groupCount}"]`).length; });
    if (!result.conflict) ownBox?.remove();
    countImages();
    if (sequence !== latestSave) {
      status.textContent = '';
      return;
    }
    status.textContent = command === 'exception' ? '已設為例外' : command.startsWith('undo') ? '已復原' : previous.group !== result.group ? `已改到${groupLabels[result.group]}` : title !== previous.title ? '名稱已儲存' : '分組已確認';
    const message = status.textContent;
    const restore = document.createElement('button');
    restore.type = 'button'; restore.textContent = '復原';
    restore.addEventListener('click', () => saveImageGroup(form, previous.group, previous.title, previous, 'undo_group'));
    if (result.undoable) status.append(restore);
    if (notice) {
      notice.replaceChildren(document.createTextNode(message));
      if (result.undoable) { const button = restore.cloneNode(true); notice.append(button); button.addEventListener('click', () => saveImageGroup(form, previous.group, previous.title, previous, 'undo_group')); }
    }
    showGroupMessage(status, notice);
    if (result.conflict) showConflictNotice(card);
  } catch {
    const retry = () => saveImageGroup(form, group, title, position, command, confirmGroup);
    for (const node of feedback) {
      if (node === notice && sequence !== latestSave) continue;
      node.textContent = '未能儲存，請再按一次。';
      if (ownBox) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '再試一次';
      button.addEventListener('click', retry);
      node.append(button);
    }
  } finally {
    delete form.dataset.busy;
    form.setAttribute('aria-busy', 'false');
    status.classList.remove('image-processing');
    controls.forEach(control => { control.disabled = false; });
  }
}
document.querySelectorAll('[data-group-form]').forEach(form => {
  const name = form.elements.title;
  form.querySelectorAll('button[name=group]').forEach(button => button.addEventListener('mousedown', event => event.preventDefault()));
  const saveName = () => {
    if (name.value !== name.defaultValue) saveImageGroup(form, form.closest('[data-group-card]').dataset.group, name.value);
  };
  form.addEventListener('submit', event => {
    event.preventDefault();
    saveImageGroup(form, event.submitter?.value || form.closest('[data-group-card]').dataset.group, name.value, undefined, 'group', true);
  });
  name.addEventListener('blur', saveName);
  name.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); saveName(); } });
});
document.querySelectorAll('[data-rule-conflict] form').forEach(form => {
  form.addEventListener('submit', event => {
    event.preventDefault();
    const card = form.closest('[data-group-card]');
    const groupForm = card.querySelector('[data-group-form]');
    saveImageGroup(groupForm, card.dataset.group, groupForm.elements.title.value, undefined, event.submitter.value);
  });
});

function showConflictNotice(card) {
  document.querySelector('[data-conflict-notice]')?.remove();
  const box = document.createElement('aside');
  box.dataset.conflictNotice = card.dataset.groupCard; box.setAttribute('role', 'alert');
  const header = document.createElement('header');
  const thumbnail = document.createElement('img');
  thumbnail.src = card.querySelector('img').src;
  thumbnail.alt = '';
  const name = document.createElement('strong');
  name.textContent = card.querySelector('[name=title]').value.trim()
    || card.querySelector('.image-sources').dataset.activityTitle
    || '未命名圖片';
  header.append(thumbnail, name);
  const id = card.querySelector('[data-conflict-id]').textContent;
  const rule = [...document.querySelectorAll('[data-rule-id]')].find(node => node.dataset.ruleId === id);
  const text = document.createElement('p');
  text.textContent = `和規則 ${id} 不同`;
  if (rule) text.textContent += `：${rule.dataset.description} → ${groupLabels[rule.dataset.target]}`;
  box.append(header, text);
  for (const [label, command] of [['只有這張例外','exception'],['改回去','undo_conflict']]) {
    const button = document.createElement('button'); button.textContent = label;
    button.onclick = () => saveImageGroup(
      card.querySelector('[data-group-form]'), card.dataset.group,
      card.querySelector('[name=title]').value, undefined, command,
    );
    box.append(button);
  }
  const edit = document.createElement('a'); edit.href='#image-rules'; edit.textContent='修改規則'; box.append(edit);
  const close = document.createElement('button'); close.textContent='稍後處理'; close.onclick=()=>box.remove(); box.append(close);
  const feedback = document.createElement('p');
  feedback.setAttribute('role', 'status');
  box.append(feedback);
  document.body.append(box);
}
document.addEventListener?.('click', event => {
  const link = event.target.closest('a[href^="#image-"]');
  if (!link?.getAttribute) return;
  const id = link.getAttribute('href').slice(1);
  const target = document.getElementById(id);
  if (!target) return;
  event.preventDefault();
  document.querySelector('[data-conflict-notice]')?.remove();
  if (target.dataset.group) showGroup(target.dataset.group);
  target.scrollIntoView({block:'center'});
  if (id === 'image-rules') target.querySelector('textarea')?.focus();
});
document.querySelectorAll('[data-rule-editor]').forEach(form => form.addEventListener('submit', () => {
  if (form.dataset.busy) return;
  form.dataset.busy='true'; form.setAttribute('aria-busy','true');
  const button = form.querySelector('button');
  // Preserve the successful action field when disabling the submit button.
  const action = document.createElement('input'); action.type='hidden'; action.name='action'; action.value='rule_preview'; form.append(action);
  button.disabled=true; button.textContent='整理中…';
}));
