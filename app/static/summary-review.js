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
    status.textContent = next.textContent;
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
