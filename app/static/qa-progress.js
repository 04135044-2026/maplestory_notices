/* Poll serially; only a terminal state reloads the answer page. */
(() => {
  "use strict";
  const root = document.getElementById("qa-progress");
  if (!root) return;
  const labels = {
    queued: "排隊中",
    searching: "搜尋官方公告中…",
    thinking: "思考中（通常約 10～30 秒）",
  };
  let stopped = false;
  const live = root.querySelector("[data-progress-live]");
  function announce(text) {
    if (live.textContent !== text) live.textContent = text;
  }
  async function poll() {
    if (stopped) return;
    try {
      const response = await fetch(root.dataset.statusUrl, {
        credentials: "same-origin", cache: "no-store", headers: {Accept: "application/json"},
      });
      if (response.status === 404) {
        stopped = true;
        announce("問題已不存在，請返回問答頁。");
        return;
      }
      if (!response.ok) throw new Error("Status unavailable");
      const state = await response.json();
      if (state.status === "done" || state.status === "failed") {
        stopped = true;
        window.location.reload();
        return;
      }
      if (!Object.hasOwn(labels, state.step) || !Number.isInteger(state.queue_position) || state.queue_position < 0) {
        throw new Error("Invalid status");
      }
      root.querySelector("[data-queue]").textContent = `✓ 已排入（前面還有 ${state.queue_position} 題）`;
      for (const node of root.querySelectorAll("[data-step]")) {
        if (node.dataset.step === state.step) node.setAttribute("aria-current", "step");
        else node.removeAttribute("aria-current");
      }
      announce(labels[state.step]);
    } catch {
      announce("暫時無法取得進度，正在重新連線…");
    }
    if (!stopped) window.setTimeout(poll, 2000);
  }
  window.setTimeout(poll, 2000);
})();
