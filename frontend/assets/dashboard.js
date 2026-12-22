/* TW-Stock-Radar Dashboard Controller
 * Supports:
 * 1. Built-in fictional mock_data.json
 * 2. Local JSON upload / drag-and-drop
 * 3. Remote Cloudflare R2 + GAS Webhook dual failover
 * 4. Tauri Desktop native bridge (config.yaml editor + live Python --json-progress streaming)
 * 5. Zero-API-Key AI Review Prompt generator & clipboard copy
 */

(function () {
  const STORAGE_R2_KEY = "tw_radar_r2_url";
  const STORAGE_GAS_KEY = "tw_radar_gas_url";

  let currentReport = null;
  let activePickFilter = "ALL";

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pnlClass(val) {
    return Number(val || 0) >= 0 ? "text-up" : "text-down";
  }

  function formatSignedTwd(val) {
    const num = Number(val || 0);
    const sign = num > 0 ? "+" : "";
    return sign + new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 0 }).format(num) + " 元";
  }

  function getTauriInvoke() {
    if (window.__TAURI__ && window.__TAURI__.core && typeof window.__TAURI__.core.invoke === "function") {
      return window.__TAURI__.core.invoke;
    }
    if (window.__TAURI__ && typeof window.__TAURI__.invoke === "function") {
      return window.__TAURI__.invoke;
    }
    return null;
  }

  function getTauriListen() {
    if (window.__TAURI__ && window.__TAURI__.event && typeof window.__TAURI__.event.listen === "function") {
      return window.__TAURI__.event.listen;
    }
    return null;
  }

  // ---------------------------------------------------------------------------
  // Zero-API-Key AI Review Prompt Builder
  // ---------------------------------------------------------------------------
  function buildAiReviewPrompt(pick, report) {
    const meta = (report && report.meta) || {};
    const weather = meta.market_weather || {};
    const chip = pick.chip_analysis || {};
    const refs = pick.reference_levels || {};
    const reasonsText = (pick.reasons || []).map(function (r, idx) {
      return (idx + 1) + ". " + r;
    }).join("\n");

    return [
      "你是一位嚴謹的台灣股市量化與籌碼研究分析師。請根據以下由 TW-Stock-Radar 盤後漏斗系統產出的客觀數據，幫我做一份結構化的交易前複盤與風險檢查（僅供研究學習，不需要給出保證獲利的建議）：",
      "",
      "【一、大盤環境背景】",
      "- 報告交易日：" + (meta.trade_date || (meta.generated_at || "").slice(0, 10)),
      "- 大盤多空溫度計：" + (weather.label || weather.status || "未知") + "（系統允許持股水位上限：" + Math.round(Number(weather.allowed_exposure_pct || 0) * 100) + "%）",
      "- 大盤備註：" + (weather.note || "無"),
      "",
      "【二、入選標的與策略訊號】",
      "- 股票代號與名稱：" + pick.symbol + " " + pick.name,
      "- 方向與觸發策略：" + (pick.direction === "SHORT" ? "空方警戒 (SHORT)" : "多方動能 (LONG)") + " / " + pick.strategy_name,
      "- 收盤價與漲跌幅：" + pick.close_price + " 元 (" + (Number(pick.change_percent) >= 0 ? "+" : "") + pick.change_percent + "%)",
      "- 策略歷史回測參考勝率：" + (Number(pick.backtest_win_rate || 0) * 100).toFixed(1) + "%",
      "- 白話入選理由：",
      reasonsText || "（無）",
      "",
      "【三、券商分點與籌碼結構】",
      "- 籌碼健康燈號：" + (chip.status || "N/A"),
      "- 當沖成交佔比：" + (Number(chip.day_trade_ratio || 0) * 100).toFixed(1) + "%",
      "- 隔日沖主力淨買佔比：" + (Number(chip.next_day_trader_ratio || 0) * 100).toFixed(1) + "%",
      "- 籌碼備註：" + (chip.note || "無"),
      "",
      "【四、客觀技術位階參考】",
      "- 關鍵突破／頸線參考位：" + (refs.breakout_level != null ? refs.breakout_level : "N/A"),
      "- 20 日均線 (MA20) 支撐參考：" + (refs.support_ma20 != null ? refs.support_ma20 : "N/A"),
      "- ATR 波動風險參考線：" + (refs.atr_risk_level != null ? refs.atr_risk_level : "N/A"),
      "",
      "【五、請協助分析以下四點】",
      "1. 評估此型態與成交量結構是否具備延續性，是否存在假突破或乖離過大風險？",
      "2. 針對目前的當沖比與隔日沖佔比，說明明日開盤常見的洗盤或倒貨劇本應如何觀察？",
      "3. 以突破位與 ATR 風險參考線評估潛在盈虧比，若執行 T+1 開盤進場應注意哪些條件（例如開高過多或跌破防守位）？",
      "4. 列出 3 項我明日盤中或盤後應該追蹤的關鍵失效條件（Invalidation Criteria）。"
    ].join("\n");
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  }

  // ---------------------------------------------------------------------------
  // Render Report onto Dashboard
  // ---------------------------------------------------------------------------
  function renderReport(report, sourceLabel) {
    currentReport = report;
    const meta = report.meta || {};
    const weather = meta.market_weather || {
      status: "NEUTRAL",
      label: "震盪整理區",
      allowed_exposure_pct: 0.5,
      note: "未提供大盤溫度資訊"
    };

    // Header meta
    const metaLine = document.getElementById("report-meta-line");
    const funnel = report.funnel_stats;
    const funnelTxt = funnel
      ? " • 漏斗：" + funnel.scanned_count + " ➔ " + funnel.preliminary_count + " ➔ " + funnel.final_picks_count + " 檔"
      : "";
    metaLine.textContent =
      "資料來源：" + sourceLabel +
      " • 產生時間：" + (meta.generated_at || "N/A") +
      " • 版本 v" + (meta.version || "1.0.0") + funnelTxt;

    // Weather Banner
    const weatherEl = document.getElementById("weather-banner");
    const statusKey = weather.status || "NEUTRAL";
    const statusIcon = statusKey === "BULL" ? "☀️" : (statusKey === "BEAR" ? "⛈️" : "⛅");
    weatherEl.className = "weather-banner weather-" + statusKey;
    weatherEl.innerHTML =
      '<div>' +
        '<div style="display:flex;align-items:center;gap:0.55rem;flex-wrap:wrap;">' +
          '<span style="font-size:1.25rem;">' + statusIcon + '</span>' +
          '<strong style="font-size:1.1rem;">大盤多空溫度計：' + escapeHtml(weather.label || statusKey) + '</strong>' +
          '<span class="pill pill-accent">' + escapeHtml(statusKey) + '</span>' +
        '</div>' +
        '<div style="color:var(--text-muted);font-size:0.9rem;margin-top:0.25rem;">' + escapeHtml(weather.note || "") + '</div>' +
      '</div>' +
      '<div style="text-align:right;">' +
        '<div style="font-size:0.78rem;color:var(--text-muted);">動態允許總持股水位上限</div>' +
        '<div style="font-size:1.55rem;font-weight:900;font-family:var(--font-mono);color:#fcd34d;">' +
          Math.round(Number(weather.allowed_exposure_pct || 0) * 100) + '%' +
        '</div>' +
      '</div>';

    // Backtest summary pill if present
    const btWrap = document.getElementById("backtest-pill-wrap");
    if (report.backtest_summary) {
      const bt = report.backtest_summary;
      btWrap.innerHTML =
        '<span class="pill pill-accent">歷史回測勝率 ' + (Number(bt.win_rate || 0) * 100).toFixed(1) +
        '% • 賺賠比 ' + Number(bt.reward_risk_ratio || 0).toFixed(2) +
        ' • MDD ' + (Number(bt.max_drawdown_pct || 0) * 100).toFixed(1) + '%</span>';
    } else {
      btWrap.innerHTML = "";
    }

    renderPaperPortfolio(report.paper_portfolio || {}, weather);
    renderPicks();
  }

  function renderPaperPortfolio(pp, weather) {
    const s = pp.summary || {};
    const kpiEl = document.getElementById("portfolio-kpis");
    kpiEl.innerHTML =
      '<div class="kpi-card">' +
        '<div class="kpi-label">模擬帳戶總資產淨值</div>' +
        '<div class="kpi-value">' + window.RadarApp.formatTwd(s.total_equity) + '</div>' +
      '</div>' +
      '<div class="kpi-card">' +
        '<div class="kpi-label">可用現金餘額</div>' +
        '<div class="kpi-value" style="color:#7dd3fc;">' + window.RadarApp.formatTwd(s.available_cash) + '</div>' +
      '</div>' +
      '<div class="kpi-card">' +
        '<div class="kpi-label">累計已實現損益</div>' +
        '<div class="kpi-value ' + pnlClass(s.realized_pnl) + '">' + formatSignedTwd(s.realized_pnl) + '</div>' +
      '</div>' +
      '<div class="kpi-card">' +
        '<div class="kpi-label">帳面未實現損益</div>' +
        '<div class="kpi-value ' + pnlClass(s.unrealized_pnl) + '">' + formatSignedTwd(s.unrealized_pnl) + '</div>' +
      '</div>' +
      '<div class="kpi-card">' +
        '<div class="kpi-label">模擬倉已平倉勝率</div>' +
        '<div class="kpi-value">' + (Number(s.win_rate || 0) * 100).toFixed(1) + '%</div>' +
      '</div>';

    const expPct = Math.min(100, Math.max(0, Number(s.exposure_pct || 0) * 100));
    const capPct = Math.min(100, Math.max(0, Number(weather.allowed_exposure_pct || 0.8) * 100));
    document.getElementById("exposure-current-txt").textContent = expPct.toFixed(1) + "%";
    document.getElementById("exposure-cap-txt").textContent = capPct.toFixed(0) + "%";
    document.getElementById("exposure-bar-fill").style.width = expPct + "%";
    document.getElementById("exposure-cap-marker").style.left = capPct + "%";

    const openList = pp.open_positions || [];
    const closedList = pp.closed_trades || [];
    const skipList = pp.skipped_logs || [];

    document.getElementById("count-open").textContent = String(openList.length);
    document.getElementById("count-closed").textContent = String(closedList.length);
    document.getElementById("count-skipped").textContent = String(skipList.length);

    // 1. Open positions
    const openEl = document.getElementById("ledger-open");
    if (!openList.length) {
      openEl.innerHTML = '<div style="padding:1rem;color:var(--text-muted);text-align:center;">目前空手無持有庫存。</div>';
    } else {
      openEl.innerHTML =
        '<table><thead><tr>' +
          '<th>標的 / 策略</th><th>進場日 / 股數</th><th>成本價 ➔ 現價</th><th>風控停損位</th><th>未實現損益</th><th>白話買進原因 (entry_reason)</th>' +
        '</tr></thead><tbody>' +
        openList.map(function (pos) {
          return '<tr>' +
            '<td><strong>' + escapeHtml(pos.symbol) + ' ' + escapeHtml(pos.name) + '</strong><br/>' +
              '<span class="pill pill-long" style="margin-top:0.25rem;">' + escapeHtml(pos.strategy_name) + '</span></td>' +
            '<td style="font-family:var(--font-mono);white-space:nowrap;">' + escapeHtml(pos.entry_date) + '<br/>' +
              Number(pos.shares || 0).toLocaleString() + ' 股</td>' +
            '<td style="font-family:var(--font-mono);white-space:nowrap;">' + Number(pos.entry_price).toFixed(2) + ' ➔ <strong>' + Number(pos.current_price).toFixed(2) + '</strong></td>' +
            '<td style="font-family:var(--font-mono);color:#fca5a5;">' + Number(pos.stop_loss_price || 0).toFixed(2) + '</td>' +
            '<td class="' + pnlClass(pos.unrealized_pnl) + '" style="font-family:var(--font-mono);font-weight:700;white-space:nowrap;">' +
              formatSignedTwd(pos.unrealized_pnl) + '<br/>(' + window.RadarApp.formatPct(pos.unrealized_pnl_pct, true) + ')</td>' +
            '<td><div class="reason-box">' + escapeHtml(pos.entry_reason) + '</div></td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }

    // 2. Closed trades
    const closedEl = document.getElementById("ledger-closed");
    if (!closedList.length) {
      closedEl.innerHTML = '<div style="padding:1rem;color:var(--text-muted);text-align:center;">尚無歷史平倉紀錄。</div>';
    } else {
      closedEl.innerHTML =
        '<table><thead><tr>' +
          '<th>標的</th><th>進場 ➔ 平倉日</th><th>買進 ➔ 賣出價</th><th>扣除稅費淨損益</th><th>進場與平倉白話原因</th>' +
        '</tr></thead><tbody>' +
        closedList.map(function (tr) {
          return '<tr>' +
            '<td><strong>' + escapeHtml(tr.symbol) + ' ' + escapeHtml(tr.name) + '</strong></td>' +
            '<td style="font-family:var(--font-mono);white-space:nowrap;">' + escapeHtml(tr.entry_date) + '<br/>➔ ' + escapeHtml(tr.exit_date) + '</td>' +
            '<td style="font-family:var(--font-mono);white-space:nowrap;">' + Number(tr.entry_price).toFixed(2) + ' ➔ ' + Number(tr.exit_price).toFixed(2) + '</td>' +
            '<td class="' + pnlClass(tr.net_pnl) + '" style="font-family:var(--font-mono);font-weight:700;white-space:nowrap;">' + formatSignedTwd(tr.net_pnl) + '</td>' +
            '<td>' +
              '<div class="reason-box"><strong>進場：</strong>' + escapeHtml(tr.entry_reason) + '</div>' +
              '<div class="reason-box exit"><strong>平倉：</strong>' + escapeHtml(tr.exit_reason) + '</div>' +
            '</td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }

    // 3. Skipped logs
    const skipEl = document.getElementById("ledger-skipped");
    if (!skipList.length) {
      skipEl.innerHTML = '<div style="padding:1rem;color:var(--text-muted);text-align:center;">近期無跳過／取消委託紀錄。</div>';
    } else {
      skipEl.innerHTML =
        '<table><thead><tr>' +
          '<th>日期</th><th>標的</th><th>觸發策略</th><th>未買進／跳過原因 (skip_reason)</th>' +
        '</tr></thead><tbody>' +
        skipList.map(function (sk) {
          return '<tr>' +
            '<td style="font-family:var(--font-mono);white-space:nowrap;">' + escapeHtml(sk.date) + '</td>' +
            '<td><strong>' + escapeHtml(sk.symbol) + ' ' + escapeHtml(sk.name) + '</strong></td>' +
            '<td><span class="pill">' + escapeHtml(sk.strategy_name) + '</span></td>' +
            '<td><div class="reason-box skip">' + escapeHtml(sk.skip_reason) + '</div></td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }
  }

  function renderPicks() {
    const grid = document.getElementById("picks-grid");
    const picks = (currentReport && currentReport.picks) || [];
    const filtered = picks.filter(function (p) {
      if (activePickFilter === "LONG") return p.direction === "LONG";
      if (activePickFilter === "SHORT") return p.direction === "SHORT";
      if (activePickFilter === "HEALTHY") return (p.chip_analysis && p.chip_analysis.status) === "HEALTHY";
      return true;
    });

    if (!filtered.length) {
      grid.innerHTML = '<div class="card" style="grid-column:1/-1;text-align:center;color:var(--text-muted);">此篩選條件下無入選標的。</div>';
      return;
    }

    grid.innerHTML = filtered.map(function (pick, idx) {
      const isLong = pick.direction !== "SHORT";
      const chip = pick.chip_analysis || {};
      const chipStatus = chip.status || "CAUTION";
      const chipClass = chipStatus === "HEALTHY" ? "pill-healthy" : (chipStatus === "DANGER" ? "pill-danger" : "pill-caution");
      const chipEmoji = chipStatus === "HEALTHY" ? "🟢 籌碼健康" : (chipStatus === "DANGER" ? "🔴 隔日沖警戒" : "🟡 籌碼留意");
      const refs = pick.reference_levels || {};
      const chg = Number(pick.change_percent || 0);
      const chgSign = chg > 0 ? "+" : "";

      const reasonsHtml = (pick.reasons || []).map(function (r) {
        return "<li>" + escapeHtml(r) + "</li>";
      }).join("");

      return (
        '<article class="pick-card">' +
          '<div class="pick-header">' +
            '<div>' +
              '<div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;margin-bottom:0.3rem;">' +
                '<span class="pill ' + (isLong ? "pill-long" : "pill-short") + '">' + (isLong ? "多方 LONG" : "空方 SHORT") + '</span>' +
                '<span class="pill pill-accent">' + escapeHtml(pick.strategy_name) + '</span>' +
                '<span class="pill">回測勝率 ' + (Number(pick.backtest_win_rate || 0) * 100).toFixed(0) + '%</span>' +
              '</div>' +
              '<h3 class="pick-title">' + escapeHtml(pick.symbol) + ' ' + escapeHtml(pick.name) + '</h3>' +
            '</div>' +
            '<div class="pick-price">' +
              '<div style="font-size:1.35rem;font-weight:900;">' + Number(pick.close_price).toFixed(2) + '</div>' +
              '<div class="' + pnlClass(chg) + '" style="font-size:0.88rem;font-weight:700;">' + chgSign + chg.toFixed(2) + '%</div>' +
            '</div>' +
          '</div>' +

          '<div>' +
            '<div style="font-size:0.78rem;color:var(--text-muted);font-weight:700;margin-bottom:0.3rem;">白話入選理由</div>' +
            '<ul class="pick-reasons">' + reasonsHtml + '</ul>' +
          '</div>' +

          '<div class="chip-bar">' +
            '<div>' +
              '<span class="pill ' + chipClass + '">' + chipEmoji + '</span> ' +
              '<span style="color:var(--text-muted);margin-left:0.35rem;">隔日沖 <strong style="color:#fff;">' +
                (Number(chip.next_day_trader_ratio || 0) * 100).toFixed(1) + '%</strong> ｜ 當沖 ' +
                (Number(chip.day_trade_ratio || 0) * 100).toFixed(1) + '%</span>' +
            '</div>' +
            '<div style="font-size:0.8rem;color:var(--text-muted);width:100%;margin-top:0.2rem;">' + escapeHtml(chip.note || "") + '</div>' +
          '</div>' +

          '<div class="ref-levels">' +
            '<div class="ref-item"><div class="k">關鍵突破/頸線</div><div class="v" style="color:#7dd3fc;">' + Number(refs.breakout_level || 0).toFixed(1) + '</div></div>' +
            '<div class="ref-item"><div class="k">MA20 均線支撐</div><div class="v" style="color:#fcd34d;">' + Number(refs.support_ma20 || 0).toFixed(1) + '</div></div>' +
            '<div class="ref-item"><div class="k">ATR 風險參考線</div><div class="v" style="color:#fca5a5;">' + Number(refs.atr_risk_level || 0).toFixed(1) + '</div></div>' +
          '</div>' +

          '<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;margin-top:auto;padding-top:0.35rem;flex-wrap:wrap;">' +
            '<span style="font-size:0.74rem;color:var(--text-dim);">※ 技術位階僅供客觀研究參考，非投資建議</span>' +
            '<button class="btn btn-sm btn-ai btn-copy-ai" data-pick-idx="' + idx + '">📋 一鍵複製 AI 複盤提示詞</button>' +
          '</div>' +
        '</article>'
      );
    }).join("");

    // Bind copy buttons
    grid.querySelectorAll(".btn-copy-ai").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const i = Number(btn.getAttribute("data-pick-idx"));
        const pick = filtered[i];
        if (!pick) return;
        const prompt = buildAiReviewPrompt(pick, currentReport);
        try {
          await copyToClipboard(prompt);
          window.RadarApp.showToast("✅ 已複製「" + pick.symbol + " " + pick.name + "」AI 複盤提示詞！可直接貼至 ChatGPT / Gemini");
        } catch (err) {
          window.RadarApp.showToast("⚠️ 剪貼簿複製失敗，請確認瀏覽器權限");
        }
      });
    });
  }

  // ---------------------------------------------------------------------------
  // Data Loading Modes
  // ---------------------------------------------------------------------------
  async function loadMockData() {
    try {
      const resp = await fetch("assets/mock_data.json", { cache: "no-store" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const data = await resp.json();
      renderReport(data, "內建虛構範例資料 (mock_data.json)");
    } catch (err) {
      window.RadarApp.showToast("⚠️ 無法讀取 assets/mock_data.json：" + err.message);
    }
  }

  async function loadRemoteWithFailover() {
    const r2Url = document.getElementById("input-r2-url").value.trim();
    const gasUrl = document.getElementById("input-gas-url").value.trim();
    const statusEl = document.getElementById("remote-status");

    localStorage.setItem(STORAGE_R2_KEY, r2Url);
    localStorage.setItem(STORAGE_GAS_KEY, gasUrl);

    if (!r2Url && !gasUrl) {
      statusEl.textContent = "請至少填入 Cloudflare R2 URL 或 GAS URL 其中之一。";
      return;
    }

    const attempts = [];
    if (r2Url) attempts.push({ label: "Cloudflare R2 主源", url: r2Url });
    if (gasUrl) attempts.push({ label: "Google Apps Script 備援源", url: gasUrl });

    for (let i = 0; i < attempts.length; i++) {
      const target = attempts[i];
      statusEl.textContent = "正在嘗試連線 " + target.label + "...";
      try {
        const resp = await fetch(target.url, { cache: "no-store" });
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        const data = await resp.json();
        if (!data || !data.meta) throw new Error("JSON 格式不符合 daily_report 規範");
        renderReport(data, target.label);
        statusEl.textContent = "✅ 已成功從「" + target.label + "」載入最新報告。";
        window.RadarApp.showToast("☁️ 已載入 " + target.label);
        return;
      } catch (err) {
        statusEl.textContent = "⚠️ " + target.label + " 失敗 (" + err.message + ")，嘗試切換備援...";
      }
    }
    statusEl.textContent = "❌ 所有遠端資料源皆無法載入，請檢查 URL 與 CORS 設定。";
  }

  function handleUploadedFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function (ev) {
      try {
        const data = JSON.parse(String(ev.target.result));
        if (!data.meta || !data.paper_portfolio) {
          throw new Error("缺少 meta 或 paper_portfolio 欄位");
        }
        renderReport(data, "本機上傳檔案 (" + file.name + ")");
        window.RadarApp.showToast("📂 已成功載入 " + file.name);
      } catch (err) {
        window.RadarApp.showToast("❌ JSON 解析失敗：" + err.message);
      }
    };
    reader.readAsText(file, "utf-8");
  }

  // ---------------------------------------------------------------------------
  // Tauri Native Desktop Console Bridge
  // ---------------------------------------------------------------------------
  function appendTauriLog(line) {
    const logEl = document.getElementById("tauri-console-log");
    logEl.textContent += "\n" + line;
    logEl.scrollTop = logEl.scrollHeight;
  }

  function setTauriProgress(pct, text) {
    const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
    document.getElementById("tauri-progress-fill").style.width = clamped + "%";
    document.getElementById("tauri-progress-pct").textContent = clamped + "%";
    document.getElementById("tauri-progress-text").textContent = text || "";
  }

  async function initTauriBridge() {
    const invoke = getTauriInvoke();
    const listen = getTauriListen();
    const badge = document.getElementById("tauri-env-badge");

    if (invoke) {
      badge.innerHTML = '<span class="pill pill-healthy">✅ 已偵測到 Tauri 桌面執行環境（本機 Python 橋接已解鎖）</span>';
      // Auto-select Tauri tab and attempt loading local config + latest report
      switchSourceTab("tauri");
      if (listen) {
        listen("python-progress", function (event) {
          const p = event.payload || {};
          setTauriProgress(p.percent, "[" + (p.stage || "run") + "] " + (p.message || ""));
          appendTauriLog("[" + (p.stage || "run") + "] " + p.percent + "% - " + (p.message || ""));
        });
        listen("python-log", function (event) {
          appendTauriLog(String(event.payload || ""));
        });
      }
      try {
        const rawCfg = await invoke("read_config_yaml");
        document.getElementById("tauri-config-editor").value = rawCfg;
      } catch (e) {
        appendTauriLog("[Config] " + e);
      }
      try {
        const rawJson = await invoke("read_latest_report");
        if (rawJson) {
          renderReport(JSON.parse(rawJson), "Tauri 本機 SQLite 匯出 (output/daily_report.json)");
        }
      } catch (e) {
        // Fallback to mock data until first run
        loadMockData();
      }
    } else {
      badge.innerHTML = '<span class="pill pill-caution">🌐 目前為一般瀏覽器模式（僅預覽控制台介面；執行本機 Python 與讀寫 config.yaml 請使用 Tauri 桌面版）</span>';
      loadMockData();
    }

    async function runTauriMode(mode) {
      const inv = getTauriInvoke();
      const useDemo = document.getElementById("tauri-demo-flag").checked;
      if (!inv) {
        window.RadarApp.showToast("ℹ️ 目前為純網頁瀏覽模式，請使用 Tauri 桌面版執行本機 Python 引擎");
        appendTauriLog("[Preview] 在 Tauri 桌面版中將執行：python backend/main.py --mode " + mode + (useDemo ? " --demo" : "") + " --json-progress");
        return;
      }
      setTauriProgress(5, "啟動本機 Python 引擎 (" + mode + ")...");
      appendTauriLog(">> 開始執行 mode=" + mode + ", demo=" + useDemo);
      try {
        const resultMsg = await inv("run_python_pipeline", { mode: mode, demo: useDemo });
        setTauriProgress(100, "執行完成");
        appendTauriLog("[Done] " + resultMsg);
        window.RadarApp.showToast("✅ 本機 Python 任務執行完成");
        if (mode === "daily") {
          const rawJson = await inv("read_latest_report");
          renderReport(JSON.parse(rawJson), "Tauri 本機直連 (output/daily_report.json)");
        }
      } catch (err) {
        setTauriProgress(0, "執行發生錯誤");
        appendTauriLog("[Error] " + err);
        window.RadarApp.showToast("❌ 執行失敗：" + err);
      }
    }

    document.getElementById("btn-tauri-daily").addEventListener("click", function () { runTauriMode("daily"); });
    document.getElementById("btn-tauri-sync").addEventListener("click", function () { runTauriMode("sync"); });
    document.getElementById("btn-tauri-backtest").addEventListener("click", function () { runTauriMode("backtest"); });

    document.getElementById("btn-tauri-load-local").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("ℹ️ 請於 Tauri 桌面版使用本機直連，或在網頁版切換至「上傳本地 JSON」");
        return;
      }
      try {
        const rawJson = await inv("read_latest_report");
        renderReport(JSON.parse(rawJson), "Tauri 本機直連 (output/daily_report.json)");
        window.RadarApp.showToast("📥 已重新讀取本地 daily_report.json");
      } catch (err) {
        window.RadarApp.showToast("⚠️ 尚未找到本地報告，請先執行今日選股：" + err);
      }
    });

    document.getElementById("btn-tauri-read-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("ℹ️ 瀏覽器模式無法直接讀取硬碟，請使用 Tauri 桌面版");
        return;
      }
      try {
        document.getElementById("tauri-config-editor").value = await inv("read_config_yaml");
        window.RadarApp.showToast("📝 已載入本機 backend/config.yaml");
      } catch (err) {
        window.RadarApp.showToast("❌ 讀取 config.yaml 失敗：" + err);
      }
    });

    document.getElementById("btn-tauri-save-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("ℹ️ 瀏覽器模式無法寫入硬碟，請使用 Tauri 桌面版");
        return;
      }
      try {
        const content = document.getElementById("tauri-config-editor").value;
        await inv("write_config_yaml", { content: content });
        window.RadarApp.showToast("💾 已成功儲存 backend/config.yaml");
      } catch (err) {
        window.RadarApp.showToast("❌ 儲存 config.yaml 失敗：" + err);
      }
    });
  }

  // ---------------------------------------------------------------------------
  // Tab Switching & Event Wiring
  // ---------------------------------------------------------------------------
  function switchSourceTab(tabName) {
    document.querySelectorAll("[data-source-tab]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-source-tab") === tabName);
    });
    document.querySelectorAll(".source-panel").forEach(function (panel) {
      panel.classList.toggle("hidden", panel.id !== "panel-source-" + tabName);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    // Restore saved R2/GAS URLs
    document.getElementById("input-r2-url").value = localStorage.getItem(STORAGE_R2_KEY) || "";
    document.getElementById("input-gas-url").value = localStorage.getItem(STORAGE_GAS_KEY) || "";

    // Source tabs
    document.querySelectorAll("[data-source-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchSourceTab(btn.getAttribute("data-source-tab"));
      });
    });

    // Ledger tabs
    document.querySelectorAll("[data-ledger-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const target = btn.getAttribute("data-ledger-tab");
        document.querySelectorAll("[data-ledger-tab]").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        document.querySelectorAll(".ledger-panel").forEach(function (p) {
          p.classList.toggle("hidden", p.id !== "ledger-" + target);
        });
      });
    });

    // Pick filters
    document.querySelectorAll("[data-pick-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        activePickFilter = btn.getAttribute("data-pick-filter");
        document.querySelectorAll("[data-pick-filter]").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        renderPicks();
      });
    });

    // Reload mock & remote fetch
    document.getElementById("btn-reload-mock").addEventListener("click", loadMockData);
    document.getElementById("btn-fetch-remote").addEventListener("click", loadRemoteWithFailover);

    // Local file dropzone
    const dropzone = document.getElementById("json-dropzone");
    const fileInput = document.getElementById("json-file-input");
    dropzone.addEventListener("click", function () { fileInput.click(); });
    fileInput.addEventListener("change", function (e) {
      handleUploadedFile(e.target.files && e.target.files[0]);
    });
    dropzone.addEventListener("dragover", function (e) {
      e.preventDefault();
      dropzone.classList.add("dragover");
    });
    dropzone.addEventListener("dragleave", function () {
      dropzone.classList.remove("dragover");
    });
    dropzone.addEventListener("drop", function (e) {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      handleUploadedFile(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
    });

    initTauriBridge();
  });
})();
