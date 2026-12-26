# 新楓之谷公告懶人包

[![CI](https://github.com/04135044-2026/maplestory_notices/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/04135044-2026/maplestory_notices/actions/workflows/ci.yml?query=branch%3Amain)

A local-first tool for browsing Taiwan MapleStory events and finding reward acquisition methods, built with FastAPI, Jinja2, SQLAlchemy, Alembic, and PostgreSQL.
Baseline evaluation and core migration are complete, along with retrieval and player Q&A evaluations.
The Python version includes live player Q&A, model-call statistics, website and command-line summary generation, Discord notice alerts, and Windows logon startup.
The original Node.js application remains available for reference.
Reward-table normalization and classification are complete; image recognition and remaining presentation work are planned. Read-only MCP tools are complete; users configure their preferred assistant to connect.

Python 改寫已完成第 0 階段（建立基準）與第 1 階段（核心搬遷）；第 2 階段已完成檢索與玩家問答評估，網站問答、模型呼叫統計、摘要產生指令、官網新公告 Discord 通知及 Windows 登入後自動啟動均已啟用。目前日常使用 Python 版，在本機查閱台灣《新楓之谷》活動、搜尋獎勵取得方法及核對官方來源；獎勵表正規化與分類、Docker 與 CI 已完成；圖片辨識與其餘作品展示內容仍待完成；唯讀 MCP 工具已完成，是否接上助理由使用者自行設定。Node 版停止更新，保留於 `legacy/` 與標籤 `v1-node`，作為對照與重現舊資料用。

## Python 版：已完成的功能

- **活動總覽**：依公告分組，顯示狀態、期限、方法子項及近期已結束項目。
- **活動日曆**：`/calendar` 顯示開始、截止、領獎截止及星期天楓之谷逐日優惠；提供公告與關注篩選，可分享月份、日期及展開狀態。
- **名稱搜尋**：搜尋活動、方法、獎勵與常見別名；單獨篩選狀態時，活動不符合但方法符合會列出方法卡片。
- **網站玩家問答**：預設只找進行中與仍可領獎的活動，可擴大搜尋範圍；回答依活動分卡、附官方表格清單，提問紀錄支援關鍵字、日期與狀態篩選。
- **術語與類別詞管理**：維護者可新增、修改、停用與啟用術語和類別詞，下一次搜尋與問答檢索立即生效。
- **活動筆記與圖片**：顯示既有整理事實、期間、資格、引用原文及已選用圖片，保留資料缺漏與來源精度。
- **個人修正與管理筆記**：保存修改、確認、移除及還原紀錄，來源改變時提示重新核對。
- **關注與唯讀模式**：關注活動或獎勵，保留來源更新提示；唯讀模式隱藏個人關注資訊並拒絕網站寫入。
- **公告探索與單篇匯入**：檢查官方公告、保存來源快照、背景處理整個佇列、重試與追蹤相關異動。
- **導覽列候選公告**：離線讀取仍有效活動專頁的導覽列，找出尚未保存的 EventAD 公告；可略過／取消略過，或勾選排入既有佇列。
- **官網新公告通知（Discord）**：定期檢查官網新公告，依分類與去重規則送出通知；首次檢查只建立基準，檢查僅在網站執行時進行。
- **模型呼叫統計**：保存逐次嘗試的用量、耗時與成敗；維護者可按期間查看統計與最近失敗，不保存提示詞、原文或回答全文。
- **人工拆分**：指定活動、方法與共用條件，保留版本紀錄、還原及來源更新後的核對提示。
- **規則拆分 v2**：新公告依橫線、標題與段落日期分組；既有公告保留版本，無使用者資料的 v1 公告可由維護指令明確升級，人工拆分可繼續調整。
- **摘要產生與套用指令**：v2 方法可逐筆產生、續跑並保存完整引用；審查後明確套用，筆記頁顯示摘要與官方表格。
- **Node 備份匯入**：保留相容 ID、既有整理內容、圖片與可恢復的使用者資料，重複匯入不產生重複資料。
- **Windows 登入後自動啟動**：目前使用者登入後背景啟動網站，定時觸發提供意外結束恢復；重開機登入及實際恢復驗收均已通過。

### 工程重點

- AI 評估使用 SHA-256 鎖定的 **63 題**凍結集（**38 題檢索、25 題回答**，含陷阱題），固定時間的 Node 既有混合檢索基準為方法 **Recall@5 18.287%、MRR 0.25**，問答來源 ID 正確率（micro）為 **50%**、不可回答陷阱題正確拒答 **4／4**（檢索與回答各 **2／2**）。後續診斷發現固定距離門檻 **0.45** 下 vector-all 有 **27／38 題**回傳零筆；第 2 階段已完成門檻實測，結果見 [評估結果](docs/guide/evaluation.md)。
- 最近一次完整 Python 回歸為 **2224 passed**；測試涵蓋離線匯入、問答、模型紀錄、防護與資料庫整合。
- 檢索與問答評估採用 pgvector 自有向量表、sentence-transformers、Ollama，以及 LangChain 的 Embeddings、結構化輸出（Pydantic）、Retriever 與 `with_fallbacks`。Gemini 透過 `langchain-google-genai` 呼叫，Codex 則作為開發用對照組。
- 個人修正、人工拆分與規則選擇以新增版本保留歷史，拆分及規則版本另有資料庫 trigger 拒絕更新與刪除，來源匯入不覆寫使用者版本。

- 規則初版以 **25 篇**固定來源試算，舊規則可拆的 **15 篇**活動數不退步、原本不可拆的 **10／10 篇**可拆，其中有 Node 整理對照的活動名稱一對一比對為 **40／44（召回率 90.91%、F1 89.89%）**，名稱比對包含部分相符，這些數值不代表內容正確率。
- AI 代理分工由 Codex 實作程式與測試、Claude 規劃與審查，維護者決定重要設計並驗收成果。

## 後續計畫

- **第 2 階段**：已完成，涵蓋檢索／問答評估、網站問答、摘要、統計、通知、術語管理與登入自動啟動。獎勵表正規化與分類已完成；只有圖片的箱子內容屬於圖片辨識，之後再規劃。
- **第 3 階段**：唯讀 MCP 工具已完成，活動日曆已完成；後續包括外觀主題與官方圖片辨識；每日自動公告檢查與匯入已提供（預設關閉）；不包含已完成的 Windows 登入啟動排程。
- **第 4 階段**：Docker 與 CI 已完成；後續規劃架構圖、README 結構整理與展示內容等作品包裝，尚未公開部署。


## 安裝與設定

詳見 [安裝與設定](docs/guide/installation.md)。

## 功能操作

詳見 [功能操作](docs/guide/features.md)。

## 維護與部署

詳見 [維護與部署](docs/guide/maintenance.md)。

## 評估結果

詳見 [評估結果](docs/guide/evaluation.md)。

## Node 舊版

詳見 [Node 舊版](docs/guide/node.md)。

## MCP 設定

詳見 [MCP 設定](docs/guide/mcp.md)。

備份入口：請見 [備份與還原](docs/guide/maintenance.md#備份與還原)，內含 `pg_dump`／`pg_restore` 指令與停止網站的警告。

## 著作權與公開範圍

官方公告文字、圖片與截圖的著作權屬原權利人，僅供本機查閱與來源核對，不部署含官方圖文的公開站；本機資料快照與憑證不公開。
