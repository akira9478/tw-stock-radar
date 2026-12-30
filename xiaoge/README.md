# Xiaoge — 小哥籌碼通道 × 處置股 × 個股期貨 × 白話劇本系統（Monorepo 子專案）

本模組為 `tw-stock-radar` Monorepo 下的第三個獨立子專案，聚焦「**主力籌碼集中度（主1/主5/主10）× 布林通道位階 × 處置股／期現價差 × 白話明日操作劇本**」：
- **嚴格唯讀共用 SQLite**：唯讀連接 `../output/tw_stock_radar.db`，零重複爬蟲、零改動原資料庫。
- **4 支免費官方補充資料**（獨立存於 `xiaoge/output/xiaoge.db`）：殖利率/P/B、處置股起訖日、MOPS 內部人申報轉讓排雷、TAIFEX 個股期貨收盤正逆價差。
- **可隨時擴充的白話操作劇本庫**：所有進出場口訣都放在 `xiaoge/playbooks.yaml`，未來從 NotebookLM 整理出新口訣隨時改檔即時生效。

## 快速使用（共用 `backend/.venv`，免重裝套件）

```bash
# 1. 對話式設定精靈（可沿用 backend 推播頻道或另設專屬頻道）
/opt/tw-stock-radar/backend/.venv/bin/python xiaoge/cli.py config

# 2. 離線 Demo 測試（預覽 2 張圖卡與白話劇本）
/opt/tw-stock-radar/backend/.venv/bin/python xiaoge/cli.py run --demo

# 3. 真實盤後執行（2 張深色卡片 ＋ 白話劇本推播）
/opt/tw-stock-radar/backend/.venv/bin/python xiaoge/cli.py run

# 4. 賭波動 Delta 對沖口數 & CB 轉換目標價計算機
/opt/tw-stock-radar/backend/.venv/bin/python xiaoge/cli.py calc-hedge --lots 100 --delta 0.45 --cb-price 115 --conv-price 80
```

## 建議 PVE Crontab 排程（與 `backend`、`paul` 完整錯開）

```cron
# 1. 既有 tw-stock-radar 中台＋模擬倉（週一～五 18:30）
30 18 * * 1-5 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python backend/cli.py daily >> /opt/tw-stock-radar/output/cron_daily.log 2>&1

# 2. 保羅哥台股晚報（週一～五 18:45）
45 18 * * 1-5 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py tw >> /opt/tw-stock-radar/paul/output/cron_tw.log 2>&1

# 3. 小哥籌碼通道與白話劇本（週一～五 18:55）
55 18 * * 1-5 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python xiaoge/cli.py run >> /opt/tw-stock-radar/xiaoge/output/cron_run.log 2>&1

# 4. 保羅哥美股大錢早報（週二～六 06:30）
30 6 * * 2-6 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py us >> /opt/tw-stock-radar/paul/output/cron_us.log 2>&1
```
