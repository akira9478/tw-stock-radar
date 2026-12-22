/* Shared utilities & interactive 5-step workflow funnel controller */

(function () {
  window.RadarApp = {
    isTauri: function () {
      return Boolean(window.__TAURI__ || window.__TAURI_INTERNALS__);
    },

    showToast: function (message, durationMs) {
      let el = document.getElementById("radar-toast");
      if (!el) {
        el = document.createElement("div");
        el.id = "radar-toast";
        el.className = "toast";
        document.body.appendChild(el);
      }
      el.textContent = message;
      el.classList.add("show");
      clearTimeout(el._timer);
      el._timer = setTimeout(function () {
        el.classList.remove("show");
      }, durationMs || 2800);
    },

    formatTwd: function (num) {
      const val = Number(num || 0);
      return new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 0 }).format(val) + " 元";
    },

    formatPct: function (ratio, signed) {
      const pct = Number(ratio || 0) * 100;
      const prefix = signed && pct > 0 ? "+" : "";
      return prefix + pct.toFixed(1) + "%";
    }
  };

  // Interactive 5-Stage Stock Selection Funnel on index.html
  const FUNNEL_STEPS = {
    "1": {
      badge: "STAGE 01 • 全市場掃描",
      title: "Step 1：全市場 1,800 檔免費 API 掃描與三層防呆",
      desc: "盤後自動串接證交所 (TWSE) 與櫃買中心 (TPEx) 官方 OpenAPI，同步收集三大法人、融資融券、禁空停券清單與台灣加權指數，並以 FinMind ＋ yfinance 自動備援補齊歷史還原 K 線。",
      bullets: [
        "Rate Limiter：每次請求強制 1.5 ~ 3.0 秒隨機延遲，友善不觸發封鎖",
        "Exponential Backoff：遇 HTTP 429 / 503 自動 10s / 30s / 60s 退避重試",
        "SQLite 斷點續傳：即時寫入本地資料庫，中斷重跑自動跳過已完成區間"
      ],
      metricLabel: "輸入規模",
      metricValue: "~1,800 檔上市櫃個股",
      codeRef: "backend/collectors/market_collector.py"
    },
    "2": {
      badge: "STAGE 02 • 策略初選 ＋ 大盤溫度計",
      title: "Step 2：多空插件策略初選與大盤多空溫度計判讀",
      desc: "先套用全局大資金流動性濾網（預設 5 日均成交金額 ≥ 5,000 萬），再執行可自由開關的多方與空方插件策略，同時依加權指數與 MA20/MA60 位階判定大盤溫度。",
      bullets: [
        "多方策略：純動能爆量突破、投信連買避雷針、均線多頭量縮回測、布林壓縮突破",
        "空方策略：帶量跌破月季線（自動排除禁空/停券/高券資比）、隔日沖鎖漲停監控",
        "大盤溫度計連動倉位：BULL 允許 80% / NEUTRAL 降為 50% / BEAR 縮減為 20%"
      ],
      metricLabel: "初選收斂",
      metricValue: "< 50 檔高動能候選",
      codeRef: "backend/strategies/registry.py"
    },
    "3": {
      badge: "STAGE 03 • 局部籌碼避雷",
      title: "Step 3：局部券商分點籌碼濾網（排除隔日沖地雷）",
      desc: "採用策略模式 (BaseBranchCollector)，僅對通過初選的少數標的 (< 50 檔) 執行分點分析，將「當沖量」與「隔日沖主力淨買量」分離計算，主動剔除隔日沖佔比 > 15% 的假突破地雷。",
      bullets: [
        "統一輸出介面：branch_id, branch_name, buy_shares, sell_shares, buy_price, sell_price",
        "內建 MockBranchCollector 離線驗證核心邏輯，並保留 CustomScraperCollector 擴充接口",
        "自動標註籌碼健康燈號：HEALTHY（穩定）/ CAUTION（略浮動）/ DANGER（高隔日沖警戒）"
      ],
      metricLabel: "精選標的",
      metricValue: "3 ~ 12 檔籌碼健康標的",
      codeRef: "backend/collectors/branch_collector.py"
    },
    "4": {
      badge: "STAGE 04 • 全自動模擬記帳",
      title: "Step 4：1,000 萬全自動模擬倉水位控管與白話帳本",
      desc: "完全基於盤後日線 OHLC 進行全自動模擬撮合（預設 T+1 開盤價，可切換 T 日收盤價），真實扣除券商手續費折數與 0.3% 證交稅，並將每筆動作的白話原因寫入 SQLite。",
      bullets: [
        "撮合防呆：T+1 開盤即漲停鎖死自動取消買進；開盤即跌停鎖死自動順延平倉",
        "水位紀律：單筆上限 10%（100 萬），總水位嚴守大盤溫度計上限",
        "完整稽核紀錄：強制記錄買進原因 (entry_reason)、平倉原因 (exit_reason) 與跳過原因 (skipped_logs)"
      ],
      metricLabel: "模擬本金",
      metricValue: "10,000,000 TWD 全自動管理",
      codeRef: "backend/portfolio/paper_engine.py"
    },
    "5": {
      badge: "STAGE 05 • 跨平台輸出 ＋ 免 Key AI",
      title: "Step 5：白話報告雙軌發布與免 API Key AI 複盤提示詞",
      desc: "統一輸出標準 daily_report.json 與近 10 日索引，支援本機 JSON、Cloudflare R2 與 Google Apps Script (GAS) 雙軌備援，亦可選用無頭 K 線圖插件推播至 Telegram / Discord。",
      bullets: [
        "Tauri 桌面版：免 PVE 直接一鍵設定 config.yaml、即時看進度條、完全離線檢視",
        "免 API Key 深度複盤：每張標的卡片內建「一鍵複製 AI 複盤提示詞」，貼至 ChatGPT / Gemini 即可分析",
        "開源合規：GitHub Pages 公開頁面嚴格僅載入虛構測試資料（如 9999 範例科技）"
      ],
      metricLabel: "交付介面",
      metricValue: "Tauri 桌面 / GitHub Pages / TG & DC",
      codeRef: "backend/exporters/base.py"
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    const nodes = document.querySelectorAll(".funnel-node");
    const detailPanel = document.getElementById("funnel-detail-panel");
    if (!nodes.length || !detailPanel) return;

    function renderStep(stepKey) {
      const data = FUNNEL_STEPS[stepKey];
      if (!data) return;
      nodes.forEach(function (n) {
        n.classList.toggle("active", n.getAttribute("data-step") === stepKey);
      });
      const listHtml = data.bullets.map(function (b) { return "<li>" + b + "</li>"; }).join("");
      detailPanel.innerHTML =
        '<div>' +
          '<span class="pill pill-accent">' + data.badge + '</span>' +
          '<h3 style="margin:0.6rem 0 0.35rem;font-size:1.22rem;">' + data.title + '</h3>' +
          '<p style="margin:0;color:var(--text-muted);font-size:0.93rem;">' + data.desc + '</p>' +
          '<ul>' + listHtml + '</ul>' +
        '</div>' +
        '<div class="card" style="background:rgba(7,13,25,0.72);">' +
          '<div style="font-size:0.78rem;color:var(--text-muted);">漏斗階段輸出</div>' +
          '<div style="font-size:1.25rem;font-weight:800;color:#7dd3fc;margin:0.25rem 0 0.7rem;font-family:var(--font-mono);">' + data.metricValue + '</div>' +
          '<div style="font-size:0.78rem;color:var(--text-muted);">對應核心模組</div>' +
          '<div style="margin-top:0.25rem;"><code>' + data.codeRef + '</code></div>' +
        '</div>';
    }

    nodes.forEach(function (node) {
      node.addEventListener("click", function () {
        renderStep(node.getAttribute("data-step"));
      });
    });

    renderStep("1");
  });
})();
