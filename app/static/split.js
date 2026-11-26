"use strict";
(() => {
  const form = document.getElementById("split-editor");
  if (!form) return;
  const methods = JSON.parse(document.getElementById("split-data").textContent);
  const checks = [...document.querySelectorAll('input[form="split-editor"][type="checkbox"]')];
  const blocks = document.getElementById("split-blocks");
  let highlighted;
  let highlightTimer;
  const showSelection = () => {
    if (highlightTimer !== undefined) clearTimeout(highlightTimer);
    if (highlighted) highlighted.classList.remove("split-highlight");
    highlighted = undefined;
    const first = checks.find(c => c.checked && c.name === "own")
      ?? checks.find(c => c.checked && c.name === "shared");
    if (!first) return;
    const block = document.getElementById(first.value);
    if (window.matchMedia("(max-width: 900px)").matches) {
      block.scrollIntoView({behavior: "smooth", block: "start"});
    } else {
      blocks.scrollTo({
        top: blocks.scrollTop + block.getBoundingClientRect().top - blocks.getBoundingClientRect().top,
        behavior: "smooth",
      });
    }
    highlighted = block;
    block.classList.add("split-highlight");
    highlightTimer = setTimeout(() => {
      block.classList.remove("split-highlight");
      highlighted = undefined;
    }, 1000);
  };
  const count = () => {
    const total = name => checks.filter(c => c.name === name && c.checked).length;
    document.getElementById("selection-count").textContent = `已勾選 ${total("own")} 個方法內容、${total("shared")} 個共用條件`;
  };
  for (const check of checks) check.addEventListener("change", count);
  document.querySelectorAll(".split-edit").forEach(link => {
    link.addEventListener("click", event => {
      const method = methods.find(m => m.id === link.dataset.method);
      if (!method) return;
      event.preventDefault();
      form.elements.target.value = method.id;
      form.elements.parent.value = method.parent;
      form.elements.method.value = method.title;
      form.elements.title.value = "";
      checks.forEach(c => { c.checked = (method[c.name] ?? []).includes(c.value); });
      document.getElementById("editing-label").textContent = `正在編輯：${method.title}`;
      for (const [id, text] of [
        ["summary-warning", method.summary_warning],
        ["shared-only-warning", method.shared_only_warning],
      ]) {
        const hint = document.getElementById(id);
        hint.textContent = text ?? "";
        hint.hidden = !text;
      }
      const warning = document.getElementById("unmapped-warning");
      const missing = method.unmapped ?? [];
      warning.hidden = missing.length === 0;
      const list = warning.querySelector("ul");
      list.replaceChildren(...missing.map(text => {
        const item = document.createElement("li");
        item.textContent = text;
        return item;
      }));
      count();
      form.elements.method.focus({preventScroll: true});
      showSelection();
    });
  });
  document.getElementById("clear-selections").addEventListener("click", event => {
    event.preventDefault();
    checks.forEach(c => { c.checked = false; });
    count();
  });
  count();
})();
