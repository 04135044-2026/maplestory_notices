"use strict";

(() => {
  const start = document.getElementById("process-all");
  if (!start) return;
  const progress = document.getElementById("batch-progress");
  const status = document.getElementById("batch-status");
  const results = document.getElementById("batch-results");
  const stop = document.getElementById("stop-processing");
  let running = false;
  let stopping = false;
  let leaving = false;
  start.hidden = false;
  window.addEventListener("pagehide", () => {
    leaving = true;
    stopping = true;
  });
  stop.addEventListener("click", () => {
    stopping = true;
    stop.disabled = true;
    status.textContent += "；目前這批完成後停止";
  });
  start.addEventListener("click", async () => {
    if (running) return;
    running = true;
    stopping = false;
    progress.hidden = false;
    // Keep other writes on this page from racing the automatic batches.
    document.querySelectorAll("form button").forEach(button => {
      button.disabled = true;
    });
    const total = Number(start.dataset.total);
    let completed = 0;
    let batch = 0;
    const showProgress = () => {
      status.textContent = `自動處理中… 已完成 ${completed} / ${total} 篇（第 ${batch} 批）`;
    };
    try {
      while (!stopping && !leaving) {
        batch += 1;
        showProgress();
        const response = await fetch("/discover/continue.json", {
          method: "POST",
          credentials: "same-origin",
          headers: { Accept: "application/json" },
          body: new URLSearchParams({ action: "continue" }),
        });
        if (leaving) return;
        if (response.status === 409) {
          window.alert("另一個處理正在進行");
          break;
        }
        if (!response.ok) throw new Error("批次處理未完成，請重新載入後確認進度。");
        const report = await response.json();
        for (const item of report.items) {
          const line = document.createElement("li");
          line.textContent = `第 ${batch} 批 · ${item.title}：${item.result}`;
          results.append(line);
        }
        completed += report.items.length;
        showProgress();
        if (report.remaining === 0) break;
        if (report.items.length === 0) throw new Error("沒有取得批次結果，請重新載入後確認進度。");
      }
    } catch (error) {
      if (!leaving) window.alert(error.message);
    } finally {
      if (!leaving) window.location.reload();
    }
  });
})();
