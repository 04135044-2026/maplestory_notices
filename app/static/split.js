"use strict";
(() => {
  const form = document.getElementById("split-editor");
  if (!form) return;
  const methods = JSON.parse(document.getElementById("split-data").textContent);
  const checks = [...document.querySelectorAll('input[form="split-editor"][type="checkbox"]')];
  const blocks = document.getElementById("split-blocks");
  let clearHighlight = () => {};
  const showSelection = () => {
    clearHighlight();
    const first = checks.find(c => c.checked && c.name === "own")
      ?? checks.find(c => c.checked && c.name === "shared");
    if (!first) return;
    const block = document.getElementById(first.value);
    const narrow = window.matchMedia("(max-width: 900px)").matches;
    const scrollTarget = narrow ? document : blocks;
    const nativeEnd = "onscrollend" in scrollTarget;
    const position = () => narrow
      ? `${window.scrollX},${window.scrollY}`
      : `${blocks.scrollLeft},${blocks.scrollTop}`;
    let lastPosition = position();
    let active = true;
    let quietTimer;
    let removalTimer;
    const cancelRemoval = () => {
      clearTimeout(removalTimer);
      removalTimer = undefined;
    };
    const finish = () => {
      if (!active) return;
      active = false;
      clearTimeout(quietTimer);
      cancelRemoval();
      scrollTarget.removeEventListener("scroll", onScroll);
      if (nativeEnd) scrollTarget.removeEventListener("scrollend", onScrollEnd);
      block.classList.remove("split-highlight");
    };
    const onScrollEnd = () => {
      if (!active) return;
      lastPosition = position();
      cancelRemoval();
      removalTimer = setTimeout(finish, 1000);
    };
    const checkPosition = () => {
      if (!active) return;
      const current = position();
      if (current !== lastPosition) {
        lastPosition = current;
        cancelRemoval();
      } else if (removalTimer === undefined) {
        removalTimer = setTimeout(finish, 1000);
      }
      quietTimer = setTimeout(checkPosition, 150);
    };
    const onScroll = () => {
      if (!active) return;
      lastPosition = position();
      cancelRemoval();
      clearTimeout(quietTimer);
      quietTimer = setTimeout(checkPosition, 150);
    };
    clearHighlight = finish;
    block.classList.add("split-highlight");
    scrollTarget.addEventListener("scroll", onScroll, {passive: true});
    if (nativeEnd) scrollTarget.addEventListener("scrollend", onScrollEnd);
    // Poll even with native support: an already visible target may emit no events.
    quietTimer = setTimeout(checkPosition, 150);
    if (narrow) {
      block.scrollIntoView({behavior: "smooth", block: "start"});
    } else {
      blocks.scrollTo({
        top: blocks.scrollTop + block.getBoundingClientRect().top - blocks.getBoundingClientRect().top,
        behavior: "smooth",
      });
    }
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
