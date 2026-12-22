/* TW-Stock-Radar Shared Core: Theme Controller, Inline SVG Icons, Funnel Inspector, Code Copy */

(function () {
  const THEME_KEY = "tw_radar_theme";

  const ICONS = {
    radar: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19.07 4.93A10 10 0 0 0 6.99 3.34"/><path d="M4 6h.01"/><path d="M2.29 9.62A10 10 0 1 0 21.31 8.35"/><path d="M16.24 7.76A6 6 0 1 0 8.23 16.67"/><path d="M12 18h.01"/><path d="M17.99 11.66A6 6 0 0 1 15.77 16.67"/><circle cx="12" cy="12" r="2"/><path d="m13.41 10.59 5.66-5.66"/></svg>',
    sun: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>',
    moon: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>',
    copy: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>',
    eye: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>',
    upload: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/></svg>',
    cloud: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/></svg>',
    terminal: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/></svg>',
    database: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/></svg>',
    refresh: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>',
    arrowRight: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg>'
  };

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
    const btn = document.getElementById("btn-theme-toggle");
    if (btn) {
      btn.innerHTML = theme === "dark"
        ? ICONS.sun + "<span>淺色模式</span>"
        : ICONS.moon + "<span>深色終端</span>";
    }
  }

  // Apply persisted theme immediately to prevent flash
  const savedTheme = localStorage.getItem(THEME_KEY) || "light";
  document.documentElement.setAttribute("data-theme", savedTheme);

  window.RadarApp = {
    icons: ICONS,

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
      }, durationMs || 2600);
    },

    formatTwd: function (num) {
      const val = Number(num || 0);
      return new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 0 }).format(val);
    },

    formatPct: function (ratio, signed) {
      const pct = Number(ratio || 0) * 100;
      const prefix = signed && pct > 0 ? "+" : "";
      return prefix + pct.toFixed(1) + "%";
    }
  };

  // Interactive 5-Stage Funnel Data (index.html)
  const FUNNEL_STEPS = {
    "1": {
      code: "STAGE 01",
      title: "全市場 1,800 檔免費 API 盤後掃描",
      desc: "盤後自動向證交所 (TWSE) 與櫃買中心 (TPEx) 官方 OpenAPI 擷取全市場價量、三大法人、融資融券與台灣加權指數，並以 FinMind 與 yfinance 自動補齊歷史還原 K 線。",
      bullets: [
        "Rate Limiter：強制每次請求間隔 1.5 ~ 3.0 秒隨機延遲，避免觸發限流。",
        "Exponential Backoff：遇到 HTTP 429、503 或逾時，自動 10s / 30s / 60s 退避重試（最多 3 次）。",
        "SQLite 斷點續傳：歷史還原資料即抓即寫，中斷後重跑自動跳過已完成日期區間。"
      ],
      metric: "~1,800 檔上市櫃",
      conversion: "100% 原始樣本池",
      modulePath: "backend/collectors/market_collector.py"
    },
    "2": {
      code: "STAGE 02",
      title: "多空策略初選與大盤多空溫度計",
      desc: "套用全局流動性保護（預設 5 日均成交金額 ≥ 5,000 萬台幣）後，平行執行可插拔的多方與空方策略，並依台灣加權指數與 MA20/MA60 相對位階決定水位上限。",
      bullets: [
        "多方策略：純動能爆量突破、投信連買避雷針、均線多頭量縮回測、布林通道壓縮突破。",
        "空方策略：帶量跌破月季線（自動過濾禁空、停券與高券資比軋空股）、隔日沖鎖漲停監控。",
        "大盤溫度計連動部位上限：BULL 80% / NEUTRAL 50% / BEAR 20%。"
      ],
      metric: "< 50 檔候選清單",
      conversion: "收斂至約 2.5%",
      modulePath: "backend/strategies/registry.py"
    },
    "3": {
      code: "STAGE 03",
      title: "局部券商分點籌碼濾網（排除隔日沖地雷）",
      desc: "僅對通過策略初選的少數標的 (< 50 檔) 執行分點分析，將「當沖量」與「隔日沖主力淨買量」分離計算，主動剔除隔日沖佔比 > 15% 之標的。",
      bullets: [
        "策略模式介面 BaseBranchCollector：統一欄位 branch_id、branch_name、buy_shares、sell_shares、buy_price、sell_price。",
        "內建 MockBranchCollector 驗證隔日沖佔比與籌碼燈號，並預留 CustomScraperCollector 接口。",
        "產出明確籌碼燈號（HEALTHY / CAUTION / DANGER）與白話籌碼判讀。"
      ],
      metric: "3 ~ 12 檔精選標的",
      conversion: "收斂至約 0.4%",
      modulePath: "backend/collectors/branch_collector.py"
    },
    "4": {
      code: "STAGE 04",
      title: "1,000 萬全自動資金水位模擬倉記帳",
      desc: "純程式化盤後 OHLC 撮合，無需盤中即時 API 或人工干預。預設 T+1 開盤價成交並內建漲跌停鎖死防呆，真實扣除手續費折數與 0.3% 證交稅。",
      bullets: [
        "撮合防呆：T+1 開盤即漲停鎖死則自動取消買進；開盤即跌停鎖死則順延至下一交易日平倉。",
        "資金紀律：預設 1,000 萬本金、單筆上限 10%（100 萬），並嚴守大盤溫度計總水位上限。",
        "全紀錄稽核：每筆買進 (entry_reason)、平倉 (exit_reason) 與未買進跳過 (skipped_logs) 皆寫入 SQLite。"
      ],
      metric: "10,000,000 TWD",
      conversion: "全自動模擬帳本",
      modulePath: "backend/portfolio/paper_engine.py"
    },
    "5": {
      code: "STAGE 05",
      title: "白話報告雙軌發布與免 API Key AI 複盤",
      desc: "統一輸出標準 daily_report.json 與近 10 日歷史索引，支援本機 JSON、Cloudflare R2 與 Google Apps Script (GAS) 雙軌備援，並內建免 Key AI 複盤提示詞複製。",
      bullets: [
        "Tauri 桌面控制台：免架設伺服器，直接編輯本機 config.yaml、即時看 --json-progress 進度條。",
        "免 API Key 複盤：每檔標的附結構化複盤 Prompt，一鍵複製貼至 ChatGPT / Gemini 即可分析。",
        "擴充通知插件：支援無頭模式 (matplotlib Agg + mplfinance) 繪製 K 線圖推播至 Telegram / Discord。"
      ],
      metric: "JSON / R2 / GAS",
      conversion: "跨平台交付",
      modulePath: "backend/exporters/base.py"
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    applyTheme(localStorage.getItem(THEME_KEY) || "light");

    const toggleBtn = document.getElementById("btn-theme-toggle");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", function () {
        const current = document.documentElement.getAttribute("data-theme") || "light";
        applyTheme(current === "dark" ? "light" : "dark");
      });
    }

    // Bind copy buttons in guide.html
    document.querySelectorAll(".copy-code-btn").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const pre = btn.parentElement && btn.parentElement.querySelector("pre");
        if (!pre) return;
        try {
          await navigator.clipboard.writeText(pre.textContent || "");
          const orig = btn.textContent;
          btn.textContent = "已複製";
          setTimeout(function () { btn.textContent = orig; }, 1400);
        } catch (e) {
          window.RadarApp.showToast("無法寫入剪貼簿");
        }
      });
    });

    // Interactive Funnel on index.html
    const steps = document.querySelectorAll(".funnel-step");
    const inspector = document.getElementById("funnel-inspector");
    if (!steps.length || !inspector) return;

    function selectStep(key) {
      const data = FUNNEL_STEPS[key];
      if (!data) return;
      steps.forEach(function (el) {
        el.classList.toggle("active", el.getAttribute("data-step") === key);
      });
      const listItems = data.bullets.map(function (b) { return "<li>" + b + "</li>"; }).join("");
      inspector.innerHTML =
        '<div>' +
          '<div class="eyebrow">' + data.code + ' • 流程細節</div>' +
          '<h3 style="margin:0.35rem 0 0.4rem;font-size:1.05rem;">' + data.title + '</h3>' +
          '<p style="margin:0;color:var(--text-secondary);font-size:0.86rem;">' + data.desc + '</p>' +
          '<ul>' + listItems + '</ul>' +
        '</div>' +
        '<div class="inspector-meta">' +
          '<div class="eyebrow">階段輸出規模</div>' +
          '<div class="num" style="font-size:1.15rem;font-weight:700;margin:0.2rem 0 0.15rem;">' + data.metric + '</div>' +
          '<div style="font-size:0.78rem;color:var(--text-muted);margin-bottom:0.85rem;">' + data.conversion + '</div>' +
          '<div class="eyebrow">實作原始碼模組</div>' +
          '<div style="margin-top:0.3rem;"><code>' + data.modulePath + '</code></div>' +
        '</div>';
    }

    steps.forEach(function (el) {
      el.addEventListener("click", function () {
        selectStep(el.getAttribute("data-step"));
      });
      el.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          selectStep(el.getAttribute("data-step"));
        }
      });
    });

    selectStep("1");
  });
})();
