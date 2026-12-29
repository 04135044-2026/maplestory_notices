const status = document.querySelector('[data-summary-status]');
let interacted = false;
['input', 'click', 'toggle', 'scroll'].forEach(event => document.addEventListener(event, () => { interacted = true; }, {capture: true, passive: true}));
async function refreshProgress() {
  try {
    const response = await fetch(location.href, {cache: 'no-store'});
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const next = page.querySelector('[data-summary-status]');
    if (!next) return;
    status.replaceChildren(...next.childNodes);
    status.dataset.summaryStatus = next.dataset.summaryStatus;
    if (['queued', 'running'].includes(next.dataset.summaryStatus)) {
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
if (['queued', 'running'].includes(status?.dataset.summaryStatus)) setTimeout(refreshProgress, 3000);
const boxes = [...document.querySelectorAll('input[name=draft]')];
const count = document.querySelector('#apply-count');
function update() { if (count) count.textContent = `套用勾選的 ${boxes.filter(b => b.checked).length} 個`; }
boxes.forEach(box => box.addEventListener('change', update));
update();

const cards = [...document.querySelectorAll('.summary-card')];
function alignEvidence(target, panel) {
  const header = target.closest('.summary-card').querySelector('summary');
  const top = Math.max(panel.getBoundingClientRect().top, header.getBoundingClientRect().bottom);
  panel.scrollTop += target.getBoundingClientRect().top - top;
}
function startEvidence(card) {
  if (!card.open || card.dataset.evidenceStarted) return;
  const target = document.getElementById(card.dataset.startSource);
  const panel = card.querySelector('.summary-evidence');
  if (target && panel) alignEvidence(target, panel);
  card.dataset.evidenceStarted = 'true';
}
cards.forEach(card => {
  startEvidence(card);
  card.addEventListener('toggle', () => startEvidence(card));
});
document.addEventListener('click', event => {
  const link = event.target.closest('a[href^="#"]');
  if (!link) return;
  const target = document.getElementById(link.getAttribute('href').slice(1));
  if (!target) return;
  if (target.matches('.summary-card')) {
    event.preventDefault();
    target.open = true;
    startEvidence(target);
    target.scrollIntoView({block: 'start'});
  } else if (target.matches('.summary-original')) {
    event.preventDefault();
    const panel = target.closest('.summary-evidence');
    panel.querySelectorAll('.is-cited').forEach(node => node.classList.remove('is-cited'));
    target.classList.add('is-cited');
    target.focus({preventScroll: true});
    alignEvidence(target, panel);
  }
});
