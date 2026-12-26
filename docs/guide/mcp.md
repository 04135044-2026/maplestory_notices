# MCP 設定

適合要讓 AI 助理唯讀查詢本機活動資料的使用者。

[回 README](../../README.md)

## 讓 AI 助理唯讀查詢活動（MCP）

MCP 提供搜尋活動、讀取活動與方法、近期參加及領獎期限、維護紀錄、摘要草稿對照五個工具。它使用本機已保存的資料；交給助理的活動資料、摘要及原文片段會送到該助理使用的模型供應商，請先確認你接受其資料處理方式。官方原文是資料來源；資料沒有載明的內容仍需人工確認。維護紀錄不能用來保證背景程序正常運作。草稿只供對照，套用仍由維護者在網站操作。

是否接上助理由使用者自行設定。要使用時，先確保 PostgreSQL 已啟動、專案環境已安裝依賴，且專案的 `.env` 已設定 `MAPLE_PY_DATABASE_URL` 指向 `maple_py`。MCP 連線由 PostgreSQL 強制唯讀，不需啟動新的網站。

啟動指令：

```text
uv run --no-sync --directory <專案資料夾> python -m app.mcp_server
```

請保留 `--no-sync`，避免啟動時同步依賴而移除網站使用的選用套件。

Claude 桌面版可在 MCP 設定的 `mcpServers` 中加入以下內容；請將 `<專案資料夾>` 換成絕對路徑（Windows JSON 路徑的反斜線需寫成 `\\`）：

```json
{
  "mcpServers": {
    "maple": {
      "command": "uv",
      "args": ["run", "--no-sync", "--directory", "<專案資料夾>", "python", "-m", "app.mcp_server"]
    }
  }
}
```

Claude Code 可手動新增本機 stdio 伺服器：

```text
claude mcp add --transport stdio maple -- uv run --no-sync --directory <專案資料夾> python -m app.mcp_server
```

設定後重新開啟助理，確認出現五個工具。可詢問「列出未結束活動的資格」或「近期有哪些參加與領獎期限」。規劃問題先列出活動，再讀取相關活動；搜尋請用短關鍵字，查不到時換詞。活動內容太長時，使用回傳的方法 ID 查詢完整內容。

若找不到工具，檢查助理的 MCP 錯誤紀錄、`uv` 是否在 PATH、專案絕對路徑是否正確；若工具回報無法讀取，檢查 PostgreSQL 與專案資料庫設定。請勿把連線字串、金鑰或完整公告貼進助理設定與公開錯誤回報。
