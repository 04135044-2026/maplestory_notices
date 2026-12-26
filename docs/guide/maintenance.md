# 維護與部署

適合備份、升級、設定自動啟動與部署的維護者。

[回 README](../../README.md)

正式資料庫升級前，請先[備份](#備份與還原)，確認備份可讀且可還原，再執行遷移或套用資料變更。

### Windows 自動啟動

固定啟動入口為 `scripts/start_site.py`。它會切到專案根目錄，要求使用本專案 `.venv` 的 Python，設定 `HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1`，檢查 port 3221，並等待 `.env`／環境變數中 PostgreSQL 主機與 port 的 TCP 連線最多 120 秒。確認是本目錄的網站已在執行時正常結束；其他程序佔用或無法查明歸屬時記錄錯誤並以非零狀態結束。資料庫 TCP 逾時也以非零狀態結束，交由排程重試。載入網站前會嘗試讓網站自己的程序退出 Windows 省電限制，成功或失敗均記入網站日誌，失敗仍照常啟動。此入口固定使用 3221；其他埠仍可用[安裝頁的開發啟動指令](installation.md#python-安裝與使用)。



以下命令從主目錄、以目前使用者的普通 PowerShell 執行。安裝不要求管理員權限或 Windows 密碼，不會立即啟動網站；第一個定時觸發從安裝後 5 分鐘開始，登入觸發也會保留。若同名工作已存在，會先顯示原設定後停止，絕不覆蓋。目前已安裝，日常套用使用 Restart，無需再次 Install。

```powershell
# Preview the definition without connecting to or changing Task Scheduler.
powershell -NoProfile -File .\scripts\site-task.ps1 -Action Definition

# Already installed; this command refuses to overwrite an existing task.
powershell -NoProfile -File .\scripts\site-task.ps1 -Action Install

# Inspect state, last exit code, and the installed definition.
powershell -NoProfile -File .\scripts\site-task.ps1 -Action Status

# Stop the scheduled instance and start it again.
powershell -NoProfile -File .\scripts\site-task.ps1 -Action Restart

# Remove only the schedule; keep all files and any running instance.
powershell -NoProfile -File .\scripts\site-task.ps1 -Action Remove
```

工作於目前使用者登入後延遲 30 秒啟動，另外每 5 分鐘重複觸發、無期限；網站意外結束後，下一次定時觸發會再嘗試啟動，不只依賴失敗重試的判定。網站仍在執行時，IgnoreNew 會忽略新觸發，固定入口的 port 檢查也會避免重複。時間觸發不設定 Duration 或 EndBoundary，依 [Microsoft RepetitionPattern.Duration 說明](https://learn.microsoft.com/en-us/windows/win32/taskschd/repetitionpattern-duration) 無期限重複。主機睡眠或未登入期間仍不啟動網站。

排程以 `.venv\Scripts\pythonw.exe` 隱藏執行固定入口；入口使用 `runpy` 在同一個 Python 程序執行 `app` 的 `__main__`，與 `python -m app` 相同，不另外產生背景網站程序。排程持續追蹤前景執行，保留啟動失敗每 1 分鐘重試、最多 3 次的設定；不設執行時間上限，電池供電時仍執行、不因電源切換停止。設定依 [Microsoft Task Scheduler schema](https://learn.microsoft.com/en-us/windows/win32/taskschd/task-scheduler-schema)，註冊使用 [TASK_CREATE](https://learn.microsoft.com/en-us/windows/win32/taskschd/taskfolder-registertask) 防止同名工作被覆蓋。

每日 UTF-8 日誌位於 `logs/site-YYYY-MM-DD.log`，包含啟動檢查、網站 stdout／stderr 與例外；跨日自動分檔。寫入前會遮蔽資料庫網址及密碼、Webhook、API 金鑰等已設定機密；不輸出 `.env` 設定內容，`logs/` 已加入 `.gitignore`。沒有自動刪除日誌。`Status` 的 State 4 代表執行中，LastTaskResult 0 表示上次正常結束；執行中仍應以 HTTP 回應確認可用性。

第一次切換到自動啟動前，須先停止既有手動啟動的網站，否則新工作會判定網站已存在而正常退出，無法接管該手動程序。安裝後首次啟動可使用以下原生命令；也可用同名的 Stop／Start 查看或控制排程：

```powershell
$siteTaskName = 'MapleNotice-' + [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
Start-ScheduledTask -TaskName $siteTaskName
Get-ScheduledTask -TaskName $siteTaskName | Get-ScheduledTaskInfo
# Stop-ScheduledTask -TaskName $siteTaskName
```

**往後工單套用新版本，一律使用 `scripts/site-task.ps1 -Action Restart`（排程停止再啟動），不再為每張工單另寫臨時啟動腳本或另開手動網站程序。** Restart 只對排程啟動的網站有效，無法重啟原本手動啟動的程序。移除排程不會停止正在執行的網站；若也要停止，請在 Remove 前先停止工作。







暫停維護時，請先 `Disable-ScheduledTask -TaskName $siteTaskName`，再 `Stop-ScheduledTask -TaskName $siteTaskName`，避免定時觸發在 5 分鐘內重新啟動。恢復時先 `Enable-ScheduledTask -TaskName $siteTaskName`，再使用 Restart。若要一併移除，可在停用及停止後執行 Remove。實際意外結束恢復與維護者重開機登入驗收均已通過；後續套用沿用本節的固定排程指令。

開發資料庫遷移只接受 `maple_py`，不會在網站啟動時自動執行：

```powershell
uv run alembic upgrade head
uv run alembic current
uv run alembic downgrade base
```

目前遷移包含活動資料模型及搜尋、活動筆記所需的展示資訊。Alembic 另外管理自己的 `alembic_version` 版本紀錄表。依維護者決定，downgrade 保留共用的 `vector` 擴充，避免破壞既有依賴。建立擴充需要資料庫已具備 pgvector 系統元件及對應權限。

```powershell
uv run pytest -n 2 --dist=worksteal --max-worker-restart=0 -q --tb=short -rf --durations=25
uv run ruff check .
uv run ruff format --check .
```

資料庫測試只允許 `maple_test`，不會借用 `maple_py` 或 `maple_native`；遷移測試使用隨機 `py_test_…` schema 保存 Alembic 版本紀錄，交易結束時回滾清除，保留共用擴充與既有資料表。環境變數與 `.env` 都未設定 `MAPLE_TEST_DATABASE_URL` 時，資料庫測試會略過；未配置測試資料庫時，將 `.env` 的對應欄位留空即可。FastAPI、Uvicorn 與 Alembic 使用同一日誌格式，未處理的請求例外保留原始堆疊，HTTP 回應只提供通用訊息。

完整測試使用兩個 worker，`--dist=worksteal` 會在 worker 之間分配尚未執行的測試；加 `--reverse` 可反轉收集順序。每個 worker 各初始化一次 Node 凍結備份與摘要測試資料，保存於 `maple_test` 的隨機私有 schema；初始化交易先提交以釋放鎖，再以 savepoint 回滾測試的資料與結構變更，正常結束時刪除本次共用 schema。需要多連線、提交或獨立驗證 migration 的測試保留原本的私有 schema。測試防護層把 advisory lock 隔離在各次執行的各 worker 內，同一 worker 的連線及子程序仍會競爭相同鎖，正式 app 與鎖鍵不變。Windows 測試子程序固定使用 UTF-8，支援專案中文路徑。同一時間只啟動一個 pytest 任務；`-n 0` 可改用單程序。

需要保存逐筆 phase／fixture 耗時、各 worker 收集清單與 schema 前後清點時，使用下面的 runner；輸出目錄必須尚未存在。`result.json` 記錄退出碼、總耗時與新增／移除的 schema，`summary.json` 彙總跨 worker 耗時（累加值可能大於實際經過時間），`pytest.log` 保留 pytest 摘要，`gw*-events.jsonl` 逐筆保存完整證據。檢查鎖隔離的獨立自檢為 `uv run python -X utf8 tests/check_parallel_infrastructure.py`，不增加 pytest 收集數。

```powershell
$pytestOutput = '.scratch/pytest/' + (Get-Date -Format 'yyyyMMdd-HHmmss')
uv run python -m maintenance.pytest_runner --output $pytestOutput --reverse -n 2 --dist=worksteal --max-worker-restart=0 -q --tb=short -rf --durations=25
```

強制終止後，先核對 `process.json`、逐筆事件與資料庫實際狀態，再決定只補跑哪些項目；已提交的範本可能殘留，不能刪除不明 schema，也不要直接重跑已有成功結果。

pytest 在收集測試前覆寫正式與 Node 資料庫環境變數，並在 SQLAlchemy 連線池及 psycopg 同步／非同步入口拒絕非 `maple_test` 連線。Python 子程序透過 `sitecustomize` 繼承相同防護；即使提供自訂環境也會保留防護，禁止停用啟動防護的旗標。測試 CLI 時須一併替換後處理的持久化路徑，例如摘要產生後的 `auto_import`，不能只替換讀取來源或模型。





### 獨立網站資料夾的部署

`scripts/deploy-site.ps1` 相容 Windows PowerShell 5.1。以下為通過審查後的操作步驟；首次切換排程仍需維護者核准。來源與目標必須是分開的資料夾，提交請使用已核准的完整 40 字元 SHA。

```powershell
# 從開發資料夾執行；先預覽，再建立獨立 clone 與環境。
.\scripts\deploy-site.ps1 -Action Prepare -Commit <approved-sha> -WhatIf
.\scripts\deploy-site.ps1 -Action Prepare -Commit <approved-sha>
```

預設目標是 `$env:USERPROFILE\maple-site`，可用 `-TargetRoot` 指定。Prepare 不複製設定；目標已存在時只驗證提交、乾淨狀態與 Python 環境，不覆蓋；既有目標也必須通過三個網站選用套件的匯入檢查，失敗時回報環境不完整。首次 Prepare 失敗時保留目標供檢查，不自動刪除。維護者核准後，另行複製 `.env` 到目標根目錄並移除 `MAPLE_TEST_DATABASE_URL`，不要將內容貼入終端或記錄。首次切換經維護者核准後執行：移除舊排程、停止舊程序，再從目標安裝排程並啟動。

日常更新先確認目標沒有未提交的修改（設定及環境由 Git 忽略），排程指向該目標，再從開發資料夾執行：

```powershell
.\scripts\deploy-site.ps1 -Action Status
.\scripts\deploy-site.ps1 -Action Deploy -Commit <approved-sha> -WhatIf
.\scripts\deploy-site.ps1 -Action Deploy -Commit <approved-sha>
```

Deploy 只從本機來源取得提交，先比較候選提交的 Alembic head 與資料庫版本；不同即停止，不執行遷移。Prepare、更新與失敗退回都使用 `uv sync --frozen --link-mode copy --extra retrieval --extra qa`，並以目標 Python 驗證三個網站選用套件可匯入。事前檢查通過後，停用排程、停止目標工作並最多等待 15 秒確認 3221 已釋放，才切換檔案與同步套件；随後啟用排程並啟動，最多等待 180 秒確認四個主要端點都回 200。退回也依相同順序，結束時恢復排程啟用；若埠仍被占用就停止切換，不強制結束程序。失敗會退回原提交、重新同步及重啟，仍以非零狀態結束；若顯示 `ROLLBACK FAILED`，依訊息中的目前與原提交檢查環境和排程，不視為已恢復。原生命令輸出會隱藏，避免設定值進入部署記錄。

手動退回時，先用 Status 查出 Previous，再以該 SHA 執行相同的 Deploy 指令；仍會檢查 schema 相容性。改設定只編輯目標資料夾的 `.env`，往後開發資料夾的設定不會同步。設定修改完畢後，從目標執行 `.\scripts\site-task.ps1 -Action Restart`，再檢查四個端點與 Status；設定檔不在 Git 退版範圍內。開發資料夾的 HEAD、分支及未提交檔案不會被部署腳本更動。

### 匯入 Node 備份

匯入工具是純 Python，不需要 Node、Ollama 或生成模型。它接受網站匯出的 `maplestory-notices-backup`／version 1 JSON，先驗證檔名、base64、SHA-256 與快照引用，再於同一交易匯入。活動、獎勵取得方法和引用 ID 保持相容；相同檔案重複匯入不會產生重複資料。`maple_py` 是開發資料庫，請先確認 `.env` 的 `MAPLE_PY_DATABASE_URL`。

```powershell
uv sync --locked
uv run alembic upgrade head
uv run python -m app.import_node data/eval/node-expanded-2026-11-23T09-44-41-593Z.json --database maple_py --report data/eval/python-import-report.json
```

第二版遷移建立公告、不可覆蓋的來源快照、活動及整理版本、官方原文區塊與引用關係、方法、獎勵、期間、整理紀錄／事實、獨立手動修正和圖片資料表。日期保留原文精度；活動狀態由 `app.periods.activity_state(periods, now)` 即時計算，不存入資料表。第九版遷移將舊手動修正搬入 `correction_versions` 並刪除舊表；修正以最新版疊加，不改寫事實，待確認狀態於讀取時逐方法、逐欄位計算。

查詢資料庫中的目前活動或方法狀態，使用 `app.periods.database_state(connection, activity_id, now, method_id=None)`；它會讀取目前整理版本的期間，再依傳入時間計算。`0003_period_source_presence` 新增來源存在資訊，保留「有期間說明但日期無法解析」的差別。舊資料升級後須重新執行原備份的匯入指令；匯入器以處理版本識別舊批次，補齊期間欄位並更新報告，既有資料不重複新增。尚未重匯入的舊期間會明確要求重新匯入，不推定為已結束。

目前版本依匯入順序選擇，沒有依快照時間自動仲裁；匯入未曾處理的舊備份或重播舊版匯入批次，可能把活動切回舊版本。請依時間由舊到新匯入。`catalog_order` 只代表單一備份內的順序，多份備份保留的活動序號可能交錯，序號相同時依活動 ID 排序。重播只會補歷史整理版本缺少的 `page_title`，不覆寫既有標題或 payload 其他欄位。匯入不更新任何修正版本或待確認欄位。

`agent-` 活動從備份的官方 HTML 重新取出原文，不能恢復的活動會標成需重新整理，`answer_evidence` 不提供其回答依據。整理事實必須引用同一活動、同一整理版本的原文區塊；缺少供應商、實際模型、時間或輸入版本的歷史整理不會被當成有效事實。拒收原因、資料筆數與需重新整理的活動都會列入 JSON 報告；不會猜測缺失資料。

`app.row_builder.build_rows()` 共用「活動 → 資料列」轉換，接收一般字典、清單與位元組：公告、快照 HTML 與取得時間、已拆分活動、人工拆分紀錄、圖片紀錄／位元組，以及選填的既有模型結果。比對時間由呼叫端明確傳入；共用層不讀檔、不讀系統時間、不連資料庫或網路。Node 的 `prepare()` 負責將備份轉成這些輸入，並組合備份專用報告及匯入批次；既有拆分、期間、獎勵與圖片規則不變。

圖片 URL 與區塊／方法的引用關係會保存；備份已含的圖片位元組依 SHA-256 存在 PostgreSQL `image_assets`，不額外下載或寫入舊站目錄。日曆、排程與外觀設定不套用到 Python 功能，報告會列出備份中可供後續處理的項目及筆數。`watches.json` 每筆必須有字串 `label` 與 `version`；只新增尚未存在的關注，`watches.added`／`watches.skipped` 記錄本次新增／略過筆數，不覆蓋或刪除已有的關注。

第二層報告的 `records` 對日曆匯出與工作計算紀錄數；對排程、模型偏好、來源更新摘要與待處理批次計算設定／摘要物件數，另以 `fields` 記錄物件欄位數。`present` 區分備份缺少檔案與存在但沒有紀錄。

```powershell
uv run pytest -n 2 --dist=worksteal --max-worker-restart=0 -q --tb=short -rf --durations=25
uv run ruff check .
uv run ruff format --check .
```

匯入測試在 `maple_test` 的隨機 schema 驗證完整固定快照、凍結題目的 ID 與歸屬、重複匯入、歷史版本與手動修正。一般 CLI 的 `--database` 只接受 `maple_py`、`maple_test`；後者還必須用 `--schema py_test_<32位十六進位UUID>` 指定已遷移的隔離 schema，禁止借用 Node 的 public 資料。工具不建立向量，也不呼叫模型。

### 持續整合（CI）

Docker 工作建置映像，從空 volume 驗證五頁、非 root、排除機密與 AI 套件、重啟資料保留。CI 專用 bridge 透過防火牆封鎖主動連外，並檢查使用者相同的本機發布埠；失敗時公開註記包含容器狀態與尾端紀錄，遮蔽密碼與連線字串。

GitHub Actions 在推送與 pull request 時執行 Ruff、Node 測試與 pytest，以 `uv.lock` 固定依賴。工作最多執行 20 分鐘，同一分支新執行會取消舊執行。CI 建立 PostgreSQL 18／pgvector 0.8.7 暫時服務、測試角色與 vector 擴充，使用可公開的臨時密碼，不需要 GitHub secret。主機維持 UTC，資料庫維持映像預設時區與語系。

乾淨 checkout 不需要 `.env`、`data/` 或 `.scratch/`；依賴私有備份的測試附原因略過。CI 缺少測試庫設定或無法連線時失敗；本機未設定測試庫時維持略過行為。pytest 完整輸出經 tee 顯示於執行記錄並保存於 runner 暫存檔；公開註記保留所有失敗測試的參數化名稱、簡短錯誤說明與部分 traceback，以及逐種原始略過原因與數量，完整錯誤內容見執行紀錄。CI 使用合成資料；結果未產生時明確標示。Bash pipefail 確保 pytest 經管線輸出失敗仍維持紅燈。


## 備份與還原

Python 網頁備份尚未提供。可用 PostgreSQL 工具備份與還原整個 `maple_py`（包含關注），指令會提示輸入密碼，不把密碼放進指令；請先停止 Python 網站，還原會取代目標資料庫內容：

```powershell
pg_dump -h 127.0.0.1 -p 5433 -U maple_app -W -d maple_py -Fc -f maple_py.dump
pg_restore -h 127.0.0.1 -p 5433 -U maple_app -W -d maple_py --clean --if-exists --no-owner maple_py.dump
```
