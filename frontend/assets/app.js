/* TW-Stock-Radar Shared Core: Theme Controller, Inline SVG Icons, Funnel Inspector, Code Copy */

(function () {
  const THEME_KEY = "tw_radar_theme";

  const ICONS = {
    sun: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>',
    moon: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>',
    copy: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>',
    eye: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>',
    chevron: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>',
    image: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/></svg>',
    external: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
    poe: '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4C6.5 4.8 4 8.5 4.5 13c.4 3.5 3 6.2 6.5 7-2.2-2.2-2.8-5.5-2.3-8.5.4-2.8 1.5-5.3 2.3-7.5Z"/><path d="M14 4c4.5.8 7 4.5 6.5 9-.4 3.5-3 6.2-6.5 7 2.2-2.2 2.8-5.5 2.3-8.5-.4-2.8-1.5-5.3-2.3-7.5Z"/></svg>'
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
    window.dispatchEvent(new CustomEvent("radar-theme-changed", { detail: { theme: theme } }));
  }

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

  // Concise 5-Stage Funnel Data (index.html)
  const FUNNEL_STEPS = {
    "1": {
      code: "STEP 01",
      title: "全市場盤後資料更新",
      desc: "每日盤後抓取證交所與櫃買中心全市場價量、三大法人、融資融券與加權指數，並補齊 2～10 年歷史日 K。",
      bullets: [
        "自動限流與錯誤重試，支援斷點續傳。",
        "歷史資料存於本機，重複執行自動跳過已補區間。"
      ],
      metric: "~1,900 檔上市櫃",
      conversion: "全市場掃描"
    },
    "2": {
      code: "STEP 02",
      title: "多空策略初選與大盤環境判讀",
      desc: "先濾除低流動性標的，執行多方與空方策略初選，並依加權指數月線／季線位階決定持股水位上限。",
      bullets: [
        "多方：動能創高、投信連買、均線回測、布林壓縮突破。",
        "空方：帶量跌破月季線（避開禁空與高券資比）、鎖漲停警戒。",
        "大盤多頭 80% / 震盪 50% / 空頭 20% 動態控管水位。"
      ],
      metric: "< 50 檔候選",
      conversion: "快速收斂"
    },
    "3": {
      code: "STEP 03",
      title: "籌碼與隔日沖檢核標示",
      desc: "僅針對初選入圍標的進行籌碼標示，預設依三大法人與當沖比評估，亦可於設定接入 FinMind 或自訂券商分點來源。",
      bullets: [
        "清楚標註籌碼健康、留意或隔日沖警戒燈號。",
        "可自由選擇「只標示不隱藏」或「超過門檻自動剔除」。"
      ],
      metric: "精選標的",
      conversion: "紅黃綠籌碼標示"
    },
    "4": {
      code: "STEP 04",
      title: "1,000 萬全自動模擬倉記帳",
      desc: "依盤後日線自動撮合買賣（預設 T+1 開盤價並含漲跌停防呆），真實扣除手續費與證交稅。",
      bullets: [
        "單筆上限 10%，總水位嚴守大盤環境上限。",
        "每筆買進、平倉與未買進跳過皆記錄白話原因。"
      ],
      metric: "10,000,000 TWD",
      conversion: "自動水位帳本"
    },
    "5": {
      code: "STEP 05",
      title: "K 線檢視、機器人圖卡與 AI 複盤",
      desc: "於列表展開檢視近 60 日 K 線與技術位階，支援一鍵複製 AI 複盤提示詞；後端亦可自動生成靜態分析圖卡推播至 Telegram / Discord。",
      bullets: [
        "免綁 AI API Key，一鍵複製結構化提示詞貼給 ChatGPT / Gemini。",
        "後端自動繪製總覽清單圖與個股 K 線分析圖卡，無需開瀏覽器即可推送至機器人。"
      ],
      metric: "看盤與推播",
      conversion: "桌面 / 網頁 / 機器人"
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
          '<div class="eyebrow">' + data.code + '</div>' +
          '<h3 style="margin:0.3rem 0 0.35rem;font-size:1.02rem;">' + data.title + '</h3>' +
          '<p style="margin:0;color:var(--text-secondary);font-size:0.85rem;">' + data.desc + '</p>' +
          '<ul>' + listItems + '</ul>' +
        '</div>' +
        '<div class="inspector-meta">' +
          '<div class="eyebrow">階段輸出</div>' +
          '<div class="num" style="font-size:1.1rem;font-weight:700;margin:0.2rem 0 0.1rem;">' + data.metric + '</div>' +
          '<div style="font-size:0.78rem;color:var(--text-muted);">' + data.conversion + '</div>' +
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
