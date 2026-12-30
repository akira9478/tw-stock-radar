# `bot/` — 台美股隨問即查 Telegram 對話機器人（A 版純規則引擎）

獨立於 Monorepo 內的對話式個股健檢子專案：直接在 Telegram 丟股票代號（如 `3324`）、中文股名（如 `雙鴻`）或美股代號（如 `NVDA`），數秒內整合所有策略資料、即時報價與當日公開分點，回傳 **60 日 K 線布林圖 + 白話四維度健檢報告與操作建議**。

- **零 AI API 費用（A 版）**：純決定性規則引擎，所有公式透明可控、無幻覺、不需 OpenAI/Gemini API Key。
- **跨庫唯讀整合**：以 `mode=ro` 唯讀讀取同層 `../output/tw_stock_radar.db`、`../paul/output/paul.db`、`../xiaoge/output/xiaoge.db`，哪個資料庫還沒建就自動跳過，絕不鎖死或汙染主資料庫。
- **缺資料自動自建 + 30 天自動清除**：缺少的即時報價、K 線與 1D/5D/10D 分點會自動抓取並存入自己的 `bot/output/bot_cache.db`，開機與每 24 小時自動刪除超過 **30 天** 的暫存紀錄與 PNG 圖檔（並執行 `VACUUM`）。
- **免開 Port / 免公網 IP**：採用 Telegram Long Polling，只要機器能對外連網就能跑，且強制鎖定 `allowed_chat_ids` 白名單。
- **共用 Python 環境**：直接共用 `backend/.venv`，免重複安裝套件。

---

## 一、快速上手（終端機先測再常駐）

在專案根目錄 `/opt/tw-stock-radar`（Windows 請改用 `.\backend\.venv\Scripts\python.exe`）：

```bash
# 1. 互動式設定（可直接繼承 backend/config.yaml 的 Telegram Token 與 Chat ID）
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py config

# 2. 查看 3 套資料庫連線與快取狀態
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py status

# 3. 終端機直接實測單檔個股健檢（台股代號 / 中文名 / 美股皆可）
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py check 3324
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py check 雙鴻
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py check NVDA

# 4. 離線測試模式（不連網）
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py check 9999 --demo

# 5. 手動觸發 30 天過期快取清理
/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py cleanup
```

---

## 二、Telegram 支援指令

啟動機器人後，在您的 Telegram 對話視窗直接傳送：

| 訊息範例 | 系統行為 |
| :--- | :--- |
| `3324` / `雙鴻` / `NVDA` | 自動蒐集資料、繪製 60 日 K 線布林圖 + 回傳四維度白話健檢與明日操作劇本 |
| `/status` | 顯示 3 套子專案 DB 連線狀態、自建快取筆數與保留天數 |
| `/cleanup` | 立即清除超過 30 天的暫存資料與舊圖檔 |
| `/help` | 顯示使用說明 |

> **關於共用同一個 Telegram Bot Token 的提醒**：
> - `backend` / `paul` / `xiaoge` 的排程只做「單向推圖 (`sendPhoto`/`sendMediaGroup`)」，跟 `bot/cli.py serve` 的「接收對話 (`getUpdates`)」**完全不衝突**，可以直接共用同一隻 Bot！
> - 但同一支 Bot Token **只能跑一個** `bot/cli.py serve` 常駐程式（若開兩個會出現 `409 Conflict`）。

---

## 三、PVE / Linux 背景常駐（`systemd` 設定）

建立 `/etc/systemd/system/tw-stock-radar-bot.service`：

```ini
[Unit]
Description=TW Stock Radar Interactive Telegram Bot (Mode A)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/tw-stock-radar
ExecStart=/opt/tw-stock-radar/backend/.venv/bin/python /opt/tw-stock-radar/bot/cli.py serve
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

啟用並查看即時日誌：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tw-stock-radar-bot.service
sudo systemctl status tw-stock-radar-bot.service
journalctl -u tw-stock-radar-bot.service -f
```
