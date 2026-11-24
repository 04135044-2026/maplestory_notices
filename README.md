# 新楓之谷公告懶人包

在本機查閱台灣《新楓之谷》官方活動公告、搜尋獎勵取得方式，並把重要期限匯出到日曆。網站使用 Node.js 24，將公告 HTML 保存為來源快照；資料可存於本機 JSON 或 PostgreSQL。

Node 版本保留於 `legacy/`，Python 改寫使用根目錄；改寫前的純 Node 版本標記為 `v1-node`。以下指令都從專案根目錄執行，資料仍位於根目錄的 `data/`，環境設定仍使用根目錄的 `.env`。

[觀看專案功能示範影片](https://youtu.be/oyM8pD48SiA)

## Python 版（開發中）

使用 Python 3.12、uv、FastAPI、Jinja2、同步 SQLAlchemy 2.x 與 Alembic。目前提供活動總覽、名稱搜尋、唯讀活動筆記、備份匯入與健康檢查；其他功能仍使用下方的 Node 網站。以下指令從專案根目錄執行；`eval/` 保持自己的 pyproject、lockfile 與虛擬環境。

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

開發資料庫遷移只接受 `maple_py`，不會在網站啟動時自動執行：

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic downgrade base
```

目前遷移包含活動資料模型及搜尋、活動筆記所需的展示資訊。Alembic 另外管理自己的 `alembic_version` 版本紀錄表。依維護者決定，downgrade 保留共用的 `vector` 擴充，避免破壞既有依賴。建立擴充需要資料庫已具備 pgvector 系統元件及對應權限。

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

資料庫測試只允許 `maple_test`，不會借用 `maple_py` 或 `maple_native`；遷移測試使用隨機 `py_test_…` schema 保存 Alembic 版本紀錄，交易結束時回滾清除，保留共用擴充與既有資料表。環境變數與 `.env` 都未設定 `MAPLE_TEST_DATABASE_URL` 時，資料庫測試會略過；未配置測試資料庫時，將 `.env` 的對應欄位留空即可。FastAPI、Uvicorn 與 Alembic 使用同一日誌格式，未處理的請求例外保留原始堆疊，HTTP 回應只提供通用訊息。

### 匯入 Node 備份

匯入工具是純 Python，不需要 Node、Ollama 或生成模型。它接受網站匯出的 `maplestory-notices-backup`／version 1 JSON，先驗證檔名、base64、SHA-256 與快照引用，再於同一交易匯入。活動、獎勵取得方法和引用 ID 保持相容；相同檔案重複匯入不會產生重複資料。`maple_py` 是開發資料庫，請先確認 `.env` 的 `MAPLE_PY_DATABASE_URL`。

```powershell
uv sync --locked
uv run alembic upgrade head
uv run python -m app.import_node data/eval/node-expanded-2026-11-23T09-44-41-593Z.json --database maple_py --report data/eval/python-import-report.json
```

第二版遷移建立公告、不可覆蓋的來源快照、活動及整理版本、官方原文區塊與引用關係、方法、獎勵、期間、整理紀錄／事實、獨立手動修正和圖片資料表。日期保留原文精度；活動狀態由 `app.periods.activity_state(periods, now)` 即時計算，不存入資料表。手動修正透過 `app.corrections.overlay` 疊加，不改寫事實；原文或整理結果變更時會標成待確認。

查詢資料庫中的目前活動或方法狀態，使用 `app.periods.database_state(connection, activity_id, now, method_id=None)`；它會讀取目前整理版本的期間，再依傳入時間計算。`0003_period_source_presence` 新增來源存在資訊，保留「有期間說明但日期無法解析」的差別。舊資料升級後須重新執行原備份的匯入指令；匯入器以處理版本識別舊批次，補齊期間欄位並更新報告，既有資料不重複新增。尚未重匯入的舊期間會明確要求重新匯入，不推定為已結束。

目前版本依匯入順序選擇，沒有依快照時間自動仲裁；匯入未曾處理的舊備份或重播舊版匯入批次，可能把活動切回舊版本。請依時間由舊到新匯入。`catalog_order` 只代表單一備份內的順序，多份備份保留的活動序號可能交錯，序號相同時依活動 ID 排序。重播只會補歷史整理版本缺少的 `page_title`，不覆寫既有標題或 payload 其他欄位。手動修正的 `overlay()` 會在呼叫者交易內寫入待確認標記，呼叫端須自行決定提交或回滾。

`agent-` 活動從備份的官方 HTML 重新取出原文，不能恢復的活動會標成需重新整理，`answer_evidence` 不提供其回答依據。整理事實必須引用同一活動、同一整理版本的原文區塊；缺少供應商、實際模型、時間或輸入版本的歷史整理不會被當成有效事實。拒收原因、資料筆數與需重新整理的活動都會列入 JSON 報告；不會猜測缺失資料。

圖片 URL 與區塊／方法的引用關係會保存；備份已含的圖片位元組依 SHA-256 存在 PostgreSQL `image_assets`，不額外下載或寫入舊站目錄。日曆、關注、排程與外觀設定不套用到 Python 功能，報告會列出備份中可供後續處理的項目及筆數。

第二層報告的 `records` 對日曆匯出、關注與工作計算紀錄數；對排程、模型偏好、來源更新摘要與待處理批次計算設定／摘要物件數，另以 `fields` 記錄物件欄位數。`present` 區分備份缺少檔案與存在但沒有紀錄。

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

匯入測試在 `maple_test` 的隨機 schema 驗證完整 08 快照、凍結題目的 ID 與歸屬、重複匯入、歷史版本與手動修正。一般 CLI 的 `--database` 只接受 `maple_py`、`maple_test`；後者還必須用 `--schema py_test_<32位十六進位UUID>` 指定已遷移的隔離 schema，禁止借用 Node 的 public 資料。工具不建立向量，也不呼叫模型。

### 名稱搜尋

Python 首頁提供活動、獎勵取得方法與獎勵名稱搜尋，支援狀態／獎勵類型篩選、常見別名（例如「285水」、「碎片」、「加速器」）及公告中的獎勵分類。搜尋包含所有狀態，已結束的結果排在最後並列出結束日期；時間不確定時保留原文精度。名稱相符的方法已有獎勵結果時不重複列出方法，不影響其他活動的同字結果。

`GET /api/search?q=椅子&status=進行中&type=外觀與收藏` 與首頁使用同一個 `app.search.search_catalog(connection, query, status, reward_type, now=...)`。查詢上限 500 字；超過回傳 422，不執行查詢。不合法的篩選值視為全部。空查詢、無獎勵類型篩選時只列活動。結果包含種類、活動／方法、獎勵詳細資料、即時計算狀態、參加／領獎期間、來源公告與連結。

獎勵卡片只在目前活動有多個方法時顯示方法名稱，分類優先顯示細分類；API 保留完整欄位並提供 `method_count`。狀態以文字與底色共同呈現；`expiring_soon` 只表示正在參加或仍可領獎的期限在 7 天內，不改變六種狀態、篩選或排序。有時刻的期限按實際時間差計算，只有日期時按台北日期判斷。

升級 `0004_name_search_context` 後，須用相同備份重新匯入；`IMPORT_REVISION=3` 會補齊排序、期間顯示文字、延後發獎與獎勵分類／可能獎勵資訊，不增加重複資料。搜尋只讀資料庫的目前版本，以 4 次 SELECT 讀取所需資料，不讀備份、不寫入手動修正、不呼叫模型或建立向量。歷史整理因缺模型而拒收的兩筆獎勵仍不提供搜尋。

搜尋卡片暫不顯示外觀圖片與關注按鈕。結果連到 `/activities/{活動ID}#{方法ID}` 的活動筆記。Node 唯讀基準可用 `node tests/generate_node_name_search.mjs` 重新產生；pytest 與正式程式不依賴 Node。

### 活動總覽

首頁沒有輸入搜尋文字、也沒有選獎勵類型時，依公告顯示活動總覽；只選狀態也適用。多活動公告顯示群組狀態、數量與截止日，單一活動直接顯示可點的一行。群組依最值得行動的狀態、截止日及目錄順序排列，已結束項目集中收合；選「已結束」篩選時直接展開顯示。

總覽截止日只在 `app.overview` 展示層計算：進行中／尚未開始用參加截止日，仍可領獎／尚未開領用領獎期限並標「領獎至」，已結束取兩者較晚者，時間待確認或缺日期留空，精度照原文。首頁仍只用原來的 4 次 SELECT，不需遷移；`GET /api/search` 的結果、順序及 end_date 不變。有搜尋文字或獎勵類型時維持扁平卡片，整卡可點，保留來源並省略無獨立領獎期限的說明句。

### 唯讀活動筆記

`GET /activities/{活動ID}` 顯示活動狀態、參加資格、期間、補完規則與各方法的接納事實；`GET /api/activities/{活動ID}` 與 HTML 共用 `app.notes.activity_note(connection, activity_id, now=...)`。HTML 依固定類別順序合併相同標籤，期間列作為該組第一條，後接同標籤的事實；每個方法每個標籤只有一個小標題。「待確認」收進「資料缺漏」。每個方法底部可展開「本段官方原文」，引用依來源順序去重，表格保留欄列跨度；頁首的原文另集中一處。沒有接納事實的方法維持「活動摘要尚未完成」與收合的官方原文。方法狀態及即將到期與活動相同時省略標籤，頁首空欄位省略。同標籤下，自動事實完整包含於期間文字且引用同一原文時，省略重複的事實，引用仍保留；個人修正不隱藏。API 的逐條事實與 evidence 保留不變。未解析的期間文字會清理開頭重複的同一日期標籤，筆記及搜尋的期間顯示同步更新，日期解析與狀態不變。相關官方公告直接連到官方網站，返回連結連回首頁。

先升級至 `0006_note_source_references`，再重新匯入同一備份；`IMPORT_REVISION=5` 只補上缺少的筆記展示資訊及事實順序，既有非空 note_context、payload 與事實保持不變。0006 只清除資格／共用資格／補完規則中舊存的複本文字，保留原文 ID 與其他歷史資訊。這些欄位的顯示文字一律取自目前版本的原文區塊，原文不可用時顯示「未載明／待確認」。事實缺少排序資料時會排到最後，依 ID 穩定排序並記錄警告。頁面固定使用 8 次 SELECT，不讀備份、不寫入資料庫。手動修正使用 `compare_corrections()` 在讀取時比對基準，既有 `overlay()` 仍保留寫入待確認標記的行為。狀態底色與「即將到期」規則與名稱搜尋共用。

活動不存在時，HTML 顯示中文 404，API 回傳 JSON 404；首頁過長查詢回傳 HTML 422，未預期錯誤回傳中文 HTML 500。唯讀 Node 玩家頁的雜湊基準可用 `node tests/generate_node_activity_notes.mjs` 重新產生，需在本機有凍結快照與 `.scratch/python-rewrite/` 目錄；pytest 不執行 Node。管理筆記、問答、圖片與關注另行搬遷。

## 第一次使用

1. 安裝 Node.js 24，依下方指令安裝並啟動網站。
2. 若要使用自動分析或 AI 問答，先選「公告管理 → 設定 AI 模型與更新摘要」，設定 Gemini、Codex CLI 或本機 Ollama 並測試。模型可能需要金鑰、登入或額外安裝。
3. 選「公告管理 → 匯入與查找官方公告」，貼上官方版本公告網址。新安裝沒有既有公告或資料，也可以先匯入公告，之後再設定模型。
4. 回首頁用名稱搜尋活動或獎勵，點結果查看取得方式和官方來源；也可使用日曆、關注和備份功能。

匯入版本公告後會排入自動分析；模型未設定或分析失敗時，仍可查看已保存原文，並在公告管理檢查狀態。AI 摘要可能有誤，請以官方原文為準。

## 專案架構與使用技術

```text
瀏覽器
  └─ Node.js HTTP 網站（legacy/src/site.mjs）
      ├─ 官方公告擷取、拆分、活動及日曆（Cheerio）
      ├─ 模型摘要與問答（Gemini / Codex CLI / Ollama）
      ├─ 語意搜尋（Ollama embeddinggemma → PostgreSQL pgvector → 活動筆記與獎勵取得方法）
      └─ 儲存（本機 JSON 或 PostgreSQL；pg 套件）
```

網站以原生 Node.js HTTP 與伺服器產生的 HTML/CSS 建立；測試使用 Node.js 內建測試工具。語意搜尋從已收錄的活動與獎勵找出可參加或仍可領獎的項目。向量預設使用本機 Ollama 的 `embeddinggemma`，可用 `MAPLE_EMBEDDING_MODEL` 指定；生成摘要與回答的模型另外在網站設定。

## 安裝與啟動

```powershell
npm ci --prefix legacy
node --env-file-if-exists=.env legacy/src/start.mjs
```

啟動後開啟終端顯示的網址，預設為 [http://127.0.0.1:3181](http://127.0.0.1:3181)。可用環境變數 `PORT` 指定連接埠。到「公告管理 → 設定 AI 模型與更新摘要」可選 Gemini、已登入的 Codex CLI 或本機 Ollama。填寫模型後，先按「測試所選模型」，成功再按「保存長期預設」。Gemini 金鑰留白會沿用 Windows 本機加密儲存中既有的金鑰。啟動時會移轉舊版金鑰檔及專案 `.env` 裡的 Gemini 金鑰，並從原檔清除該值。Ollama 需在本機執行並已安裝該模型。

第一次使用可從「公告管理 → 匯入與查找官方公告」貼上官方版本公告網址並保存來源。收錄後可搜尋「核心寶石」，點「查看取得方式」，從活動筆記核對資格、步驟、上限和期限。已保存的結果可離線查閱。

## 首頁與活動筆記

- **活動一覽**預設顯示進行中或仍可領獎的主活動。桌面每排兩張卡，手機改為單欄。卡片顯示子活動數量，展開後可點名稱直達活動筆記。
- **近期截止**以主活動名稱顯示。同一主活動下，截止時間和種類相同的子活動合併一列，可展開查看。參加截止、領獎截止、效果到期及已知的補完截止依各自期限顯示。日期採 `MM/DD HH:mm`，僅知日期時顯示 `MM/DD`。
- **全部活動**依主活動分區，包含已結束的活動。首頁可依名稱、狀態、獎勵類型或關注項目查找。搜尋獎勵名稱時，先看官方領獎期間。公告只列活動期間，且沒有另訂開領或延後發放時，活動期間內的結果會標示「依活動期間顯示」。可以搜尋獎勵分類，例如「椅子」也會找到公告明稱為椅子、但名稱不含「椅子」的獎勵。活動名稱與方法名稱搜尋同樣排除不可領取的項目；歷史活動仍可從「查看全部已收錄活動」查閱。
- **外觀**可選跟隨系統、淺色或深色，瀏覽器會記住選擇。日曆色條有清楚的邊線與文字標籤。

公告明列子活動專屬的領獎期間、效果到期或限時補完規則時，會在對應項目標示。像「12/02 維護後」會保留原文和日期，確切時刻維持未知。

## Windows 原生 PostgreSQL 與 pgAdmin

已切換到 Windows 原生資料庫後，在專案資料夾開啟 PowerShell，執行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\legacy\scripts\start-native.ps1
```

輸入 `maple_app` 的 PostgreSQL 密碼，看到 `http://127.0.0.1:3211` 後再開啟網站。腳本使用原生資料庫 `127.0.0.1:5433/maple_native` 和既有的 `maple-trial-01` 資料集。執行原則參數只套用到這次啟動的 PowerShell 程序。要停止網站，在該視窗按 `Ctrl+C`。

1. 使用 [PostgreSQL Windows 安裝程式](https://www.postgresql.org/download/windows/)，選擇 PostgreSQL 18、pgAdmin 4 與命令列工具。將伺服器連接埠設為 `5433`。自行設定管理員密碼，安裝完成後可在 Windows「服務」查看及啟停 PostgreSQL。
2. 依 [pgvector Windows 安裝說明](https://github.com/pgvector/pgvector#windows) 使用 Visual Studio 的 C++ 工具編譯並安裝相同主版本的擴充套件。用 pgAdmin 連線 `127.0.0.1:5433`，建立專案登入角色及由該角色擁有的資料庫。以資料庫管理員在該資料庫執行 `CREATE EXTENSION IF NOT EXISTS vector;`，再用 `SELECT extversion FROM pg_extension WHERE extname = 'vector';` 確認已啟用。
3. 在舊站「備份與還原」下載 JSON 備份。另開 PowerShell，設定 `MAPLE_DATABASE_URL` 指向新資料庫、`MAPLE_DATABASE_NAMESPACE` 為 `maple-trial-01`，並以 `PORT=3212` 啟動試用站。從試用站「備份與還原」上傳 JSON；核對公告原文、活動筆記、關注、人工修正和圖片獎勵。語意搜尋另用一個沒有關鍵字命中的口語句確認 Ollama 和 pgvector 都能回應。
4. 驗收後，暫停舊站的排程、匯入與資料修改，等處理中的工作結束。舊站仍運行時下載最後一份備份，再關閉舊站並把備份還原至試用站。結束試用站，沿用同一組資料庫連線及資料集設定，在 `3211` 啟動網站。確認原資料及語意搜尋可用。
5. 日常可用 pgAdmin 查看資料庫，或在資料庫的右鍵選單選「Backup」。跨環境移轉請使用網站匯出的 JSON。還原時會切換到新的資料版本，可用「下載還原前的備份」取回上一版資料。

PowerShell 可在已設定資料庫連線的同一個視窗中執行以下指令啟動試用站。
連線格式為 `postgresql://使用者:密碼@127.0.0.1:5433/資料庫`，帳密中的特殊字元需做 URL 編碼。將連線資料保存在本機環境設定。

```powershell
$env:PORT = '3212'
$env:MAPLE_DATABASE_NAMESPACE = 'maple-trial-01'
$env:MAPLE_ENABLE_SCHEDULE = '0'
node --env-file-if-exists=.env legacy/src/start.mjs
```

## 回歸測試

```powershell
node --test legacy/test/*.test.mjs
```

測試使用本機 HTTP、替代公告來源、模擬模型回應及固定時間，驗證匯入、活動期間、搜尋、日曆匯出與備份還原等流程。公告快照、整理結果及可取得的模型用量存在本機 `data/`。Git 排除 `data/` 與 `.env`。

## 公告拆分與核對

程式根據正文容器、標題、分隔線、日期及資格判斷活動和子活動的歸屬，並保留原文、表格與圖片的位置。共用條件按適用範圍引用，子活動獨立的日期及資格優先。

在「匯入與查找官方公告」點入已保存的公告，再選「在網站查看官方公告原文」，可依順序查看段落、表格與圖片，或下載完整來源快照。歸屬不明時可在拆分核對頁檢視原文，選擇活動、取得方式及適用段落。頁面若顯示「用 Agent 分析待確認的歸屬」，可取得附原文段落編號的建議，再人工確認並保存。

活動筆記顯示已整理的摘要和選入的官方圖片。要補做摘要，從「管理筆記」展開「摘要整理」，再按「用預設模型整理這個方法」。模型收到指定方法及適用的共用段落，摘要中的來源可回查原文。

## 玩家 Agent 查詢

1. **詢問 Agent**。讀完活動筆記後，可在下方直接提問。送出會使用已設定的 AI 模型，可能產生費用。回答顯示在活動筆記內，點選依據可核對原文或表格。

   長公告會先從這個活動找相關的原文、表格列與已核對圖片文字。關鍵字不足時會用本機向量搜尋補找。向量搜尋暫時不可用時，仍可根據查到的文字回答，缺少依據的條件會標為待確認。
2. **口語搜尋活動與獎勵**。首頁輸入「活動椅子有哪些」後按「語意搜尋」。系統會先篩出目前可取得的椅子，再依查詢排序；點結果可查看活動筆記或取得方法。例行及商城公告不列入。這需要 PostgreSQL、pgvector、本機 Ollama 及向量模型。名稱搜尋結果較少或較多時，也可按「用 Agent 搜尋」查詢已收錄的活動及取得方式。

活動問答與 Agent 搜尋會使用「公告管理 → 設定 AI 模型與更新摘要」設定的生成模型（Gemini、已登入的 Codex CLI 或本機 Ollama）。語意搜尋使用本機 Ollama 向量模型。公告筆記、表格及名稱搜尋可直接查閱。

從活動筆記開啟「管理筆記」，在「官方圖片來源與選圖」可預覽原圖並選入懶人包。官方圖片有文字或數值時，也可手動核對或用 AI 產生辨識稿，再按「核對並加入活動筆記」。「詢問 Agent」可以引用已核對的圖片文字。圖片換版後需重新核對。

## 回溯官方公告

在上方「公告管理」分頁點「匯入與查找官方公告」，再按「檢查官方公告列表」。網站以台北日期回溯最近 90 天，顯示已保存來源、待確認版型及擷取失敗的項目。較舊的官方公告可從同頁貼網址補入。

待確認的版本公告可以先讀原文及表格，再指定活動名稱、取得方法和適用段落。確認後可從首頁搜尋該活動，並在活動筆記手動整理摘要。例行公告和已收錄活動的相關異動會附來源供核對。

「查看追蹤中的公告」列出各來源的追蹤原因，並提供手動重查。「設定每日自動更新」預設台北時間 14:10，程式運行且電腦清醒時會自動更新，恢復後可補查最近一次錯過的排程。PostgreSQL 模式預設停用排程，需設定 `MAPLE_ENABLE_SCHEDULE=1` 才會啟用。「查看處理進度與重試」可繼續待處理來源或單獨重試失敗項目。

## 活動日曆與備份

在「活動日曆」點選日期可查看當日開始、截止、開領、領獎截止、效果到期與補完項目。已辨識的時間點可匯出為 `.ics`，並可另選有官方時刻的每日或每週重置提醒。時刻未知的日期以全天事件匯出。活動日期或提醒規則變更後，網站會提示重新匯出，舊事件可在外部日曆管理。

「備份與還原」可下載本機資料的 JSON 備份，也可選檔後確認還原。還原會校驗檔案，將網站切換到該備份的資料版本，原本資料目錄留存。備份包含已保存的來源、圖片、摘要、人工拆分、個人修正、關注、問題來源、日曆匯出紀錄、排程與模型途徑。請在另一環境重新設定 API 金鑰或登入 Codex。
