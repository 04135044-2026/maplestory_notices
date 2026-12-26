# 安裝與設定

適合第一次安裝 Python 版、設定資料庫或 Docker 的使用者。

[回 README](../../README.md)

## 用 Docker 啟動

先安裝並啟動 Docker Desktop（Windows、macOS），或 Docker Engine 與 Compose v2 外掛（Linux），並下載本專案。在 8 GB 記憶體的 Windows 電腦上，同時開著其他程式時曾實測記憶體不足，建議先關閉其他程式。

在專案根目錄執行，三種系統的指令相同：

```sh
docker compose up --build -d --wait --wait-timeout 180
```

開啟 http://127.0.0.1:3222 。資料庫就緒後先執行遷移，成功後才開站；失敗時指令回報錯誤。首次建置需要下載依賴，可能花幾分鐘。

首次啟動是空站。到「公告」頁按「檢查官方公告」取得最近 90 天的公告，也可貼上單篇官方公告網址。背景處理需要等待，官網連線失敗時可稍後重試。

停止並保留資料：

```sh
docker compose down
```

再次執行啟動指令即可重新開站。資料保存在 `postgres` volume；確定要清除本機 Docker 資料時執行（無法復原）：

```sh
docker compose down -v
```

Docker 版可使用公告匯入、活動查閱與日曆；不含 retrieval、qa 選用套件或模型快取，不能生成 AI 摘要或使用 AI 問答。

網站只開放本機，資料庫不發布連接埠；公開密碼 `local-container-only` 僅供獨立本機容器，不適合公開部署。Compose 可讀 `.env` 的 `MAPLE_DOCKER_PORT` 調整本機埠（預設 3222）；其餘內容不會傳入容器，映像也不包含 `.env`、`data/` 或 `.scratch/`。自動公告檢查預設關閉。

## Python 安裝與使用

使用 Python 3.12、uv、FastAPI、Jinja2、同步 SQLAlchemy 2.x 與 Alembic。以下指令從專案根目錄執行，環境設定使用根目錄的 `.env`；`eval/` 保持自己的 pyproject、lockfile 與虛擬環境，既有本機資料位於 `data/`。

```powershell
uv sync --locked
uv run python -m app
```

Python 預設開啟 `http://127.0.0.1:3221/`，可與 `3211` 的 Node 網站同時運作；以 `MAPLE_PY_PORT` 調整 Python 埠號。首頁透過共用 base 樣板呈現。`GET /api/health` 回報服務及資料庫連線狀態：連線正常為 HTTP 200；未設定連線或無法連線為 HTTP 503，不回傳連線字串或內部錯誤。

在本機 `.env` 設定 `MAPLE_PY_DATABASE_URL` 指向開發用 `maple_py`，測試則使用 `MAPLE_TEST_DATABASE_URL` 指向 `maple_test`；格式與空值範例見 `.env.example`。Python 不讀取 Node 的 `MAPLE_DATABASE_URL` 作為替代連線。設定由環境變數優先覆蓋 `.env`，連線中的密碼須 URL encode，不要提交憑證。範例：

```dotenv
MAPLE_PY_DATABASE_URL=postgresql://maple_app:<URL_ENCODED_PASSWORD>@127.0.0.1:5433/maple_py
MAPLE_TEST_DATABASE_URL=postgresql://maple_app:<URL_ENCODED_PASSWORD>@127.0.0.1:5433/maple_test
MAPLE_PY_PORT=3221
```
