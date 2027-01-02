# 備份、回退與還原

**程式回退與資料還原是兩件事。** 先保留原庫、備份及切換後的新寫入。網站改版出錯而資料仍相容時，回退上一版應用映像，沿用現有資料庫。不要把昨日快照灌進仍有寫入的站點，也不要刪除資料表或使用 `CASCADE`。

## 三種格式不可混用

|用途|位置／名稱|範圍與限制|
|---|---|---|
|上線前完整備份|主機 `data/backups/pre_deploy_*.dump`|`pg_dump -Fc` 完整**單庫**。自動部署先驗讀，成功後保留最近三份成功切換的快照；`pre_deploy_pending.dump` 是最近驗讀成功、尚未完成切換的快照，下次嘗試可能取代它。驗讀不代表已還原成功。|
|應用程式每日快照|容器 `/app/data/backups/ptcg_user_data_workspace-010_*.sql.gz`|`backend/services/user_backup.py` v2、具校驗的六表資料（不是可直接送給 psql 的 SQL）。`ENABLE_USER_BACKUP` 啟用時預設 04:17 UTC，即香港 12:17；可設 `USER_BACKUP_HOUR`／`USER_BACKUP_MINUTE`。|
|主機選用舊式 cron|`scripts/backup_user_data.sh`，預設 `/opt/ptcg/data/backups/ptcg_user_backup_workspace-010_*.sql.gz`|六表的 `pg_dump` SQL，包含表結構，不是應用程式快照。要求已運行的 `ptcg_db`、容器內的 `POSTGRES_USER` 和 `POSTGRES_DB`，任何一表缺失即失敗。原有四表舊檔不會變成六表。|

六表是帳戶 `users`、工作區 `user_workspace`、歷史 `user_workspace_timeline`、分享 `decks`、發布版本 `deck_releases` 和重試紀錄 `workspace_requests`。六表快照不包含卡庫、來源任務、對戰或其他業務表，不能代替完整備份。生產 Compose 將主機部署目錄 `./data` 掛載至 `/app/data`。應用會清理超過七天的 `ptcg_user_data_*.sql.gz` 及 `ptcg_user_backup_*.sql.gz`；須在清理前把需要保留的檔案移至加密異機保管。另行安全保存本地圖片、其他持久檔、PostgreSQL 角色及原有密鑰設定；不可上傳至 Git 或公開目錄。

### 手動建立應用快照

在已確認的目標站由有權限的運維執行；標準輸出只顯示結果。相同分鐘內再次執行可能替換同名檔，先保存已有快照。

```bash
docker exec ptcg_web python -c "import sys; sys.path.insert(0,'/app/backend'); from services.user_backup import run_backup; ok,msg=run_backup(); print(msg if ok else 'Backup failed'); sys.exit(0 if ok else 1)"
```

### 還原演練：只用隔離空庫

1. 暫停自動切換，在與正式站隔離的環境準備**獨立、空白** PostgreSQL 16 測試庫，備齊相同擴充、相符應用版本及 SQL 遷移。停用外部工作、發信和模型。核對主機、庫名和權限，另存原始備份及核對摘要。
2. 完整 `.dump`：先用 `pg_restore --exit-on-error --file=/dev/null` 驗讀；再由運維對全新空庫用 `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges` 還原。切勿指向線上連線，勿加 `--clean`。主機六表 SQL 只可在匹配的隔離環境檢查及匯入，依賴及其餘資料須另行核對。
3. 應用快照：在已完成相符遷移、明確指向隔離空庫的測試容器內使用 `services.user_backup.restore_backup(path)`。函數先驗證格式、校驗和、文件和關聯，然後在交易內**取代目的庫六表**，並非合併工具。舊四表、未知格式或不完整檔必須拒絕；如需搶救，僅在匹配的舊版本副本處理，再經正常遷移驗證，不可自行補空表或略過校驗。
4. 比對表筆數及內容、遷移摘要、角色、舊牌組版本與張數、分享可見性／撤回、重試不重複寫入，再模擬舊版與新版登入、讀寫及回退。若需正式還原，另排停寫窗口，先做現況完整備份、核對新增寫入及復原時間點，經授權後才切換。見 [自動部署](../deploy/auto-deploy.md)。
