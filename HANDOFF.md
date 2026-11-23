# 專案交接與接手指南

盤點日期：2026-11-23（台北時間）。此文件依工作目錄、既有文件及本次測試整理；未經實機確認的事項均列為待確認。建議交付時更新日期與版本。

## 先讀這裡

這是供個人查閱台灣《新楓之谷》官方活動公告的本機網站。主要流程是匯入官方公告、查看活動及獎勵取得方法、核對原文，再使用日曆或關注功能。可選用 AI 整理及問答。操作與安裝細節以 [README](README.md) 為起點；產品需求與實際行為可能因後續開發而不同，修改前應對照程式及測試。

本次盤點時 Git 分支為 `main`，HEAD 為 `f7637d0`，與本機記錄的 `origin/main` 一致；未重新連線遠端確認。程式及 README 已受版本控制；工作目錄另有未追蹤的展示影片、字幕、旁白與錄製腳本。此段保留初次盤點的歷史背景；工單 10 已將評估工具及交接文件提交，並把 Node 程式、測試、腳本、套件檔及本機依賴移至 `legacy/`。純 Node 版本以 `v1-node` 標籤保存。

**最重要：僅交付 Git 儲存庫並不完整。** `.gitignore` 排除了本機規格、工單、領域文件、資料及設定。交接時須依下方清單另行提供適當內容，並確認接手者實際取得。

## 現有功能與架構

- Node.js 24、原生 HTTP 與伺服器產生的 HTML/CSS；`legacy/src/start.mjs` 為入口，`legacy/src/site.mjs` 負責網站。依賴為 Cheerio 和 `pg`，測試使用 Node 內建測試工具。
- 公告擷取與追蹤見 `discovery.mjs`、`notice.mjs`、`tracking.mjs`、`schedule.mjs`；拆分與期限見 `segmentation.mjs`、`event-layout.mjs`、`periods.mjs`。原文與人工核對見 `original-source.mjs`、`manual-edits.mjs`。
- 活動與搜尋見 `catalog.mjs`、`search.mjs`、`semantic-search.mjs`；模型與回答見 `model-providers.mjs`、`notice-analysis.mjs`、`player-assist.mjs`、`answer-evidence.mjs`；日曆與備份見 `calendar.mjs`、`backup.mjs`。
- 可使用本機 JSON 或 PostgreSQL 儲存；語意搜尋另需 PostgreSQL、pgvector、本機 Ollama 與向量模型。生成模型可在網站設定 Gemini、Codex CLI 或 Ollama。已保存原文可離線查閱；AI 輸出及無法辨識的內容仍需核對官方來源。

## 接手第一天

1. 取得程式、下列被忽略的規格／工單與必要的資料備份；確認交付的版本及備份日期。不要直接把既有正式資料當作測試資料。
2. 安裝 Node.js 24，在專案根目錄執行 `npm ci --prefix legacy`，再執行 `node --env-file-if-exists=.env legacy/src/start.mjs`；預設網址 `http://127.0.0.1:3181`。空白環境不會自帶既有公告。
3. 執行 `node --test legacy/test/*.test.mjs`，記錄結果。先以隔離環境匯入一篇官方公告，核對來源、活動筆記、搜尋及日期；需要時再設定模型。參考 README 的完整操作及回歸測試說明。
4. 若須接續既有資料，先在隔離站還原網站 JSON 備份，核對原文、筆記、圖片、人工修正及關注；確認後再規劃切換。不要在未知狀態下覆蓋現有資料。
5. 與原負責人確認下節的待確認事項，將確認結果和下一步寫回工單或此文件。

## 文件與交付清單

| 內容 | 位置與交付方式 |
| --- | --- |
| 原始碼、測試、使用說明 | Git 受控的 `legacy/src/`、`legacy/test/`、`README.md`、`legacy/package-lock.json`、`.env.example`、`legacy/scripts/`；確認交接文件也包含在交付版本中。 |
| 產品需求及用語 | 根目錄 `SPEC.md`、`GLOSSARY.md`：目前被 Git 忽略，需另行提供；`SPEC.md` 含歷史規劃，不能單憑文字認定已實作。 |
| 工單與協作規範 | `.scratch/`、`AGENTS.md`、`docs/agents/`：目前被 Git 忽略。依 `docs/agents/issue-tracker.md` 使用本機 Markdown 工單；交付前檢查 `.scratch/` 內容，僅傳必要文件。 |
| 拆分與歷史驗收 | `docs/notice-splitting-rules.md`、`docs/batch-3-acceptance.md`：被 Git 忽略。後者是歷史驗收文件，畫面名稱或功能描述可能已過時。 |
| 既有網站資料 | 從網站「備份與還原」下載 JSON，安全交付並在隔離環境測試還原。`data/` 被忽略，PostgreSQL 資料也不包含在 Git 中；確認實際資料來源、備份時間與完整性。 |
| 環境與存取 | `.env` 被忽略且可能包含敏感設定，不直接放進文件或儲存庫；以安全管道交接必要連線資訊，接手者另行設定金鑰／登入。參考 `.env.example` 與 README。 |
| 展示素材 | 根目錄展示影片、字幕、旁白與腳本目前未追蹤；需要時另行交付。README 已有示範影片連結。 |

不要將 `legacy/node_modules/` 作為必要交付物；依 lockfile 執行 `npm ci --prefix legacy`。`.scratch/` 可能包含非工單的暫存內容，先篩選再交付。切勿在交接文件中填寫密碼或 API 金鑰。

## 啟動、資料與維運注意

- `legacy/scripts/start-native.ps1` 是既有 Windows 環境專用設定：連線 `127.0.0.1:5433/maple_native`、帳號 `maple_app`、資料集 `maple-trial-01`，網站埠 `3211`，並停用排程。接手環境不一定相同，先確認再使用；README 有建置及移轉流程。
- 排程只在程式運行且電腦清醒時執行；PostgreSQL 模式預設停用，明確設定 `MAPLE_ENABLE_SCHEDULE=1` 才啟用。接手前確認是否應啟用，避免重複更新。
- 備份包含網站資料與模型途徑，但不應視為包含可在新環境使用的憑證。切換前暫停舊站寫入、取得最後備份，依 README 在試用站驗證，並保留還原途徑。
- 未知公告版型、圖片文字、歸屬及不明確期限需要人工核對；不要把未知當成不存在，也不要將 AI 摘要視為官方事實。公告版型變動可能需要更新拆分規則與測試。

## 測試與驗收現況

工單 10 搬家後於 2026-11-23 使用 Node `v24.21.0` 執行 `node --test legacy/test/*.test.mjs`：34 通過、0 失敗、2 略過，與工單 01 基準一致；兩項資料庫整合測試在這輪未設定連線，保持略過。Node 與 Python 的 eval 測試各 9 項全數通過。另用 `maple_test` 隔離 namespace 還原 08 快照，驗證首頁、活動清單及單一活動頁均回傳 HTTP 200，並清理測試 namespace；正式網站由維護者自行開啟確認。以下保留初次盤點的受限環境紀錄。

初次盤點於 2026-11-23 使用 Node `v24.21.0` 執行當時的 `node --test`：共 36 項，16 通過、18 失敗、2 跳過。18 項失敗均為測試連線 `127.0.0.1` 時出現 `EACCES`；本次執行環境限制本機連線，因此無法據此判斷網站功能已通過或程式有缺陷。兩項 PostgreSQL／語意搜尋整合測試跳過，未驗證實際資料庫與 Ollama。請在允許本機連線的環境重跑完整測試，並另依 README 驗證資料庫、模型及真實公告流程。

## 待接手者確認與後續工作

- 確認目前實際使用的站台、資料庫／資料集、資料位置、排程設定、最新備份及還原演練結果；本次未連線檢查現有資料或正式環境。
- 確認由誰維護、交接截止日、優先功能、已知使用問題、上線狀態與驗收負責人；這些資訊無法僅憑程式碼確定。
- 盤點 `.scratch/` 工單並與現行程式、Git 紀錄及負責人核對後更新狀態。例如 `notice-agent-rag/issues/19-release-verification.md` 仍標 `ready-for-agent` 且驗收項未勾選，但 README 已記錄切換流程；無法只由工單狀態判定是否完成。其他同樣標記的工單也可能過時。
- 確認真實公告與各模型的驗收紀錄、資料庫移轉及回復演練是否完成；缺少證據的項目應保留待確認，不應宣稱已驗收。
- 決定如何長期保存被 Git 忽略的規格及工單，並指定維護方式；交接完成前，確認接手者能讀取這些文件及必要備份。
