# 個人請假管理 Web App（Outlook 自動轉發整合版）

專為「公司以 Microsoft Outlook 郵件管理請假」打造的本機全端 Web App（Python 3 + SQLite，零外部依賴）。

## 核心功能

1. **申請請假（年假 / 病假 / 特別假）**
   - 支援 **全日** 與 **半日（AM / PM）** 請假，多日請假亦可設定首日下午開始或尾日上午結束。
   - **自動扣除週末與自訂公眾假期**（內建一鍵匯入 2026 / 2027 香港及台灣公眾假期）。
   - **Outlook 觸發郵件工作流**：本機 Web App 透過 SMTP 寄出帶有專屬關鍵字（例如 `[LEAVE-AUTO]`）的郵件到你的公司信箱，再由公司 Outlook 規則或 Power Automate 自動轉發至 `holiday@...`。
   - 亦支援 **僅記錄（不寄信）**、**複製內容**、**下載 `.eml`**（可直接用 Outlook 打開送出）。
2. **請假記錄管理**
   - 依年份、假別、狀態（申請中 / 已核准 / 已拒絕 / 已取消）及關鍵字篩選。
   - 隨時在列表中切換 HR 批核狀態；若改為「已拒絕」或「已取消」，天數自動退回餘額。
   - 查看或重寄觸發郵件、匯出 Excel 相容 CSV（UTF-8 BOM）與完整 JSON 備份。
3. **即時剩餘假期 Balance 總覽**
   - 清楚顯示年假、病假、特別假的年度額度、去年結轉、已核准、申請中與剩餘可用天數。

## 快速啟動

### 方式一：Portainer Stack + UniFi DNS + Caddy 一鍵部署（推薦）

1. 複製 `.env.deploy.example` 為 `.env.deploy`（`chmod 600 .env.deploy`），填入 `DOMAIN_NAME`、`HOST_IP`、`PORTAINER_API_KEY`（以及選填的 `UNIFI_HOST` / `UNIFI_API_KEY`）。
2. 若有使用本機 Caddy 反向代理，可自行設定將 `DOMAIN_NAME` 反向代理至 `http://127.0.0.1:8088`。
3. 日常建置與更新部署（自動建置 Docker Image、透過本機 Portainer API 建立／更新 `leave-manager` Stack、確保 Docker Volume `leave-manager-data` 與 UniFi 靜態 DNS 就緒）：
   ```bash
   ./deploy.sh
   ```

常用選項：
```bash
./deploy.sh --no-build             # 直接用現有 image 更新 Portainer Stack
./deploy.sh --status               # 查看 Portainer Stack 與容器狀態
./deploy.sh --logs                 # 查看容器日誌
./deploy.sh --stop                 # 透過 Portainer 停止 Stack
./deploy.sh --start                # 透過 Portainer 啟動 Stack
./deploy.sh --remove               # 從 Portainer 移除 Stack（資料仍保留在 Docker volume）
```

### 方式二：直接用 Python 3 啟動

只需 Python 3（無須安裝任何額外套件）：

```bash
python3 app.py
```

啟動後於瀏覽器開啟：`http://127.0.0.1:8080`

（如需自訂埠號：`python3 app.py --port 8888`）

資料會自動保存在本機 `data/leave_manager.db`（SQLite 資料庫）。

## Outlook 自動轉發設定

打開 Web App 後，前往 **「設定 & Outlook 指引」** 分頁：
1. 填入你的公司 Email、HR 請假信箱（`holiday@...`）、觸發關鍵字（建議改為只有你知道的密鑰，例如 `[LEAVE-8K2P]`）與個人 SMTP（例如 Gmail App Password）。
2. 先點擊 **「🧪 安全測試寄信」** 確認本機 SMTP 正常寄到公司信箱。
3. 依照頁面自動產生的步驟，在公司 Outlook 建立 **收件匣規則（Inbox Rule）** 或 **Power Automate 流程**（推薦，寄給 HR 時無 `FW:` 前綴）。

## 執行測試

```bash
python3 -m unittest discover -s tests -v
```
