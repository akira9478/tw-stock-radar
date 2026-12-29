# Paul — 保羅哥右側動能選股引擎（Monorepo 子專案）

本模組為 `tw-stock-radar` Monorepo 下的獨立選股子專案，專注於「**國際趨勢 × 大錢金流 × 右側動能選股與推圖**」：
- **零重複爬蟲、零干擾原系統**：以 SQLite 唯讀模式（`mode=ro`）讀取 `../output/tw_stock_radar.db` 的台股價量、三大法人、細族群與五維分點。
- **獨立儲存與設定**：月營收、櫃買指數（OTC）與美股核心池皆獨立存於 `paul/output/paul.db`，推播與門檻獨立於 `paul/config.yaml`。
- **共用同一個 Python 環境**：直接用 `backend/.venv` 執行，無需另外安裝套件。

---

## 快速使用（PVE / Linux / Windows）

```bash
# 1. 啟動對話式設定精靈（可選擇沿用 backend 的 TG/Discord 或設獨立頻道）
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py config

# 2. 離線 Demo 預覽台股 2 張卡 ＋ 美股 1 張卡（免網路）
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py tw --demo
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py us --demo

# 3. 真實執行
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py tw   # 台股晚報（2張圖卡）
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py us   # 美股早報（1張圖卡）

# 4. 2 秒重繪並重推現有報告圖卡
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py notify --mode tw
/opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py notify --mode us
```

## 建議 PVE Crontab 排程（三條互不干擾）

```cron
# 1. 既有 tw-stock-radar 台股資料中台＋模擬倉（週一～五 18:30）
30 18 * * 1-5 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python backend/cli.py daily >> /opt/tw-stock-radar/output/cron_daily.log 2>&1

# 2. 保羅哥台股晚報（週一～五 18:45，緊接吃剛更新好的 SQLite）
45 18 * * 1-5 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py tw >> /opt/tw-stock-radar/paul/output/cron_tw.log 2>&1

# 3. 保羅哥美股大錢早報（週二～六 06:30，美股收盤後對照今日台股供應鏈）
30 6 * * 2-6 cd /opt/tw-stock-radar && /opt/tw-stock-radar/backend/.venv/bin/python paul/cli.py us >> /opt/tw-stock-radar/paul/output/cron_us.log 2>&1
```
