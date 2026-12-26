# 新楓之谷公告懶人包

[![CI](https://github.com/04135044-2026/maplestory_notices/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/04135044-2026/maplestory_notices/actions/workflows/ci.yml?query=branch%3Amain)

把台灣《新楓之谷》官方公告整理成可搜尋的活動、期限與獎勵，並用附官方原文引用的 AI 問答回答玩家問題。在自己的電腦上執行。

A local-first site that turns Taiwan MapleStory notices into searchable events, deadlines and rewards, with retrieval-based Q&A that cites the official text. Built with FastAPI, PostgreSQL + pgvector and LangChain, and measured against the original Node.js version.

![首頁依公告整理活動，顯示活動期限、狀態與獎勵搜尋入口](docs/guide/images/home.png)

## 成果

以固定快照與題庫比較改寫前的 Node 版及 Python 版：

| 項目 | Node 版 → Python 版 | 題數 |
| --- | --- | --- |
| 找到正確取得方法（Recall@5） | 18.3% → **67.4%** | 36 題可回答題 |
| 引用來源正確率（micro，指定活動問答） | 50.0% → **73.9%** | 25 題 |
| 資料沒有答案時拒答（完整流程） | — → **22／22** | 22 題陷阱 |

題目少，沒有獨立驗證集；22 題拒答中有 1 題是部分回答並註明資料不足。引用正確率只核對來源 ID，不代表事實完整或每句都有原文支持。

算法、完整數字與失敗案例見[評估結果](docs/guide/evaluation.md)。

## 架構

```mermaid
flowchart TD
    A[官方公告] --> B[匯入與規則拆分]
    B --> C[PostgreSQL + pgvector]
    C --> D[FastAPI 網站]
    C --> E[玩家問答]
    C --> F[唯讀 MCP]
    D --> G[瀏覽器]
    E --> H[LangChain 檢索與生成]
    H --> I[附原文引用的回答]
    F --> J[使用者的 AI 助理]
```

網站以 Jinja2 產生頁面，SQLAlchemy 與 Alembic 管理資料及結構。問答使用本機 e5-small 區塊檢索，再由 Gemini 讀原文回答；模型呼叫支援重試與備援。

## 工程重點

- **先量測再決定**：三種向量模型、兩種文件切法都用固定題目比較，再選定 e5-small 區塊檢索
- **回答可核對**：模型只能引用實際提供的原文區塊，引用不存在的區塊就判為無效
- **修正保留歷史**：個人修正與人工拆分保留每一版，重新匯入不覆蓋使用者資料
- **持續驗證**：GitHub Actions 執行風格檢查、PostgreSQL 整合測試與 Docker 啟動驗證；最近一次完整本機回歸為 2,224 項通過

規則拆分試算、凍結題庫與評估工具見[評估方法](docs/guide/evaluation.md#評估方法與規則拆分試算)。

## 功能

- **查活動**：名稱與別名搜尋、狀態篩選、活動頁對照官方原文
- **看期限**：日曆顯示開始、截止、領獎截止與星期天優惠，支援匯出 .ics
- **問問題**：網站問答附引用；也可透過 MCP 讓 AI 助理唯讀查詢
- **更新資料**：可手動檢查並匯入公告；每天自動匯入和 Discord 新公告通知要自行設定才會啟用
- **整理與修正**：摘要產生與核對、人工拆分、個人修正、一圖懶人包下載

![活動日曆依日期列出活動與期限，支援公告及關注篩選](docs/guide/images/calendar.png)

![玩家問答依活動分卡回答，附官方原文引用供核對](docs/guide/images/answer.png)

詳細操作與維護指令見[功能操作](docs/guide/features.md)。

## 快速開始

先安裝並啟動 Docker Desktop，或 Docker Engine 與 Compose v2。下載本專案後，在專案根目錄執行：

```sh
docker compose up --build -d --wait --wait-timeout 180
```

開啟 http://127.0.0.1:3222 。資料庫與網站會一起啟動；首次建置需要下載依賴，可能花幾分鐘。

首次啟動是空站。到「公告」頁按「檢查官方公告」取得最近 90 天的公告，也可貼上單篇官方公告網址；背景匯入需要等待。

Docker 版可匯入公告、查活動與看日曆，**不含 AI 問答與摘要生成**。完整 AI 環境與 Python 安裝見[安裝與設定](docs/guide/installation.md)。

網站只開放本機；容器範例密碼只適用於本機，不能用來公開部署。8 GB 記憶體電腦建置時可能不足，建議先關閉其他程式。

停止網站並保留資料：

```sh
docker compose down
```

## 說明文件

| 想做什麼 | 文件 |
| --- | --- |
| 安裝、環境設定、Docker | [安裝與設定](docs/guide/installation.md) |
| 匯入、問答、摘要、人工拆分與通知 | [功能操作](docs/guide/features.md) |
| 備份、升級、自動啟動與部署 | [維護與部署](docs/guide/maintenance.md) |
| 備份並還原資料庫 | [備份與還原：pg_dump／pg_restore](docs/guide/maintenance.md#備份與還原) |
| 讓 AI 助理查詢活動 | [MCP 設定](docs/guide/mcp.md) |
| 核對題目、算法、完整數字 | [評估結果](docs/guide/evaluation.md) |
| 重現 Node 舊版 | [Node 舊版](docs/guide/node.md) |

## 開發流程

Codex 實作程式與測試，Claude 規劃與審查，維護者決定重要設計並驗收。設計理由保存在 ADR：

- [為什麼全面改寫為 Python](docs/adr/0001-rewrite-in-python.md)
- [為什麼由不同 AI 代理分工實作與審查](docs/adr/0002-codex-implements-claude-reviews.md)
- [為什麼單人本機使用，且修正保留每一版](docs/adr/0003-single-user-writes.md)

## 限制與後續

- 只出現在圖片裡的獎勵目前讀不到，圖片辨識仍待規劃
- 問答可能漏列或引用不完整，請以官方原文為準
- 單人在本機使用，沒有登入，也沒有公開部署
- 官方公告更新後，既有摘要與人工修正可能需要重新核對

## 著作權與字型授權

官方公告文字、圖片與截圖的著作權屬原權利人。本專案不提供官方圖文資料集，也不部署含官方圖文的公開站；本機資料快照與憑證不公開。

一圖懶人包隨附 Noto Sans TC 字型，採 SIL Open Font License 1.1。來源、版本及雜湊見 [SOURCE.md](app/assets/fonts/SOURCE.md)，授權全文見 [OFL.txt](app/assets/fonts/OFL.txt)。
