---
Status: accepted
Date: 2026-11-23
---

# 由 Node.js 全面改寫為 Python

專案原以 Node.js 24 手寫完成（原生 HTTP、伺服器產生 HTML、手寫模型串接與向量檢索）。LangChain、Hugging Face、MCP 等 AI 應用生態系都以 Python 為主，因此決定在使用功能不變的前提下全面改寫為 Python，並分階段進行：先搬遷 AI 與資料層，網站畫面最後搬。

## Considered Options

- **維持 Node.js 只做補強**：工作量最小，但主要 AI 函式庫的 Python 版本較成熟。
- **雙語架構（Node 網站＋Python AI 服務）**：看似省工，但兩種語言加上服務間通訊會提高維護成本，且難以說明拆分的理由。
- **全面改寫為 Python（採用）**。

## Consequences

- 技術選擇：FastAPI＋Jinja2（維持伺服器產生 HTML，並先建立 JSON API 供 MCP 與未來前端共用）；只保留 PostgreSQL＋pgvector，以 SQLAlchemy＋Alembic 管理結構，移除本機 JSON 儲存；LangChain 用於模型供應商抽象、結構化輸出及 PGVector 檢索，暫不採用 LangGraph；向量改用 Hugging Face 小型開源模型於本機執行；生成以雲端 API 為主，具備重試、退避及備援模型鏈。
- 自訂的安全邏輯（來源 ID 驗證、提示注入防護）保留，不交由框架處理。
- 「訂閱 Codex」供應商保留為開發用，改寫為自訂 LangChain ChatModel，預設不啟用。
- 每項技術替換都須以評估集（Recall@5、MRR、來源 ID 正確率）與改寫前的 Node 基準比較，數據不佳可退回。
- Node 版本打上 `v1-node` 標籤並移至 `legacy/` 作為對照，Python 版達到功能對等後刪除。既有 Node 測試轉為 pytest，作為功能對等的驗收標準。
- 硬體限制（8 GB RAM）：不在本機執行大型生成模型；開發使用原生 PostgreSQL，Docker 僅提供給他人一鍵啟動及 CI 使用。
