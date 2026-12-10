(() => {
  const root = document.getElementById("reward-class-progress");
  if (!root) return;
  // JavaScript polling replaces the no-JavaScript refresh fallback.
  document.querySelector('meta[http-equiv="refresh"]')?.remove();
  const live = root.querySelector("[data-progress-live]");
  async function poll() {
    try {
      const response = await fetch(root.dataset.statusUrl, {credentials:"same-origin", cache:"no-store"});
      if (response.status === 404) { live.textContent = "找不到這次分類，請返回分類頁。"; return; }
      if (!response.ok) throw Error("Progress unavailable");
      const state = await response.json();
      if (state.status === "done" || state.status === "failed") { window.location.reload(); return; }
      if (!["queued","thinking","applying"].includes(state.step) || !Number.isInteger(state.processed)) throw Error("Invalid progress");
      root.querySelector("[data-processed]").textContent = state.processed;
      for (const node of root.querySelectorAll("[data-step]")) {
        if (node.dataset.step === state.step) node.setAttribute("aria-current","step");
        else node.removeAttribute("aria-current");
      }
      live.textContent = state.step === "queued" ? "等待分類" : state.step === "thinking" ? "模型分類中…" : "保存分類中…";
    } catch { live.textContent = "暫時無法取得進度，正在重新連線…"; }
    window.setTimeout(poll, 2000);
  }
  window.setTimeout(poll, 2000);
})();
