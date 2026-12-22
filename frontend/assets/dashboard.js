/* TW-Stock-Radar Dashboard Controller (Institutional Fintech UI)
 * - Built-in fictional mock_data.json
 * - Local JSON upload / drag-and-drop
 * - Cloudflare R2 + GAS Webhook dual failover
 * - Tauri Desktop native Python bridge (config.yaml + --json-progress streaming)
 * - Zero-API-Key AI Review Prompt one-click copy & preview modal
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
    return sign + new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 0 }).format(num);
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
      "4. 列出 3 項明日盤中或盤後應該追蹤的關鍵失效條件（Invalidation Criteria）。"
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

  function openPromptModal(pick) {
    const modal = document.getElementById("prompt-modal");
    const title = document.getElementById("prompt-modal-title");
    const textarea = document.getElementById("prompt-modal-text");
    title.textContent = "AI 複盤提示詞預覽 — " + pick.symbol + " " + pick.name;
    textarea.value = buildAiReviewPrompt(pick, currentReport);
    modal.classList.remove("hidden");
  }

  function closePromptModal() {
    document.getElementById("prompt-modal").classList.add("hidden");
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

    const metaLine = document.getElementById("report-meta-line");
    const funnel = report.funnel_stats;
    const funnelTxt = funnel
      ? " | 漏斗收斂 " + funnel.scanned_count + " -> " + funnel.preliminary_count + " -> " + funnel.final_picks_count + " 檔"
      : "";
    metaLine.textContent =
      "來源：" + sourceLabel +
      " | 產出時間：" + (meta.generated_at || "N/A") +
      " | v" + (meta.version || "1.0.0") + funnelTxt;

    // Weather Strip
    const weatherEl = document.getElementById("weather-banner");
    const statusKey = weather.status || "NEUTRAL";
    const dotClass = statusKey === "BULL" ? "dot-up" : (statusKey === "BEAR" ? "dot-down" : "dot-warn");
    const tagClass = statusKey === "BULL" ? "tag-long" : (statusKey === "BEAR" ? "tag-short" : "tag-warn");
    weatherEl.className = "weather-strip weather-" + statusKey;
    weatherEl.innerHTML =
      '<div>' +
        '<div style="display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;">' +
          '<span class="eyebrow">MARKET WEATHER</span>' +
          '<span class="tag ' + tagClass + '"><span class="status-dot ' + dotClass + '"></span>' + escapeHtml(weather.label || statusKey) + '</span>' +
          '<span class="tag mono">' + escapeHtml(statusKey) + '</span>' +
        '</div>' +
        '<div style="color:var(--text-secondary);font-size:0.84rem;margin-top:0.25rem;">' + escapeHtml(weather.note || "") + '</div>' +
      '</div>' +
      '<div style="text-align:right;">' +
        '<div class="eyebrow">允許總持股水位上限</div>' +
        '<div class="num" style="font-size:1.35rem;font-weight:700;">' +
          Math.round(Number(weather.allowed_exposure_pct || 0) * 100) + '%' +
        '</div>' +
      '</div>';

    // Backtest Reference Pill
    const btWrap = document.getElementById("backtest-pill-wrap");
    if (report.backtest_summary) {
      const bt = report.backtest_summary;
      btWrap.innerHTML =
        '<span class="tag num">歷史回測勝率 ' + (Number(bt.win_rate || 0) * 100).toFixed(1) +
        '% | 賺賠比 ' + Number(bt.reward_risk_ratio || 0).toFixed(2) +
        ' | MDD ' + (Number(bt.max_drawdown_pct || 0) * 100).toFixed(1) + '%</span>';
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
      '<div class="kpi-cell">' +
        '<div class="kpi-label">總資產淨值 (TWD)</div>' +
        '<div class="kpi-val num">' + window.RadarApp.formatTwd(s.total_equity) + '</div>' +
      '</div>' +
      '<div class="kpi-cell">' +
        '<div class="kpi-label">可用現金餘額 (TWD)</div>' +
        '<div class="kpi-val num">' + window.RadarApp.formatTwd(s.available_cash) + '</div>' +
      '</div>' +
      '<div class="kpi-cell">' +
        '<div class="kpi-label">累計已實現損益</div>' +
        '<div class="kpi-val num ' + pnlClass(s.realized_pnl) + '">' + formatSignedTwd(s.realized_pnl) + '</div>' +
      '</div>' +
      '<div class="kpi-cell">' +
        '<div class="kpi-label">帳面未實現損益</div>' +
        '<div class="kpi-val num ' + pnlClass(s.unrealized_pnl) + '">' + formatSignedTwd(s.unrealized_pnl) + '</div>' +
      '</div>' +
      '<div class="kpi-cell">' +
        '<div class="kpi-label">模擬倉已平倉勝率</div>' +
        '<div class="kpi-val num">' + (Number(s.win_rate || 0) * 100).toFixed(1) + '%</div>' +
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
      openEl.innerHTML = '<div style="padding:1.25rem;color:var(--text-muted);text-align:center;">目前空手無持有庫存。</div>';
    } else {
      openEl.innerHTML =
        '<table><thead><tr>' +
          '<th>標的 / 策略</th><th>進場日 / 股數</th><th>成本 ➔ 現價</th><th>風控停損位</th><th>未實現損益</th><th>白話買進原因 (entry_reason)</th>' +
        '</tr></thead><tbody>' +
        openList.map(function (pos) {
          return '<tr>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(pos.symbol) + ' ' + escapeHtml(pos.name) + '</strong><br/>' +
              '<span class="tag tag-long" style="margin-top:0.25rem;">' + escapeHtml(pos.strategy_name) + '</span></td>' +
            '<td class="num" style="white-space:nowrap;">' + escapeHtml(pos.entry_date) + '<br/>' +
              '<span style="color:var(--text-muted);">' + Number(pos.shares || 0).toLocaleString() + ' 股</span></td>' +
            '<td class="num" style="white-space:nowrap;">' + Number(pos.entry_price).toFixed(2) + ' ➔ <strong>' + Number(pos.current_price).toFixed(2) + '</strong></td>' +
            '<td class="num text-down" style="white-space:nowrap;">' + Number(pos.stop_loss_price || 0).toFixed(2) + '</td>' +
            '<td class="num ' + pnlClass(pos.unrealized_pnl) + '" style="font-weight:700;white-space:nowrap;">' +
              formatSignedTwd(pos.unrealized_pnl) + '<br/>(' + window.RadarApp.formatPct(pos.unrealized_pnl_pct, true) + ')</td>' +
            '<td><div class="audit-note">' + escapeHtml(pos.entry_reason) + '</div></td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }

    // 2. Closed trades
    const closedEl = document.getElementById("ledger-closed");
    if (!closedList.length) {
      closedEl.innerHTML = '<div style="padding:1.25rem;color:var(--text-muted);text-align:center;">尚無歷史平倉紀錄。</div>';
    } else {
      closedEl.innerHTML =
        '<table><thead><tr>' +
          '<th>標的</th><th>進場 ➔ 平倉日</th><th>買進 ➔ 賣出價</th><th>淨損益 (含稅費)</th><th>進場與平倉白話原因</th>' +
        '</tr></thead><tbody>' +
        closedList.map(function (tr) {
          return '<tr>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(tr.symbol) + ' ' + escapeHtml(tr.name) + '</strong></td>' +
            '<td class="num" style="white-space:nowrap;">' + escapeHtml(tr.entry_date) + '<br/>➔ ' + escapeHtml(tr.exit_date) + '</td>' +
            '<td class="num" style="white-space:nowrap;">' + Number(tr.entry_price).toFixed(2) + ' ➔ ' + Number(tr.exit_price).toFixed(2) + '</td>' +
            '<td class="num ' + pnlClass(tr.net_pnl) + '" style="font-weight:700;white-space:nowrap;">' + formatSignedTwd(tr.net_pnl) + '</td>' +
            '<td>' +
              '<div class="audit-note"><strong>進場：</strong>' + escapeHtml(tr.entry_reason) + '</div>' +
              '<div class="audit-note exit"><strong>平倉：</strong>' + escapeHtml(tr.exit_reason) + '</div>' +
            '</td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }

    // 3. Skipped logs
    const skipEl = document.getElementById("ledger-skipped");
    if (!skipList.length) {
      skipEl.innerHTML = '<div style="padding:1.25rem;color:var(--text-muted);text-align:center;">近期無未買進／跳過紀錄。</div>';
    } else {
      skipEl.innerHTML =
        '<table><thead><tr>' +
          '<th>日期</th><th>標的</th><th>觸發策略</th><th>未買進／跳過原因 (skip_reason)</th>' +
        '</tr></thead><tbody>' +
        skipList.map(function (sk) {
          return '<tr>' +
            '<td class="num" style="white-space:nowrap;">' + escapeHtml(sk.date) + '</td>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(sk.symbol) + ' ' + escapeHtml(sk.name) + '</strong></td>' +
            '<td style="white-space:nowrap;"><span class="tag">' + escapeHtml(sk.strategy_name) + '</span></td>' +
            '<td><div class="audit-note skip">' + escapeHtml(sk.skip_reason) + '</div></td>' +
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
      grid.innerHTML = '<div class="panel panel-pad" style="grid-column:1/-1;text-align:center;color:var(--text-muted);">目前篩選條件下無入選標的。</div>';
      return;
    }

    const icons = window.RadarApp.icons;

    grid.innerHTML = filtered.map(function (pick, idx) {
      const isLong = pick.direction !== "SHORT";
      const chip = pick.chip_analysis || {};
      const chipStatus = chip.status || "CAUTION";
      const chipTagCls = chipStatus === "HEALTHY" ? "tag-ok" : (chipStatus === "DANGER" ? "tag-danger" : "tag-warn");
      const chipDotCls = chipStatus === "HEALTHY" ? "dot-ok" : (chipStatus === "DANGER" ? "dot-danger" : "dot-warn");
      const chipLabel = chipStatus === "HEALTHY" ? "籌碼健康" : (chipStatus === "DANGER" ? "隔日沖警戒" : "籌碼留意");
      const chipBarColor = chipStatus === "HEALTHY" ? "var(--ok)" : (chipStatus === "DANGER" ? "var(--danger)" : "var(--warn)");

      const ndRatio = Number(chip.next_day_trader_ratio || 0) * 100;
      const dtRatio = Number(chip.day_trade_ratio || 0) * 100;
      // Scale next-day bar against 30% max so the 15% warning threshold sits cleanly at 50%
      const ndBarWidth = Math.min(100, (ndRatio / 30) * 100);

      const refs = pick.reference_levels || {};
      const chg = Number(pick.change_percent || 0);
      const chgSign = chg > 0 ? "+" : "";

      const reasonsHtml = (pick.reasons || []).map(function (r) {
        return "<li>" + escapeHtml(r) + "</li>";
      }).join("");

      return (
        '<article class="pick-card">' +
          '<div class="pick-top">' +
            '<div>' +
              '<div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">' +
                '<span class="tag ' + (isLong ? "tag-long" : "tag-short") + '">' + (isLong ? "多方 LONG" : "空方 SHORT") + '</span>' +
                '<span class="tag tag-accent">' + escapeHtml(pick.strategy_name) + '</span>' +
                '<span class="tag num">勝率 ' + (Number(pick.backtest_win_rate || 0) * 100).toFixed(0) + '%</span>' +
              '</div>' +
              '<h3 class="pick-symbol">' + escapeHtml(pick.symbol) + ' ' + escapeHtml(pick.name) + '</h3>' +
            '</div>' +
            '<div style="text-align:right;">' +
              '<div class="num" style="font-size:1.25rem;font-weight:700;">' + Number(pick.close_price).toFixed(2) + '</div>' +
              '<div class="num ' + pnlClass(chg) + '" style="font-size:0.82rem;font-weight:600;">' + chgSign + chg.toFixed(2) + '%</div>' +
            '</div>' +
          '</div>' +

          '<div class="pick-body">' +
            '<div>' +
              '<div class="eyebrow" style="margin-bottom:0.3rem;">白話入選理由</div>' +
              '<ul class="reason-list">' + reasonsHtml + '</ul>' +
            '</div>' +

            '<div class="chip-box">' +
              '<div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;">' +
                '<span class="tag ' + chipTagCls + '"><span class="status-dot ' + chipDotCls + '"></span>' + chipLabel + '</span>' +
                '<span class="num" style="font-size:0.78rem;color:var(--text-secondary);">隔日沖 <strong>' + ndRatio.toFixed(1) + '%</strong> / 當沖 ' + dtRatio.toFixed(1) + '%</span>' +
              '</div>' +
              '<div class="chip-meter" title="紅線標示 15% 隔日沖警戒上限">' +
                '<div class="chip-meter-fill" style="width:' + ndBarWidth.toFixed(1) + '%;background:' + chipBarColor + ';"></div>' +
                '<div class="chip-meter-limit" style="left:50%;"></div>' +
              '</div>' +
              '<div style="font-size:0.77rem;color:var(--text-muted);">' + escapeHtml(chip.note || "") + '</div>' +
            '</div>' +

            '<div class="ref-ladder">' +
              '<div class="ref-cell"><div class="k">突破／頸線參考</div><div class="v num">' + Number(refs.breakout_level || 0).toFixed(2) + '</div></div>' +
              '<div class="ref-cell"><div class="k">MA20 均線支撐</div><div class="v num">' + Number(refs.support_ma20 || 0).toFixed(2) + '</div></div>' +
              '<div class="ref-cell"><div class="k">ATR 風險參考線</div><div class="v num text-down">' + Number(refs.atr_risk_level || 0).toFixed(2) + '</div></div>' +
            '</div>' +
          '</div>' +

          '<div class="pick-footer">' +
            '<span style="font-size:0.74rem;color:var(--text-muted);">客觀公式位階，僅供複盤研究</span>' +
            '<div style="display:flex;gap:0.4rem;">' +
              '<button type="button" class="btn btn-sm btn-preview-ai" data-pick-idx="' + idx + '">' + icons.eye + ' 預覽</button>' +
              '<button type="button" class="btn btn-primary btn-sm btn-copy-ai" data-pick-idx="' + idx + '">' + icons.copy + ' 複製 AI 複盤提示詞</button>' +
            '</div>' +
          '</div>' +
        '</article>'
      );
    }).join("");

    grid.querySelectorAll(".btn-copy-ai").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        const pick = filtered[Number(btn.getAttribute("data-pick-idx"))];
        if (!pick) return;
        try {
          await copyToClipboard(buildAiReviewPrompt(pick, currentReport));
          window.RadarApp.showToast("已複製「" + pick.symbol + " " + pick.name + "」AI 複盤提示詞，可直接貼至 ChatGPT / Gemini");
        } catch (err) {
          window.RadarApp.showToast("無法存取剪貼簿，請點「預覽」手動複製");
        }
      });
    });

    grid.querySelectorAll(".btn-preview-ai").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const pick = filtered[Number(btn.getAttribute("data-pick-idx"))];
        if (pick) openPromptModal(pick);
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
      window.RadarApp.showToast("無法讀取 assets/mock_data.json：" + err.message);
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
      statusEl.textContent = "正在連線 " + target.label + "...";
      try {
        const resp = await fetch(target.url, { cache: "no-store" });
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        const data = await resp.json();
        if (!data || !data.meta) throw new Error("JSON 格式不符合 daily_report 規範");
        renderReport(data, target.label);
        statusEl.textContent = "已成功由「" + target.label + "」載入最新報告。";
        window.RadarApp.showToast("已載入 " + target.label);
        return;
      } catch (err) {
        statusEl.textContent = target.label + " 失敗 (" + err.message + ")，切換備援中...";
      }
    }
    statusEl.textContent = "所有遠端資料源均無法連線，請確認 URL 與 CORS 設定。";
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
        renderReport(data, "本機上傳 (" + file.name + ")");
        window.RadarApp.showToast("已成功載入 " + file.name);
      } catch (err) {
        window.RadarApp.showToast("JSON 解析失敗：" + err.message);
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
      badge.innerHTML = '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>偵測到 Tauri 桌面執行環境，正在檢查本機 Python...</span>';
      switchSourceTab("tauri");
      try {
        const envInfo = await invoke("check_python_env");
        if (envInfo && envInfo.available) {
          badge.innerHTML =
            '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>Tauri 本機橋接就緒 • ' +
            escapeHtml(envInfo.label) + '</span>';
          appendTauriLog("[Env] 偵測到執行環境：" + envInfo.label);
        } else {
          badge.innerHTML =
            '<span class="tag tag-danger"><span class="status-dot dot-danger"></span>' +
            escapeHtml((envInfo && envInfo.label) || "未偵測到可用本機 Python 環境") + '</span>';
        }
      } catch (e) {
        badge.innerHTML = '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>Tauri 桌面執行環境已就緒</span>';
      }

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
          renderReport(JSON.parse(rawJson), "Tauri 本機直連 (output/daily_report.json)");
        }
      } catch (e) {
        loadMockData();
      }
    } else {
      badge.innerHTML = '<span class="tag tag-warn"><span class="status-dot dot-warn"></span>一般瀏覽器預覽模式（執行本機 Python 與讀寫 config.yaml 請使用 Tauri 桌面版）</span>';
      loadMockData();
    }

    async function runTauriMode(mode) {
      const inv = getTauriInvoke();
      const useDemo = document.getElementById("tauri-demo-flag").checked;
      if (!inv) {
        window.RadarApp.showToast("目前為瀏覽器模式，請於 Tauri 桌面版執行本機 Python");
        appendTauriLog("[Preview] python backend/main.py --mode " + mode + (useDemo ? " --demo" : "") + " --json-progress");
        return;
      }
      setTauriProgress(5, "啟動本機 Python 引擎 (" + mode + ")...");
      appendTauriLog(">> mode=" + mode + ", demo=" + useDemo);
      try {
        const resultMsg = await inv("run_python_pipeline", { mode: mode, demo: useDemo });
        setTauriProgress(100, "執行完成");
        appendTauriLog("[Done] " + resultMsg);
        window.RadarApp.showToast("本機 Python 任務執行完成");
        if (mode === "daily") {
          const rawJson = await inv("read_latest_report");
          renderReport(JSON.parse(rawJson), "Tauri 本機直連 (output/daily_report.json)");
        }
      } catch (err) {
        setTauriProgress(0, "執行發生錯誤");
        appendTauriLog("[Error] " + err);
        window.RadarApp.showToast("執行失敗：" + err);
      }
    }

    document.getElementById("btn-tauri-daily").addEventListener("click", function () { runTauriMode("daily"); });
    document.getElementById("btn-tauri-sync").addEventListener("click", function () { runTauriMode("sync"); });
    document.getElementById("btn-tauri-backtest").addEventListener("click", function () { runTauriMode("backtest"); });

    document.getElementById("btn-tauri-load-local").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("瀏覽器模式請改用「本地 JSON」分頁上傳檔案");
        return;
      }
      try {
        const rawJson = await inv("read_latest_report");
        renderReport(JSON.parse(rawJson), "Tauri 本機直連 (output/daily_report.json)");
        window.RadarApp.showToast("已重新載入本地 daily_report.json");
      } catch (err) {
        window.RadarApp.showToast("尚未找到本地報告：" + err);
      }
    });

    document.getElementById("btn-tauri-read-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("請於 Tauri 桌面版讀取本機 config.yaml");
        return;
      }
      try {
        document.getElementById("tauri-config-editor").value = await inv("read_config_yaml");
        window.RadarApp.showToast("已載入 backend/config.yaml");
      } catch (err) {
        window.RadarApp.showToast("讀取失敗：" + err);
      }
    });

    document.getElementById("btn-tauri-save-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) {
        window.RadarApp.showToast("請於 Tauri 桌面版儲存 config.yaml");
        return;
      }
      try {
        await inv("write_config_yaml", { content: document.getElementById("tauri-config-editor").value });
        window.RadarApp.showToast("已儲存 backend/config.yaml");
      } catch (err) {
        window.RadarApp.showToast("儲存失敗：" + err);
      }
    });
  }

  function switchSourceTab(tabName) {
    document.querySelectorAll("[data-source-tab]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-source-tab") === tabName);
    });
    document.querySelectorAll(".source-panel").forEach(function (panel) {
      panel.classList.toggle("hidden", panel.id !== "panel-source-" + tabName);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.getElementById("input-r2-url").value = localStorage.getItem(STORAGE_R2_KEY) || "";
    document.getElementById("input-gas-url").value = localStorage.getItem(STORAGE_GAS_KEY) || "";

    document.querySelectorAll("[data-source-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchSourceTab(btn.getAttribute("data-source-tab"));
      });
    });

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

    document.querySelectorAll("[data-pick-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        activePickFilter = btn.getAttribute("data-pick-filter");
        document.querySelectorAll("[data-pick-filter]").forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        renderPicks();
      });
    });

    document.getElementById("btn-reload-mock").addEventListener("click", loadMockData);
    document.getElementById("btn-fetch-remote").addEventListener("click", loadRemoteWithFailover);

    // Modal wiring
    document.getElementById("btn-close-modal").addEventListener("click", closePromptModal);
    document.getElementById("btn-modal-cancel").addEventListener("click", closePromptModal);
    document.getElementById("prompt-modal").addEventListener("click", function (e) {
      if (e.target === this) closePromptModal();
    });
    document.getElementById("btn-modal-copy").addEventListener("click", async function () {
      try {
        await copyToClipboard(document.getElementById("prompt-modal-text").value);
        window.RadarApp.showToast("已複製 AI 複盤提示詞至剪貼簿");
        closePromptModal();
      } catch (err) {
        window.RadarApp.showToast("剪貼簿複製失敗");
      }
    });

    // Dropzone wiring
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
