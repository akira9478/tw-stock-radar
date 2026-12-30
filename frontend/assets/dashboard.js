/* TW-Stock-Radar Dashboard Controller
 * - Collapsible single-row picks list
 * - Interactive Canvas K-line chart (OHLC + MA5/MA20 + Volume + reference levels + crosshair tooltip)
 * - Static non-interactive PNG share card generator
 * - Poe Divination (擲筊) widget beside AI Review Prompt
 * - Graphical Settings Form <-> config.yaml patcher & Windows Scheduler bridge
 */

(function () {
  const STORAGE_R2_KEY = "tw_radar_r2_url";
  const STORAGE_GAS_KEY = "tw_radar_gas_url";
  const STORAGE_AUTOLOAD_KEY = "tw_radar_remote_autoload";

  let currentReport = null;
  let activePickFilter = "ALL";
  let expandedSymbols = {};
  let poeHistory = {}; // symbol -> { result, label, cls, streak, count }
  let activePoePick = null;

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
  // AI Review Prompt Builder
  // ---------------------------------------------------------------------------
  function buildAiReviewPrompt(pick, report) {
    const meta = (report && report.meta) || {};
    const weather = meta.market_weather || {};
    const chip = pick.chip_analysis || {};
    const refs = pick.reference_levels || {};
    const reasonsText = (pick.reasons || []).map(function (r, idx) {
      return (idx + 1) + ". " + r;
    }).join("\n");
    const rulesText = (pick.trigger_rules || []).map(function (tr) {
      return "  * " + tr.label + "：實際 " + tr.actual + "（門檻 " + tr.threshold + "）";
    }).join("\n");
    const matchedNames = (pick.matched_strategies || []).map(function (ms) {
      return ms.strategy_name + (ms.category ? "（" + ms.category + "）" : "");
    }).join("、");
    const ts = pick.technical_snapshot || {};
    const techLine = ts.ma_alignment
      ? ("均線" + ts.ma_alignment + " / 月線乖離 " + (ts.bias_ma20_pct != null ? ts.bias_ma20_pct + "%" : "—") +
        " / 量比 " + (ts.vol_ratio_5 != null ? ts.vol_ratio_5 + "x" : "—") +
        " / RSI14 " + (ts.rsi14 != null ? ts.rsi14 : "—") +
        " / KD " + (ts.kd_status || "—") +
        " / MACD " + (ts.macd_status || "—") +
        " / K棒 " + (ts.candle_pattern || "—"))
      : "";

    return [
      "請根據以下台股盤後客觀數據，協助整理交易前複盤重點與風險檢查（僅供研究參考）：",
      "",
      "【大盤環境】",
      "- 日期：" + (meta.trade_date || (meta.generated_at || "").slice(0, 10)),
      "- 環境：" + (weather.label || weather.status || "未知") + "（水位上限 " + Math.round(Number(weather.allowed_exposure_pct || 0) * 100) + "%）",
      "",
      "【標的與策略】",
      "- 標的：" + pick.symbol + " " + pick.name,
      "- 方向／符合策略（" + (pick.matched_count || 1) + " 項）：" + (pick.direction === "SHORT" ? "空方" : "多方") + " / " + (matchedNames || pick.strategy_name),
      "- 收盤價：" + pick.close_price + " 元 (" + (Number(pick.change_percent) >= 0 ? "+" : "") + pick.change_percent + "%)",
      "- 歷史勝率參考：" + (Number(pick.backtest_win_rate || 0) * 100).toFixed(1) + "%",
      techLine ? ("- 純價量技術快讀：" + techLine) : "",
      rulesText ? ("- 程式觸發條件明細：\n" + rulesText) : "",
      "- 入選理由：",
      reasonsText || "（無）",
      "",
      "【籌碼】",
      "- 燈號：" + (chip.status || "N/A"),
      "- 三大法人：" + (chip.institutional_net_lots != null ? ((chip.institutional_net_lots >= 0 ? "+" : "") + chip.institutional_net_lots + " 張") : "未取得"),
      "- 當沖比：" + (chip.day_trade_ratio != null ? (Number(chip.day_trade_ratio) * 100).toFixed(1) + "%" : "未取得"),
      "- 集保大戶 400張+（TDCC 週資料）：" + (chip.tdcc_400_plus_pct != null
        ? (Number(chip.tdcc_400_plus_pct).toFixed(1) + "%" +
          (chip.tdcc_400_delta_pct != null ? "（週變動 " + (chip.tdcc_400_delta_pct >= 0 ? "+" : "") + Number(chip.tdcc_400_delta_pct).toFixed(2) + "%）" : "（首週建檔）"))
        : "未取得"),
      "- 券商分點隔日沖：" + (chip.next_day_trader_ratio != null
        ? (Number(chip.next_day_trader_ratio) * 100).toFixed(1) + "%"
        : "未接入分點來源"),
      "- 說明：" + (chip.note || "無"),
      "",
      "【參考位階】",
      "- 突破／頸線：" + (refs.breakout_level != null ? refs.breakout_level : "N/A"),
      "- MA20 支撐：" + (refs.support_ma20 != null ? refs.support_ma20 : "N/A"),
      "- ATR 風險線：" + (refs.atr_risk_level != null ? refs.atr_risk_level : "N/A"),
      "",
      "請分析：1. 型態與量能延續性  2. 籌碼與隔日開盤可能劇本  3. 盈虧比與進場條件  4. 3 項失效停損觀察點。"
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
    document.getElementById("prompt-modal-title").textContent = "AI 複盤提示詞 — " + pick.symbol + " " + pick.name;
    document.getElementById("prompt-modal-text").value = buildAiReviewPrompt(pick, currentReport);
    document.getElementById("prompt-modal").classList.remove("hidden");
  }

  function closePromptModal() {
    document.getElementById("prompt-modal").classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // Poe Divination (擲筊) 3D Widget (Three.js with automatic offline SVG fallback)
  // ---------------------------------------------------------------------------
  function poeSvgFallback(face) {
    if (face === "flat") {
      return (
        '<svg style="width:74px;height:74px;" viewBox="0 0 80 80">' +
          '<path d="M22 14 C48 16, 62 34, 58 56 C55 66, 40 72, 26 66 C38 52, 38 30, 22 14 Z" fill="#f3dfc1" stroke="#b91c1c" stroke-width="3"/>' +
          '<text x="41" y="45" text-anchor="middle" font-size="11" font-weight="700" fill="#7f1d1d">平</text>' +
        '</svg>'
      );
    }
    return (
      '<svg style="width:74px;height:74px;" viewBox="0 0 80 80">' +
        '<path d="M58 14 C32 16, 18 34, 22 56 C25 66, 40 72, 54 66 C42 52, 42 30, 58 14 Z" fill="#dc2626" stroke="#7f1d1d" stroke-width="3"/>' +
        '<text x="39" y="45" text-anchor="middle" font-size="11" font-weight="700" fill="#fef2f2">凸</text>' +
      '</svg>'
    );
  }

  function performPoeToss(pick) {
    const stageEl = document.getElementById("poe-3d-canvas");
    const verdictEl = document.getElementById("poe-verdict");
    const descEl = document.getElementById("poe-desc");
    const streakEl = document.getElementById("poe-streak");

    const f1 = Math.random() < 0.5 ? "flat" : "round";
    const f2 = Math.random() < 0.5 ? "flat" : "round";

    let label, cls, desc;
    if (f1 !== f2) {
      label = "聖筊";
      cls = "sheng";
      desc = "一正一反（一陽一陰），順勢參考，仍請嚴守停損與倉位紀律。";
    } else if (f1 === "flat") {
      label = "笑筊";
      cls = "xiao";
      desc = "兩面皆平（雙陽），盤勢猶豫或訊號未明，可再觀望或縮小部位。";
    } else {
      label = "陰筊";
      cls = "yin";
      desc = "兩面皆凸（雙陰），暫緩出手，保留現金看下一檔。";
    }

    function applyResult() {
      const key = pick.symbol + "_" + pick.direction;
      const prev = poeHistory[key] || { streak: 0, count: 0 };
      const nextStreak = cls === "sheng" ? prev.streak + 1 : 0;
      poeHistory[key] = {
        label: label,
        cls: cls,
        streak: nextStreak,
        count: prev.count + 1
      };

      verdictEl.className = "poe-verdict " + cls;
      verdictEl.textContent = label;
      descEl.textContent = desc;
      streakEl.textContent =
        "本檔已擲 " + poeHistory[key].count + " 次" +
        (nextStreak >= 2 ? " · 連續 " + nextStreak + " 聖筊" : "");

      const rowBadge = document.querySelector('[data-poe-badge="' + key + '"]');
      if (rowBadge) {
        rowBadge.textContent = label + (nextStreak >= 2 ? " x" + nextStreak : "");
        rowBadge.className = "tag " + (cls === "sheng" ? "tag-long" : (cls === "xiao" ? "tag-warn" : ""));
        rowBadge.classList.remove("hidden");
      }
    }

    if (window.RadarPoe3D && stageEl) {
      verdictEl.className = "poe-verdict";
      verdictEl.textContent = "擲筊中...";
      descEl.textContent = "木筊拋起落定中，請稍候...";
      window.RadarPoe3D.toss(stageEl, f1, f2, applyResult).catch(function () {
        // Offline / WebGL unavailable fallback
        stageEl.innerHTML = '<div style="display:flex;gap:1.5rem;align-items:center;">' + poeSvgFallback(f1) + poeSvgFallback(f2) + '</div>';
        applyResult();
      });
    } else if (stageEl) {
      stageEl.innerHTML = '<div style="display:flex;gap:1.5rem;align-items:center;">' + poeSvgFallback(f1) + poeSvgFallback(f2) + '</div>';
      applyResult();
    }
  }

  function openPoeModal(pick) {
    activePoePick = pick;
    document.getElementById("poe-modal-title").textContent = "擲筊問盤勢 — " + pick.symbol + " " + pick.name;
    document.getElementById("poe-modal").classList.remove("hidden");
    requestAnimationFrame(function () { performPoeToss(pick); });
  }

  function closePoeModal() {
    document.getElementById("poe-modal").classList.add("hidden");
  }

  // ---------------------------------------------------------------------------
  // Interactive Canvas K-line Renderer (OHLC + MA5/MA20 + Volume + Ref Lines)
  // ---------------------------------------------------------------------------
  function computeMA(kline, period) {
    const out = new Array(kline.length).fill(null);
    let sum = 0;
    for (let i = 0; i < kline.length; i++) {
      sum += Number(kline[i][4]);
      if (i >= period) sum -= Number(kline[i - period][4]);
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }

  function getThemeColors() {
    const dark = document.documentElement.getAttribute("data-theme") === "dark";
    return {
      bg: dark ? "#12161f" : "#ffffff",
      grid: dark ? "#232a36" : "#e5e9f0",
      text: dark ? "#94a3b8" : "#64748b",
      up: dark ? "#f87171" : "#dc2626",
      down: dark ? "#34d399" : "#059669",
      ma5: dark ? "#60a5fa" : "#2563eb",
      ma20: dark ? "#fbbf24" : "#d97706",
      breakout: dark ? "#38bdf8" : "#0284c7",
      risk: dark ? "#f87171" : "#dc2626",
      crosshair: dark ? "rgba(148,163,184,0.45)" : "rgba(15,23,42,0.3)"
    };
  }

  function drawKlineOnCanvas(canvas, pick, hoverIdx) {
    const kline = pick.kline || [];
    if (!kline.length) return;

    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth || 520;
    const height = canvas.clientHeight || 220;
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const c = getThemeColors();
    const refs = pick.reference_levels || {};

    ctx.fillStyle = c.bg;
    ctx.fillRect(0, 0, width, height);

    const padL = 8, padR = 52, padT = 16, padB = 22;
    const volH = Math.round(height * 0.22);
    const priceH = height - padT - padB - volH - 8;
    const plotW = width - padL - padR;

    let minP = Infinity, maxP = -Infinity, maxV = 1;
    for (let i = 0; i < kline.length; i++) {
      minP = Math.min(minP, kline[i][3]);
      maxP = Math.max(maxP, kline[i][2]);
      maxV = Math.max(maxV, kline[i][5] || 0);
    }
    [refs.breakout_level, refs.support_ma20, refs.atr_risk_level].forEach(function (v) {
      if (v != null && Number(v) > 0) {
        minP = Math.min(minP, Number(v));
        maxP = Math.max(maxP, Number(v));
      }
    });
    const span = Math.max(0.5, maxP - minP);
    minP -= span * 0.06;
    maxP += span * 0.06;

    const yPrice = function (p) {
      return padT + ((maxP - p) / (maxP - minP)) * priceH;
    };
    const stepX = plotW / kline.length;
    const xAt = function (i) { return padL + (i + 0.5) * stepX; };

    // Horizontal grid & price axis
    ctx.strokeStyle = c.grid;
    ctx.lineWidth = 1;
    ctx.font = "10px monospace";
    ctx.fillStyle = c.text;
    for (let g = 0; g <= 3; g++) {
      const pVal = minP + ((maxP - minP) * g) / 3;
      const y = Math.round(yPrice(pVal)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillText(pVal.toFixed(1), width - padR + 5, y + 3);
    }

    // Reference horizontal dashed lines (Breakout & ATR Risk)
    function drawRefLine(val, color, label) {
      if (val == null || Number(val) <= 0) return;
      const y = yPrice(Number(val));
      if (y < padT || y > padT + priceH) return;
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.font = "9px sans-serif";
      ctx.fillText(label, padL + 4, y - 3);
      ctx.restore();
    }
    drawRefLine(refs.breakout_level, c.breakout, "突破");
    drawRefLine(refs.atr_risk_level, c.risk, "風險");

    // Volume bars & Candlesticks
    const volTop = padT + priceH + 8;
    const bodyW = Math.max(2, Math.min(9, stepX * 0.62));
    for (let i = 0; i < kline.length; i++) {
      const bar = kline[i];
      const o = bar[1], h = bar[2], l = bar[3], cl = bar[4], v = bar[5] || 0;
      const isUp = cl >= o;
      const col = isUp ? c.up : c.down;
      const x = xAt(i);

      // Volume
      const vh = (v / maxV) * volH;
      ctx.fillStyle = col;
      ctx.globalAlpha = 0.35;
      ctx.fillRect(x - bodyW / 2, volTop + volH - vh, bodyW, vh);
      ctx.globalAlpha = 1.0;

      // Wick
      ctx.strokeStyle = col;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, yPrice(h));
      ctx.lineTo(x, yPrice(l));
      ctx.stroke();

      // Body
      const yO = yPrice(o), yC = yPrice(cl);
      const topY = Math.min(yO, yC);
      const bH = Math.max(1.5, Math.abs(yC - yO));
      ctx.fillStyle = col;
      ctx.fillRect(x - bodyW / 2, topY, bodyW, bH);
    }

    // MA5 & MA20 overlays
    function drawMA(vals, color) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.3;
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < vals.length; i++) {
        if (vals[i] == null) continue;
        const x = xAt(i), y = yPrice(vals[i]);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    drawMA(computeMA(kline, 5), c.ma5);
    drawMA(computeMA(kline, 20), c.ma20);

    // Date ticks (first, mid, last)
    ctx.fillStyle = c.text;
    ctx.font = "10px monospace";
    const tickIndices = [0, Math.floor(kline.length / 2), kline.length - 1];
    tickIndices.forEach(function (ti) {
      if (!kline[ti]) return;
      const lbl = String(kline[ti][0]).slice(5);
      const tx = Math.min(width - padR - 30, Math.max(padL, xAt(ti) - 14));
      ctx.fillText(lbl, tx, height - 6);
    });

    // Hover crosshair
    if (hoverIdx != null && hoverIdx >= 0 && hoverIdx < kline.length) {
      const x = xAt(hoverIdx);
      const y = yPrice(kline[hoverIdx][4]);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = c.crosshair;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, height - padB);
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.restore();
    }
  }

  function bindInteractiveKline(container, pick) {
    const canvas = container.querySelector("canvas");
    const tip = container.querySelector(".kline-tooltip");
    if (!canvas || !pick.kline || !pick.kline.length) return;

    drawKlineOnCanvas(canvas, pick, null);

    canvas.addEventListener("mousemove", function (e) {
      const rect = canvas.getBoundingClientRect();
      const padL = 8, padR = 52;
      const plotW = Math.max(1, rect.width - padL - padR);
      const relX = e.clientX - rect.left - padL;
      const idx = Math.max(0, Math.min(pick.kline.length - 1, Math.floor((relX / plotW) * pick.kline.length)));
      drawKlineOnCanvas(canvas, pick, idx);
      const b = pick.kline[idx];
      tip.textContent =
        b[0] + "  開 " + b[1] + "  高 " + b[2] + "  低 " + b[3] + "  收 " + b[4] +
        "  量 " + Math.round((b[5] || 0) / 1000).toLocaleString() + "張";
      tip.classList.remove("hidden");
    });

    canvas.addEventListener("mouseleave", function () {
      drawKlineOnCanvas(canvas, pick, null);
      tip.classList.add("hidden");
    });
  }

  function formatWan(num) {
    const val = Number(num || 0) / 10000;
    return new Intl.NumberFormat("zh-TW", { minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(val) + " 萬";
  }

  function renderWaterLevelPanel(report, weather) {
    const wl = report.water_level_panel;
    const pillEl = document.getElementById("weather-status-pill");
    const cardsEl = document.getElementById("wl-summary-cards");
    const tbody = document.getElementById("wl-tbody");
    const foot = document.getElementById("wl-footnote");
    const toggleBtn = document.getElementById("btn-toggle-water-level");

    const statusKey = weather.status || "NEUTRAL";
    const dotClass = statusKey === "BULL" ? "dot-up" : (statusKey === "BEAR" ? "dot-down" : "dot-warn");
    const tagClass = statusKey === "BULL" ? "tag-long" : (statusKey === "BEAR" ? "tag-short" : "tag-warn");
    pillEl.className = "tag " + tagClass;
    pillEl.innerHTML = '<span class="status-dot ' + dotClass + '"></span>' + escapeHtml(weather.label || statusKey);

    const indicators = (wl && Array.isArray(wl.indicators)) ? wl.indicators : [];
    const litCnt = wl ? Number(wl.lit_count || 0) : 0;
    const judgeCnt = wl ? Number(wl.judgeable_count || 0) : 0;
    const taiexClose = wl && wl.taiex_close ? Number(wl.taiex_close) : 0;
    const dist120 = wl && wl.taiex_dist_120d_high_pct != null ? Number(wl.taiex_dist_120d_high_pct) * 100 : null;

    const litColor = litCnt >= 3 ? "var(--danger)" : (litCnt >= 1 ? "var(--warn)" : "var(--text)");

    cardsEl.innerHTML =
      '<div class="wl-box">' +
        '<div class="kpi-label">水位總燈</div>' +
        '<div class="kpi-val num" style="color:' + litColor + ';">' + (judgeCnt > 0 ? (litCnt + ' / ' + judgeCnt) : '—') + '</div>' +
        '<div class="kpi-sub">極端指標數 / 可判定數</div>' +
      '</div>' +
      '<div class="wl-box">' +
        '<div class="kpi-label">加權指數</div>' +
        '<div class="kpi-val num">' + (taiexClose > 0 ? new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 0 }).format(taiexClose) : '—') + '</div>' +
        '<div class="kpi-sub">' + (dist120 !== null ? ('距近 120 日高 ' + dist120.toFixed(1) + '%') : escapeHtml(weather.note || '')) + '</div>' +
      '</div>' +
      '<div class="wl-box">' +
        '<div class="kpi-label">盤勢水位上限</div>' +
        '<div class="kpi-val num">' + Math.round(Number(weather.allowed_exposure_pct || 0.5) * 100) + '%</div>' +
        '<div class="kpi-sub">' + escapeHtml(weather.note || '依月線與季線位階控管') + '</div>' +
      '</div>';

    if (!indicators.length) {
      toggleBtn.classList.add("hidden");
      document.getElementById("wl-detail-wrap").classList.add("hidden");
      return;
    }

    toggleBtn.classList.remove("hidden");
    const isOpen = !document.getElementById("wl-detail-wrap").classList.contains("hidden");
    toggleBtn.textContent = isOpen ? "收合水位指標" : "展開水位指標 (" + indicators.length + ")";

    tbody.innerHTML = indicators.map(function (ind) {
      const pctTxt = ind.percentile != null ? "P" + ind.percentile : "—";
      const statusHtml = ind.is_lit
        ? '<span class="tag tag-danger"><span class="status-dot dot-danger"></span>亮燈</span>'
        : '<span style="color:var(--text-muted);">' + escapeHtml(ind.status_label || "—") + '</span>';
      const valCls = String(ind.latest_display || "").startsWith("+")
        ? "text-up"
        : (String(ind.latest_display || "").startsWith("-") ? "text-down" : "");
      return '<tr>' +
        '<td><span class="wl-layer">' + escapeHtml(ind.layer || "B") + '</span></td>' +
        '<td style="font-weight:500;">' + escapeHtml(ind.name) + '</td>' +
        '<td class="num ' + valCls + '" style="text-align:right;font-weight:600;white-space:nowrap;">' + escapeHtml(ind.latest_display) + '</td>' +
        '<td class="num" style="text-align:right;color:var(--text-muted);">' + pctTxt + '</td>' +
        '<td style="text-align:center;white-space:nowrap;">' + statusHtml + '</td>' +
        '<td class="num" style="text-align:right;color:var(--text-secondary);">' + escapeHtml(ind.hit_display || "—") + '</td>' +
        '<td class="num" style="text-align:right;color:var(--text-muted);">' + escapeHtml(ind.baseline_display || "—") + '</td>' +
      '</tr>';
    }).join("");

    foot.textContent = wl.note || "觀察用，不是交易訊號——亮燈＝指標落在自身歷史風險尾端。";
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
      note: ""
    };

    const metaLine = document.getElementById("report-meta-line");
    const funnel = report.funnel_stats;
    const funnelTxt = funnel
      ? " | 掃描 " + funnel.scanned_count + " ➔ 入選 " + funnel.final_picks_count + " 檔"
      : "";
    metaLine.textContent = sourceLabel + " | " + (meta.trade_date || (meta.generated_at || "").slice(0, 10)) + funnelTxt;

    renderWaterLevelPanel(report, weather);

    const btWrap = document.getElementById("backtest-pill-wrap");
    if (report.backtest_summary && Number(report.backtest_summary.total_trades || 0) > 0) {
      const bt = report.backtest_summary;
      btWrap.innerHTML =
        '<span class="tag num">回測勝率 ' + (Number(bt.win_rate || 0) * 100).toFixed(1) +
        '% | 賺賠比 ' + Number(bt.reward_risk_ratio || 0).toFixed(2) +
        ' | MDD ' + (Number(bt.max_drawdown_pct || 0) * 100).toFixed(1) + '%</span>';
    } else {
      btWrap.innerHTML = "";
    }

    expandedSymbols = {};
    if (report.picks && report.picks.length > 0) {
      expandedSymbols[report.picks[0].symbol + "_" + report.picks[0].direction] = true;
    }

    renderPaperPortfolio(report.paper_portfolio || {}, weather);
    renderPicks();
  }

  function renderPaperPortfolio(pp, weather) {
    const s = pp.summary || {};
    const openList = pp.open_positions || [];
    const pendingList = pp.pending_orders || [];
    const closedList = pp.closed_trades || [];
    const skipList = pp.skipped_logs || [];
    const dq = currentReport && currentReport.decision_queue;

    const totalEq = Number(s.total_equity || 0);
    const cashVal = Number(s.available_cash || 0);
    const mvVal = s.market_value != null ? Number(s.market_value) : Math.max(0, totalEq - cashVal);
    const cashPct = s.cash_pct != null ? Number(s.cash_pct) : (totalEq > 0 ? cashVal / totalEq : 1);
    const mvPct = s.exposure_pct != null ? Number(s.exposure_pct) : (totalEq > 0 ? mvVal / totalEq : 0);
    const leverage = s.leverage != null ? Number(s.leverage) : (totalEq > 0 ? mvVal / totalEq : 0);
    const ddPct = s.drawdown_pct != null ? Number(s.drawdown_pct) : 0;

    // Bucket counts fallback for older JSON reports
    const bCounts = s.bucket_counts || openList.reduce(function (acc, pos) {
      const b = pos.bucket || "momentum";
      acc[b] = (acc[b] || 0) + 1;
      return acc;
    }, { momentum: 0, dip: 0 });
    const compParts = [];
    if (bCounts.momentum) compParts.push("動能 " + bCounts.momentum);
    if (bCounts.dip) compParts.push("低買 " + bCounts.dip);
    if (bCounts.deep_dip) compParts.push("急跌 " + bCounts.deep_dip);
    const compText = compParts.length
      ? compParts.join(" · ")
      : (pendingList.length ? ("空手 · " + pendingList.length + " 筆待成交") : "空手");
    const elecPct = s.electronics_pct != null ? Number(s.electronics_pct) * 100 : null;
    const compSubText = (openList.length > 0 && elecPct !== null && elecPct > 0)
      ? ("電子 " + elecPct.toFixed(0) + "% · 勝率 " + (Number(s.win_rate || 0) * 100).toFixed(0) + "%")
      : ("勝率 " + (Number(s.win_rate || 0) * 100).toFixed(0) + "%");

    const nearStopCnt = s.near_stop_count != null ? Number(s.near_stop_count) : openList.filter(function (p) {
      const d = p.dist_to_stop_pct != null ? Number(p.dist_to_stop_pct) : (p.stop_loss_price > 0 ? (p.current_price - p.stop_loss_price) / p.stop_loss_price : 1);
      return d <= 0.03;
    }).length;

    const mvSubTxt = openList.length > 0
      ? (openList.length + " 檔 · 佔權益 " + (mvPct * 100).toFixed(0) + "%")
      : (pendingList.length > 0 ? ("T+1 排隊 " + pendingList.length + " 筆") : "0 檔 · 佔權益 0%");

    document.getElementById("portfolio-kpis").innerHTML =
      '<div class="kpi-cell"><div class="kpi-label">總權益</div><div class="kpi-val num">' + formatWan(totalEq) + '</div><div class="kpi-sub">已實現 ' + formatSignedTwd(s.realized_pnl) + '</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">現金</div><div class="kpi-val num">' + formatWan(cashVal) + '</div><div class="kpi-sub">佔權益 ' + (cashPct * 100).toFixed(0) + '%</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">市值</div><div class="kpi-val num">' + formatWan(mvVal) + '</div><div class="kpi-sub">' + escapeHtml(mvSubTxt) + '</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">回撤</div><div class="kpi-val num ' + (ddPct < -0.05 ? 'text-down' : '') + '">' + (ddPct * 100).toFixed(1) + '%</div><div class="kpi-sub">相對高點淨值</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">槓桿</div><div class="kpi-val num">' + leverage.toFixed(2) + 'x</div><div class="kpi-sub">市值 ÷ 權益</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">組成</div><div class="kpi-val" style="font-size:1.02rem;">' + escapeHtml(compText) + '</div><div class="kpi-sub">' + escapeHtml(compSubText) + '</div></div>' +
      '<div class="kpi-cell"><div class="kpi-label">距防守 ≤3%</div><div class="kpi-val num" style="color:' + (nearStopCnt > 0 ? 'var(--tw-up)' : 'var(--ok)') + ';">' + nearStopCnt + ' 檔</div><div class="kpi-sub">停損預警</div></div>';

    const expPct = Math.min(100, Math.max(0, mvPct * 100));
    const capPct = Math.min(100, Math.max(0, Number(weather.allowed_exposure_pct || 0.8) * 100));
    document.getElementById("exposure-current-txt").textContent = expPct.toFixed(1) + "%";
    document.getElementById("exposure-cap-txt").textContent = capPct.toFixed(0) + "%";
    document.getElementById("exposure-bar-fill").style.width = expPct + "%";
    document.getElementById("exposure-cap-marker").style.left = capPct + "%";

    document.getElementById("count-open").textContent = pendingList.length
      ? (openList.length + " · " + pendingList.length + "待")
      : String(openList.length);
    document.getElementById("count-closed").textContent = String(closedList.length);
    document.getElementById("count-skipped").textContent = String(skipList.length);

    const openEl = document.getElementById("ledger-open");
    let openHtml = "";

    if (openList.length) {
      openHtml +=
        '<table><thead><tr>' +
          '<th>代號</th><th>名稱</th><th>桶</th><th>策略</th><th>進場日</th>' +
          '<th style="text-align:right;">進場價</th><th style="text-align:right;">現價</th>' +
          '<th style="text-align:right;">市值</th><th style="text-align:right;">佔權益</th>' +
          '<th style="text-align:right;">未實現</th><th style="text-align:right;">防守價</th><th style="text-align:right;">距防守</th>' +
        '</tr></thead><tbody>' +
        openList.map(function (pos, i) {
          const mv = pos.market_value != null ? Number(pos.market_value) : Number(pos.current_price) * Number(pos.shares || 0);
          const wt = pos.equity_weight_pct != null ? Number(pos.equity_weight_pct) : (totalEq > 0 ? mv / totalEq : 0);
          const stopP = Number(pos.stop_loss_price || 0);
          const dist = pos.dist_to_stop_pct != null ? Number(pos.dist_to_stop_pct) : (stopP > 0 ? (Number(pos.current_price) - stopP) / stopP : null);
          const distWarn = dist !== null && dist <= 0.03;
          const bLabel = pos.bucket_label || (pos.bucket === "dip" ? "低買" : "動能");
          const bCls = bLabel === "低買" ? "tag-accent" : "tag-long";
          return (
            '<tr class="pos-row-clickable" data-pos-idx="' + i + '">' +
              '<td class="num" style="font-weight:700;">' + escapeHtml(pos.symbol) + '</td>' +
              '<td style="font-weight:600;white-space:nowrap;">' + escapeHtml(pos.name) + '</td>' +
              '<td><span class="tag ' + bCls + '">' + escapeHtml(bLabel) + '</span></td>' +
              '<td style="color:var(--text-secondary);white-space:nowrap;">' + escapeHtml(pos.strategy_name) + '</td>' +
              '<td class="num" style="color:var(--text-muted);white-space:nowrap;">' + escapeHtml(pos.entry_date) + '</td>' +
              '<td class="num" style="text-align:right;">' + Number(pos.entry_price).toFixed(2) + '</td>' +
              '<td class="num" style="text-align:right;font-weight:700;">' + Number(pos.current_price).toFixed(2) + '</td>' +
              '<td class="num" style="text-align:right;white-space:nowrap;">' + formatWan(mv) + '</td>' +
              '<td class="num" style="text-align:right;">' + (wt * 100).toFixed(1) + '%</td>' +
              '<td class="num ' + pnlClass(pos.unrealized_pnl) + '" style="text-align:right;font-weight:700;">' + window.RadarApp.formatPct(pos.unrealized_pnl_pct, true) + '</td>' +
              '<td class="num" style="text-align:right;">' + (stopP > 0 ? stopP.toFixed(2) : '—') + '</td>' +
              '<td class="num" style="text-align:right;font-weight:700;color:' + (distWarn ? 'var(--tw-up)' : 'var(--text-secondary)') + ';">' +
                (dist !== null ? ((dist >= 0 ? "+" : "") + (dist * 100).toFixed(1) + "%") : "—") +
              '</td>' +
            '</tr>' +
            '<tr class="pos-reason-row hidden" data-pos-reason="' + i + '">' +
              '<td colspan="12"><div class="audit-note"><strong>買進原因（' + Number(pos.shares || 0).toLocaleString() + ' 股）：</strong>' + escapeHtml(pos.entry_reason) + '</div></td>' +
            '</tr>'
          );
        }).join("") +
        '</tbody></table>';
    }

    if (pendingList.length) {
      openHtml +=
        '<div style="padding:0.75rem 1rem 0.45rem;border-top:' + (openList.length ? '1px solid var(--border)' : 'none') + ';background:var(--bg-subtle);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.4rem;">' +
          '<div style="display:flex;align-items:center;gap:0.45rem;">' +
            '<span class="tag tag-warn">待下個交易日開盤撮合</span>' +
            '<strong style="font-size:0.84rem;">T+1 排隊委託（' + pendingList.length + ' 筆）</strong>' +
          '</div>' +
          '<span style="font-size:0.74rem;color:var(--text-muted);">下個交易日盤後執行更新時自動依開盤價成交（開盤漲停鎖死則取消）</span>' +
        '</div>' +
        '<table><thead><tr>' +
          '<th>委託</th><th>標的</th><th>桶</th><th>策略</th><th>訊號日</th>' +
          '<th style="text-align:right;">預計金額</th><th style="text-align:right;">預設防守價</th><th>排隊原因</th>' +
        '</tr></thead><tbody>' +
        pendingList.map(function (ord) {
          const isSell = String(ord.action || "BUY").toUpperCase() === "SELL";
          const actTag = isSell
            ? '<span class="tag tag-short">賣出排隊</span>'
            : '<span class="tag tag-ok">買進排隊</span>';
          const bLabel = ord.bucket_label || (ord.bucket === "dip" ? "低買" : "動能");
          const bCls = bLabel === "低買" ? "tag-accent" : "tag-long";
          const allocVal = Number(ord.target_allocation || 0);
          const stopP = Number(ord.stop_loss_price || 0);
          return '<tr>' +
            '<td style="white-space:nowrap;">' + actTag + '</td>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(ord.symbol) + ' ' + escapeHtml(ord.name) + '</strong></td>' +
            '<td><span class="tag ' + bCls + '">' + escapeHtml(bLabel) + '</span></td>' +
            '<td style="color:var(--text-secondary);white-space:nowrap;">' + escapeHtml(ord.strategy_name) + '</td>' +
            '<td class="num" style="color:var(--text-muted);white-space:nowrap;">' + escapeHtml(ord.signal_date) + '</td>' +
            '<td class="num" style="text-align:right;white-space:nowrap;">' + (isSell ? "平倉" : (allocVal > 0 ? formatWan(allocVal) : "—")) + '</td>' +
            '<td class="num" style="text-align:right;">' + (stopP > 0 ? stopP.toFixed(2) : "—") + '</td>' +
            '<td style="font-size:0.8rem;color:var(--text-secondary);">' + escapeHtml(ord.reason) + '</td>' +
          '</tr>';
        }).join("") +
        '</tbody></table>';
    }

    if (!openList.length && !pendingList.length) {
      const execHint = s.execution_mode === "T_CLOSE"
        ? "當日收盤價撮合"
        : "T+1 開盤價撮合（首日訊號會於下個交易日盤後成交）";
      const policyHint = dq && dq.policy_note ? ("目前" + dq.policy_note) : "";
      openHtml =
        '<div style="padding:1.2rem 1rem;color:var(--text-muted);text-align:center;">' +
          '<div style="color:var(--text-secondary);font-weight:600;margin-bottom:0.25rem;">目前空手，且無待成交排隊委託。</div>' +
          '<div style="font-size:0.78rem;">' + escapeHtml(policyHint ? (policyHint + " · " + execHint) : execHint) + '</div>' +
        '</div>';
    }

    openEl.innerHTML = openHtml;
    openEl.querySelectorAll(".pos-row-clickable").forEach(function (tr) {
      tr.addEventListener("click", function () {
        const idx = tr.getAttribute("data-pos-idx");
        const rRow = openEl.querySelector('[data-pos-reason="' + idx + '"]');
        if (rRow) rRow.classList.toggle("hidden");
      });
    });

    const closedEl = document.getElementById("ledger-closed");
    closedEl.innerHTML = !closedList.length
      ? '<div style="padding:1.1rem;color:var(--text-muted);text-align:center;">尚無平倉紀錄。</div>'
      : '<table><thead><tr><th>標的</th><th>持有期間</th><th>買賣價</th><th>淨損益</th><th>進出原因</th></tr></thead><tbody>' +
        closedList.map(function (tr) {
          return '<tr>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(tr.symbol) + ' ' + escapeHtml(tr.name) + '</strong></td>' +
            '<td class="num" style="white-space:nowrap;">' + escapeHtml(tr.entry_date) + '<br/>➔ ' + escapeHtml(tr.exit_date) + '</td>' +
            '<td class="num" style="white-space:nowrap;">' + Number(tr.entry_price).toFixed(2) + ' ➔ ' + Number(tr.exit_price).toFixed(2) + '</td>' +
            '<td class="num ' + pnlClass(tr.net_pnl) + '" style="font-weight:700;white-space:nowrap;">' + formatSignedTwd(tr.net_pnl) + '</td>' +
            '<td><div class="audit-note"><strong>進：</strong>' + escapeHtml(tr.entry_reason) + '</div><div class="audit-note exit"><strong>出：</strong>' + escapeHtml(tr.exit_reason) + '</div></td>' +
          '</tr>';
        }).join("") + '</tbody></table>';

    const skipEl = document.getElementById("ledger-skipped");
    skipEl.innerHTML = !skipList.length
      ? '<div style="padding:1.1rem;color:var(--text-muted);text-align:center;">近期無跳過紀錄。</div>'
      : '<table><thead><tr><th>日期</th><th>標的</th><th>策略</th><th>跳過原因</th></tr></thead><tbody>' +
        skipList.map(function (sk) {
          return '<tr>' +
            '<td class="num" style="white-space:nowrap;">' + escapeHtml(sk.date) + '</td>' +
            '<td style="white-space:nowrap;"><strong>' + escapeHtml(sk.symbol) + ' ' + escapeHtml(sk.name) + '</strong></td>' +
            '<td style="white-space:nowrap;"><span class="tag">' + escapeHtml(sk.strategy_name) + '</span></td>' +
            '<td><div class="audit-note skip">' + escapeHtml(sk.skip_reason) + '</div></td>' +
          '</tr>';
        }).join("") + '</tbody></table>';
  }

  function getFilteredPicks() {
    const picks = (currentReport && currentReport.picks) || [];
    return picks.filter(function (p) {
      if (activePickFilter === "ACTIONABLE") return p.decision_status === "ACTIONABLE";
      if (activePickFilter === "LONG") return p.direction === "LONG";
      if (activePickFilter === "SHORT") return p.direction === "SHORT";
      if (activePickFilter === "HEALTHY") return (p.chip_analysis && p.chip_analysis.status) === "HEALTHY";
      return true;
    });
  }

  function renderQueueSummary() {
    const qCards = document.getElementById("queue-summary-cards");
    const qFooter = document.getElementById("queue-policy-footer");
    const dq = currentReport && currentReport.decision_queue;
    const allPicks = (currentReport && currentReport.picks) || [];
    const openCnt = (currentReport && currentReport.paper_portfolio && currentReport.paper_portfolio.open_positions)
      ? currentReport.paper_portfolio.open_positions.length : 0;

    if (!dq) {
      qCards.innerHTML = "";
      qFooter.classList.add("hidden");
      return;
    }

    qCards.innerHTML =
      '<div class="wl-box">' +
        '<div class="kpi-label">候選</div>' +
        '<div class="kpi-val num">' + Number(dq.candidate_count || allPicks.length) + '</div>' +
        '<div class="kpi-sub">動能與低買雙軌聯集</div>' +
      '</div>' +
      '<div class="wl-box">' +
        '<div class="kpi-label">今日可進場</div>' +
        '<div class="kpi-val num" style="color:' + (dq.actionable_count > 0 ? 'var(--ok)' : 'var(--text)') + ';">' + Number(dq.actionable_count || 0) + '</div>' +
        '<div class="kpi-sub">依名額與槽數過濾</div>' +
      '</div>' +
      '<div class="wl-box">' +
        '<div class="kpi-label">可持有槽位</div>' +
        '<div class="kpi-val num">' + Number(dq.max_slots || 8) + ' 檔</div>' +
        '<div class="kpi-sub">目前持有 ' + Number(dq.held_count != null ? dq.held_count : openCnt) + ' 檔</div>' +
      '</div>';

    const chCounts = dq.channel_counts || {};
    const chTxt = Object.keys(chCounts).map(function (k) { return k + " " + chCounts[k]; }).join(" · ");
    qFooter.innerHTML =
      '<div><strong>盤勢政策：</strong>' + escapeHtml(dq.policy_note || "") + '</div>' +
      (chTxt ? '<div><strong>通道採納數：</strong>' + escapeHtml(chTxt) + '</div>' : '');
    qFooter.classList.remove("hidden");
  }

  function updateToggleAllLabel(filtered) {
    const btn = document.getElementById("btn-toggle-all-picks");
    if (!btn) return;
    const allOpen = filtered.length > 0 && filtered.every(function (p) {
      return Boolean(expandedSymbols[p.symbol + "_" + p.direction]);
    });
    btn.textContent = allOpen ? "全部收合" : "全部展開";
  }

  function renderPicks() {
    renderQueueSummary();
    const listEl = document.getElementById("picks-list");
    const filtered = getFilteredPicks();
    updateToggleAllLabel(filtered);

    if (!filtered.length) {
      const notice = currentReport && currentReport.funnel_stats && currentReport.funnel_stats.notice;
      const msg = notice
        ? '<strong style="display:block;margin-bottom:0.25rem;color:var(--warn);">尚未補齊歷史 K 線</strong>' + escapeHtml(notice)
        : "目前篩選條件下無入選標的。";
      listEl.innerHTML = '<div style="padding:1.4rem;text-align:center;color:var(--text-secondary);">' + msg + '</div>';
      return;
    }

    const icons = window.RadarApp.icons;

    listEl.innerHTML = filtered.map(function (pick, idx) {
      const rowKey = pick.symbol + "_" + pick.direction;
      const isExpanded = Boolean(expandedSymbols[rowKey]);
      const isLong = pick.direction !== "SHORT";
      const chip = pick.chip_analysis || {};
      const chipStatus = chip.status || "UNKNOWN";
      const chipTagCls = chipStatus === "HEALTHY"
        ? "tag-ok"
        : (chipStatus === "DANGER" ? "tag-danger" : (chipStatus === "CAUTION" ? "tag-warn" : ""));
      const chipDotCls = chipStatus === "HEALTHY"
        ? "dot-ok"
        : (chipStatus === "DANGER" ? "dot-danger" : (chipStatus === "CAUTION" ? "dot-warn" : "dot-accent"));
      const chipLabel = chipStatus === "HEALTHY"
        ? "籌碼健康"
        : (chipStatus === "DANGER"
          ? "隔日沖／當沖警戒"
          : (chipStatus === "CAUTION"
            ? "籌碼留意"
            : (chipStatus === "NEUTRAL" ? "籌碼中性" : "無籌碼資料")));
      const chipBarColor = chipStatus === "HEALTHY"
        ? "var(--ok)"
        : (chipStatus === "DANGER" ? "var(--danger)" : (chipStatus === "CAUTION" ? "var(--warn)" : "var(--text-dim)"));

      const hasBranchRatio = chip.next_day_trader_ratio !== null && chip.next_day_trader_ratio !== undefined;
      const hasDtRatio = chip.day_trade_ratio !== null && chip.day_trade_ratio !== undefined && Number(chip.day_trade_ratio) > 0;
      const hasInst =
        chip.institutional_net_lots !== null &&
        chip.institutional_net_lots !== undefined &&
        (Number(chip.institutional_net_lots) !== 0 ||
          Number(chip.foreign_net_lots || 0) !== 0 ||
          Number(chip.trust_net_lots || 0) !== 0 ||
          Number(chip.dealer_net_lots || 0) !== 0);
      const hasTdcc = chip.tdcc_400_plus_pct !== null && chip.tdcc_400_plus_pct !== undefined;

      const ndRatio = hasBranchRatio ? Number(chip.next_day_trader_ratio) * 100 : null;
      const dtRatio = hasDtRatio ? Number(chip.day_trade_ratio) * 100 : null;

      // Build strictly separated 4-slot chip panel:
      // (1) 三大法人, (2) 當沖佔比, (3) 集保大戶 400張+ (TDCC 免費週資料), (4) 券商分點隔日沖
      const instValHtml = hasInst
        ? '<div class="v num ' + pnlClass(chip.institutional_net_lots) + '">' + (Number(chip.institutional_net_lots) >= 0 ? "+" : "") + Number(chip.institutional_net_lots).toLocaleString() + ' 張</div>' +
          (chip.foreign_net_lots != null || chip.trust_net_lots != null
            ? '<div class="sub num">外 ' + (Number(chip.foreign_net_lots || 0) >= 0 ? "+" : "") + Number(chip.foreign_net_lots || 0) + ' / 投 ' + (Number(chip.trust_net_lots || 0) >= 0 ? "+" : "") + Number(chip.trust_net_lots || 0) + '</div>'
            : '<div class="sub">交易所三大法人</div>')
        : '<div class="v" style="color:var(--text-muted);">未取得</div><div class="sub">無今日法人資料</div>';

      const dtValHtml = hasDtRatio
        ? '<div class="v num" style="color:' + (dtRatio >= 50 ? 'var(--danger)' : (dtRatio >= 35 ? 'var(--warn)' : 'var(--text)')) + ';">' + dtRatio.toFixed(1) + '%</div><div class="sub">交易所當沖比</div>'
        : '<div class="v" style="color:var(--text-muted);">未取得</div><div class="sub">無今日當沖資料</div>';

      let tdccValHtml = '<div class="v" style="color:var(--text-muted);">未取得</div><div class="sub">尚無集保週資料</div>';
      if (hasTdcc) {
        const p400 = Number(chip.tdcc_400_plus_pct);
        const p1000 = chip.tdcc_1000_plus_pct != null ? Number(chip.tdcc_1000_plus_pct) : null;
        const d400 = chip.tdcc_400_delta_pct != null ? Number(chip.tdcc_400_delta_pct) : null;
        const deltaBadge = d400 !== null
          ? ' <span class="num ' + pnlClass(d400) + '" style="font-size:0.75rem;">(' + (d400 >= 0 ? "+" : "") + d400.toFixed(2) + '%)</span>'
          : '';
        const subParts = [];
        if (p1000 !== null) subParts.push("千張 " + p1000.toFixed(1) + "%");
        if (d400 === null) subParts.push("首週建檔");
        else if (chip.tdcc_date) subParts.push("週報 " + String(chip.tdcc_date).slice(5));
        tdccValHtml =
          '<div class="v num">' + p400.toFixed(1) + '%' + deltaBadge + '</div>' +
          '<div class="sub">' + escapeHtml(subParts.join(" · ") || "TDCC 週資料") + '</div>';
      }

      const branchValHtml = hasBranchRatio
        ? '<div class="v num" style="color:' + (ndRatio >= 15 ? 'var(--danger)' : (ndRatio >= 9 ? 'var(--warn)' : 'var(--ok)')) + ';">' + ndRatio.toFixed(1) + '%</div>' +
          '<div class="sub">' + (chip.data_source === "mock" ? "模擬五維分點" : (chip.data_source === "broker_web" ? "公開五維分點" : "分點隔日沖佔比")) + '</div>'
        : '<div class="v" style="color:var(--text-muted);">未接入</div><div class="sub">可於設定切換公開五維分點</div>';

      const branchBarHtml = hasBranchRatio
        ? '<div class="chip-meter" title="紅線標示 15% 隔日沖警戒上限"><div class="chip-meter-fill" style="width:' + Math.min(100, (ndRatio / 30) * 100).toFixed(1) + '%;background:' + chipBarColor + ';"></div><div class="chip-meter-limit" style="left:50%;"></div></div>'
        : '';

      // 5-Pillar Broker Branch Portrait (隔日沖行為 / 當沖分點 / 波段主力 / 地緣分點 / 散戶指標)
      let branchPortraitHtml = "";
      const bp = chip.branch_profile || null;
      if (bp) {
        const ndObj = bp.next_day || {};
        const ndFlagged = Array.isArray(ndObj.flagged) ? ndObj.flagged : [];
        const ndExon = Array.isArray(ndObj.exonerated) ? ndObj.exonerated : [];
        const ndDetail = ndFlagged.length
          ? ndFlagged.slice(0, 2).map(function (x) {
              return escapeHtml(x.branch_name) + ' (+' + Number(x.net_lots || 0).toLocaleString() + '張 · ' + escapeHtml(x.tag || "") + ')';
            }).join("<br>")
          : (ndExon.length
            ? escapeHtml(ndExon[0].branch_name + "：" + ndExon[0].note)
            : "無高危隔日沖鎖單");

        const intraList = Array.isArray((bp.intraday || {}).active_branches) ? bp.intraday.active_branches : [];
        const intraDetail = intraList.length
          ? intraList.slice(0, 2).map(function (x) {
              return escapeHtml(x.branch_name) + ' <span class="num">(沖 ' + Number(x.matched_lots || 0).toLocaleString() + '張 / ' + Number(x.round_trip_pct || 0).toFixed(0) + '%)</span>';
            }).join("<br>")
          : "前 15 大無顯著高週轉當沖分點";

        const swObj = bp.swing_main || {};
        const fmtC = function (v) {
          if (v === null || v === undefined) return "—";
          const n = Number(v) * 100;
          return '<span class="num ' + pnlClass(n) + '">' + (n >= 0 ? "+" : "") + n.toFixed(1) + '%</span>';
        };
        const accList = Array.isArray(swObj.accumulators) ? swObj.accumulators : [];
        const accTxt = accList.length
          ? accList.slice(0, 2).map(function (a) { return escapeHtml(a.branch_name); }).join("、")
          : "無明顯跨期連買分點";
        const swDetail =
          '<strong>' + escapeHtml(swObj.label || "—") + '</strong>（1D ' + fmtC(swObj.concentration_1d) + ' / 5D ' + fmtC(swObj.concentration_5d) + ' / 20D ' + fmtC(swObj.concentration_20d) + '）<br>' +
          '<span style="color:var(--text-muted);">連買主力：' + accTxt + '</span>';

        const geoObj = bp.geo || {};
        const gBuy = Array.isArray(geoObj.buyers) ? geoObj.buyers : [];
        const gSell = Array.isArray(geoObj.sellers) ? geoObj.sellers : [];
        const locPrefix = geoObj.company_location
          ? escapeHtml(geoObj.company_location) + (geoObj.is_taipei_core ? "（雙北核心區）" : "")
          : "未建檔";
        const geoParts = [];
        if (gBuy.length) geoParts.push('<span class="text-up">買：' + gBuy.slice(0, 2).map(function (g) { return escapeHtml(g.branch_name) + ' (' + (g.net_lots >= 0 ? '+' : '') + g.net_lots + '張)'; }).join("、") + '</span>');
        if (gSell.length) geoParts.push('<span class="text-down">賣：' + gSell.slice(0, 2).map(function (g) { return escapeHtml(g.branch_name) + ' (' + g.net_lots + '張)'; }).join("、") + '</span>');
        const geoDetail = '<span style="color:var(--text-muted);">' + locPrefix + '</span><br>' + (geoParts.length ? geoParts.join(" · ") : "前 15 大無同區地緣上榜");

        const retObj = bp.retail || {};
        const rLvl = String(retObj.level || "NEUTRAL");
        const rBadgeCls = rLvl === "CAUTION_BUY" ? "tag-danger" : (rLvl === "WATCH_BUY" ? "tag-warn" : (rLvl === "WASH_OUT" ? "tag-ok" : ""));
        const rIcon = rLvl === "CAUTION_BUY" ? "⚠ " : (rLvl === "WATCH_BUY" ? "● " : (rLvl === "WASH_OUT" ? "✓ " : ""));
        const retDetail =
          '<span class="tag ' + rBadgeCls + '" style="margin-bottom:0.2rem;">' + rIcon + escapeHtml(retObj.label || "中性") + '</span><br>' +
          '<span style="color:var(--text-muted);">' + escapeHtml(retObj.note || "") + '</span>';

        const clusterAlerts = Array.isArray(bp.cluster_alerts) ? bp.cluster_alerts : [];
        const clusterHtml = clusterAlerts.length
          ? '<div style="display:flex;flex-wrap:wrap;gap:0.35rem;margin-bottom:0.45rem;">' +
              clusterAlerts.map(function (ca) {
                const cCls = ca.level === "WARN" ? "tag-warn" : (ca.level === "POSITIVE" ? "tag-ok" : "");
                const prefix = ca.level === "WARN" ? "[注意] " : "";
                return '<span class="tag ' + cCls + '" title="' + escapeHtml(ca.note || "") + '">' + prefix + escapeHtml(ca.label || "") + '</span>';
              }).join("") +
            '</div>'
          : '';

        branchPortraitHtml =
          '<div class="branch-portrait-box">' +
            '<div class="branch-portrait-head">五維分點畫像（1D / 5D / 20D ＋ 本股行為驗證）</div>' +
            clusterHtml +
            '<div class="branch-portrait-grid">' +
              '<div class="bp-cell"><div class="k">1. 隔日沖（行為驗證）</div><div class="v">' + ndDetail + '</div></div>' +
              '<div class="bp-cell"><div class="k">2. 當沖分點</div><div class="v">' + intraDetail + '</div></div>' +
              '<div class="bp-cell"><div class="k">3. 波段主力與集中度</div><div class="v">' + swDetail + '</div></div>' +
              '<div class="bp-cell"><div class="k">4. 地緣分點</div><div class="v">' + geoDetail + '</div></div>' +
              '<div class="bp-cell bp-cell-wide"><div class="k">5. 散戶指標注意（國泰-敦南等）</div><div class="v">' + retDetail + '</div></div>' +
            '</div>' +
          '</div>';
      }

      const refs = pick.reference_levels || {};
      const chg = Number(pick.change_percent || 0);
      const chgSign = chg > 0 ? "+" : "";
      const reasonsHtml = (pick.reasons || []).map(function (r) { return "<li>" + escapeHtml(r) + "</li>"; }).join("");

      const tvExchange = String(pick.market || "TWSE").toUpperCase() === "TPEX" ? "TPEX" : "TWSE";
      const tvUrl = "https://www.tradingview.com/chart/?symbol=" + tvExchange + ":" + encodeURIComponent(pick.symbol);

      const poeState = poeHistory[rowKey];
      const poeBadgeHtml = poeState
        ? '<span data-poe-badge="' + escapeHtml(rowKey) + '" class="tag ' + (poeState.cls === "sheng" ? "tag-long" : (poeState.cls === "xiao" ? "tag-warn" : "")) + '">' +
            escapeHtml(poeState.label) + (poeState.streak >= 2 ? " x" + poeState.streak : "") + '</span>'
        : '<span data-poe-badge="' + escapeHtml(rowKey) + '" class="tag hidden"></span>';

      const hasKline = Array.isArray(pick.kline) && pick.kline.length >= 5;
      const klineHtml = hasKline
        ? '<div class="kline-wrap" data-kline-idx="' + idx + '">' +
            '<div class="kline-header">' +
              '<div class="kline-legend">' +
                '<strong>近 ' + pick.kline.length + ' 日 K 線</strong>' +
                '<span style="color:var(--accent);">— MA5</span>' +
                '<span style="color:var(--warn);">— MA20</span>' +
              '</div>' +
              '<a href="' + tvUrl + '" target="_blank" rel="noopener noreferrer" class="btn btn-ghost btn-sm" style="padding:0.15rem 0.45rem;font-size:0.74rem;">TradingView ' + icons.external + '</a>' +
            '</div>' +
            '<div class="kline-canvas-box">' +
              '<canvas></canvas>' +
              '<div class="kline-tooltip hidden"></div>' +
            '</div>' +
          '</div>'
        : '<div class="kline-wrap" style="text-align:center;padding:1.4rem;">' +
            '<div style="font-size:0.82rem;color:var(--text-muted);margin-bottom:0.55rem;">此份報告未附帶歷史 K 線序列（新版重新執行選股後將自動內建圖表）。</div>' +
            '<a href="' + tvUrl + '" target="_blank" rel="noopener noreferrer" class="btn btn-sm">前往 TradingView 檢視 K 線 ' + icons.external + '</a>' +
          '</div>';

      const bLabel = pick.bucket_label || (pick.direction === "SHORT" ? "空方" : "動能");
      const bCls = (bLabel === "低買" || bLabel === "急跌") ? "tag-accent" : (bLabel === "空方" ? "tag-short" : "tag-long");
      const stratCatFallback = {
        momentum_breakout: "價量突破",
        bollinger_squeeze: "波動突破",
        ma_convergence_breakout: "均線糾結",
        sector_ignition: "產業點火",
        pullback_ma: "均線趨勢",
        ma60_reclaim: "季線收復",
        macd_kd_turn_long: "指標共振",
        oversold_dip_rebound: "急跌反彈",
        trust_buy_safe: "法人籌碼",
        breakdown_volume: "破線轉弱",
        bear_ma20_rejection: "均線反壓",
        failed_breakout_short: "假突破轉弱",
        next_day_limit_up_watch: "分點警戒"
      };
      const stratCat = pick.strategy_category || stratCatFallback[pick.strategy_id] || "";
      const matchedList = Array.isArray(pick.matched_strategies) && pick.matched_strategies.length
        ? pick.matched_strategies
        : [{ strategy_id: pick.strategy_id, strategy_name: pick.strategy_name, category: stratCat }];
      const matchedCount = Number(pick.matched_count || matchedList.length || 1);
      const multiMatchBadge = matchedCount >= 2
        ? '<span class="tag tag-accent num" title="同時觸發多個同向策略條件">符合 ' + matchedCount + ' 項條件</span>'
        : '';

      const triggerRules = Array.isArray(pick.trigger_rules) ? pick.trigger_rules : [];
      const triggerBoxHtml =
        '<div class="trigger-box">' +
          '<div class="trigger-head">' +
            '<span style="font-size:0.75rem;font-weight:700;color:var(--text);">觸發條件拆解（符合 ' + matchedCount + ' 項策略）</span>' +
            '<div style="display:flex;gap:0.3rem;flex-wrap:wrap;">' +
              matchedList.map(function (ms) {
                const c = ms.category || stratCatFallback[ms.strategy_id] || "";
                return '<span class="tag">' + escapeHtml(ms.strategy_name) + (c ? ' · ' + escapeHtml(c) : '') + '</span>';
              }).join("") +
            '</div>' +
          '</div>' +
          (triggerRules.length
            ? '<div class="trigger-rules-list">' +
                triggerRules.map(function (tr) {
                  return '<div class="trigger-rule-item">' +
                    '<div class="rk"><span class="status-dot dot-ok"></span>' + escapeHtml(tr.label || "") + '</div>' +
                    '<div class="rv num">' + escapeHtml(tr.actual || "—") + '</div>' +
                    '<div class="rt">門檻：' + escapeHtml(tr.threshold || "") + '</div>' +
                  '</div>';
                }).join("") +
              '</div>'
            : '<div style="font-size:0.76rem;color:var(--text-muted);">新版重新執行選股後，此區將列出每個觸發指標的實際數值與門檻。</div>') +
        '</div>';

      const ts = pick.technical_snapshot || null;
      const techSnapHtml = ts
        ? '<div class="tech-snap-grid">' +
            '<div class="tech-snap-cell"><div class="k">均線結構</div><div class="v">' + escapeHtml(ts.ma_alignment || "—") + '</div></div>' +
            '<div class="tech-snap-cell"><div class="k">月線乖離</div><div class="v num ' + (ts.bias_ma20_pct != null ? pnlClass(ts.bias_ma20_pct) : "") + '">' + (ts.bias_ma20_pct != null ? ((ts.bias_ma20_pct >= 0 ? "+" : "") + Number(ts.bias_ma20_pct).toFixed(1) + "%") : "—") + '</div></div>' +
            '<div class="tech-snap-cell"><div class="k">5 日量比</div><div class="v num">' + (ts.vol_ratio_5 != null ? (Number(ts.vol_ratio_5).toFixed(2) + "x") : "—") + '</div></div>' +
            '<div class="tech-snap-cell"><div class="k">RSI (14)</div><div class="v num">' + (ts.rsi14 != null ? Number(ts.rsi14).toFixed(1) : "—") + '</div></div>' +
            '<div class="tech-snap-cell"><div class="k">KD (9,3,3)</div><div class="v">' + escapeHtml(ts.kd_status || "—") + (ts.kd_k != null ? (' <span class="num" style="font-weight:500;color:var(--text-muted);">' + Number(ts.kd_k).toFixed(0) + '</span>') : '') + '</div></div>' +
            '<div class="tech-snap-cell"><div class="k">MACD / K 棒</div><div class="v">' + escapeHtml(ts.macd_status || "—") + (ts.candle_pattern ? (' · ' + escapeHtml(ts.candle_pattern)) : '') + '</div></div>' +
          '</div>'
        : '';

      const refLabels = isLong
        ? { k1: "突破／壓力", k2: "MA20 支撐", k3: "ATR 停損參考" }
        : { k1: "跌破／壓力", k2: "MA20 反壓", k3: "ATR 止損參考" };

      const dTags = Array.isArray(pick.decision_tags) && pick.decision_tags.length ? pick.decision_tags : [];
      const dTagsHtml = dTags.map(function (t) {
        const cls = t === "可進場" ? "tag-ok" : (t.indexOf("已滿") >= 0 || t.indexOf("警示") >= 0 ? "tag-warn" : "");
        return '<span class="tag ' + cls + '">' + escapeHtml(t) + '</span>';
      }).join(" ");
      const warnTags = Array.isArray(pick.warnings) && pick.warnings.length ? pick.warnings : [];
      const warnTagsHtml = warnTags.map(function (w) {
        const cls = w.indexOf("警戒") >= 0 ? "tag-danger" : "tag-warn";
        return '<span class="tag ' + cls + '">' + escapeHtml(w) + '</span>';
      }).join(" ");

      const themeHtml = Array.isArray(pick.theme_names) && pick.theme_names.length
        ? pick.theme_names.slice(0, 2).map(function (tn) { return '<span class="tag tag-cat">' + escapeHtml(tn) + '</span>'; }).join(" ")
        : '';

      return (
        '<div class="pick-row ' + (isExpanded ? "expanded" : "") + '" data-row-key="' + escapeHtml(rowKey) + '" data-pick-idx="' + idx + '">' +
          '<div class="pick-summary" role="button" tabindex="0" aria-expanded="' + isExpanded + '">' +
            '<span class="pick-chevron">' + icons.chevron + '</span>' +
            '<div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">' +
              '<span class="tag ' + bCls + '">' + escapeHtml(bLabel) + '</span>' +
              '<strong style="font-size:0.95rem;">' + escapeHtml(pick.symbol) + ' ' + escapeHtml(pick.name) + '</strong>' +
              (pick.industry_name ? '<span style="font-size:0.72rem;color:var(--text-muted);">' + escapeHtml(pick.industry_name) + '</span>' : '') +
              themeHtml +
              poeBadgeHtml +
            '</div>' +
            '<div class="pick-col-strat" style="display:flex;align-items:center;gap:0.32rem;flex-wrap:wrap;">' +
              (stratCat ? '<span class="tag tag-cat">' + escapeHtml(stratCat) + '</span>' : '') +
              '<span class="tag">' + escapeHtml(pick.strategy_name) + '</span>' +
              multiMatchBadge +
              (pick.sort_key_display ? '<span class="num" style="font-size:0.74rem;color:var(--text-muted);">' + escapeHtml(pick.sort_key_display) + '</span>' : '') +
            '</div>' +
            '<div class="num" style="white-space:nowrap;">' +
              '<strong style="font-size:0.95rem;">' + Number(pick.close_price).toFixed(2) + '</strong> ' +
              '<span class="' + pnlClass(chg) + '" style="font-size:0.82rem;font-weight:600;">(' + chgSign + chg.toFixed(2) + '%)</span>' +
            '</div>' +
            '<div class="pick-col-chip" style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">' +
              dTagsHtml +
              warnTagsHtml +
              '<span class="tag ' + chipTagCls + '"><span class="status-dot ' + chipDotCls + '"></span>' + chipLabel + '</span>' +
            '</div>' +
            '<div class="pick-row-actions">' +
              '<button type="button" class="btn btn-sm btn-copy-ai" data-pick-idx="' + idx + '" title="複製 AI 複盤提示詞">' + icons.copy + ' 提示詞</button>' +
              '<button type="button" class="btn btn-sm btn-poe" data-pick-idx="' + idx + '" title="擲筊問盤勢">' + icons.poe + ' 擲筊</button>' +
            '</div>' +
          '</div>' +

          '<div class="pick-detail ' + (isExpanded ? "" : "hidden") + '">' +
            '<div>' + klineHtml + '</div>' +
            '<div style="display:flex;flex-direction:column;gap:0.7rem;">' +
              triggerBoxHtml +
              techSnapHtml +
              '<div>' +
                '<div style="font-size:0.75rem;font-weight:700;color:var(--text-muted);margin-bottom:0.25rem;">白話入選說明（歷史勝率 ' + (Number(pick.backtest_win_rate || 0) * 100).toFixed(0) + '%）</div>' +
                '<ul class="reason-list">' + reasonsHtml + '</ul>' +
              '</div>' +
              '<div class="chip-box">' +
                '<div style="display:flex;justify-content:space-between;align-items:center;font-size:0.78rem;gap:0.4rem;flex-wrap:wrap;">' +
                  '<span class="tag ' + chipTagCls + '"><span class="status-dot ' + chipDotCls + '"></span>' + chipLabel + '</span>' +
                  '<span style="font-size:0.74rem;color:var(--text-muted);">' + escapeHtml(chip.note || "") + '</span>' +
                '</div>' +
                '<div class="chip-split-grid">' +
                  '<div class="chip-item ' + (hasInst ? "" : "unconnected") + '"><div class="k">三大法人</div>' + instValHtml + '</div>' +
                  '<div class="chip-item ' + (hasDtRatio ? "" : "unconnected") + '"><div class="k">當沖佔比</div>' + dtValHtml + '</div>' +
                  '<div class="chip-item ' + (hasTdcc ? "" : "unconnected") + '"><div class="k">集保大戶 400張+</div>' + tdccValHtml + '</div>' +
                  '<div class="chip-item ' + (hasBranchRatio ? "" : "unconnected") + '"><div class="k">券商分點隔日沖</div>' + branchValHtml + '</div>' +
                '</div>' +
                branchBarHtml +
                branchPortraitHtml +
              '</div>' +
              '<div class="ref-ladder">' +
                '<div class="ref-cell"><div class="k">' + refLabels.k1 + '</div><div class="v num">' + Number(refs.breakout_level || 0).toFixed(2) + '</div></div>' +
                '<div class="ref-cell"><div class="k">' + refLabels.k2 + '</div><div class="v num">' + Number(refs.support_ma20 || 0).toFixed(2) + '</div></div>' +
                '<div class="ref-cell"><div class="k">' + refLabels.k3 + '</div><div class="v num text-down">' + Number(refs.atr_risk_level || 0).toFixed(2) + '</div></div>' +
              '</div>' +
              '<div style="display:flex;flex-wrap:wrap;gap:0.4rem;padding-top:0.2rem;">' +
                '<button type="button" class="btn btn-primary btn-sm btn-copy-ai" data-pick-idx="' + idx + '">' + icons.copy + ' 複製提示詞</button>' +
                '<button type="button" class="btn btn-sm btn-preview-ai" data-pick-idx="' + idx + '">' + icons.eye + ' 預覽</button>' +
                '<button type="button" class="btn btn-sm btn-poe" data-pick-idx="' + idx + '">' + icons.poe + ' 擲筊</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>'
      );
    }).join("");

    // Bind row expand/collapse & lazy-draw K-line when opened
    listEl.querySelectorAll(".pick-row").forEach(function (rowEl) {
      const idx = Number(rowEl.getAttribute("data-pick-idx"));
      const rowKey = rowEl.getAttribute("data-row-key");
      const pick = filtered[idx];
      const summaryEl = rowEl.querySelector(".pick-summary");
      const detailEl = rowEl.querySelector(".pick-detail");
      const klineWrap = rowEl.querySelector(".kline-wrap");

      if (expandedSymbols[rowKey] && klineWrap) {
        requestAnimationFrame(function () { bindInteractiveKline(klineWrap, pick); });
      }

      function toggleRow() {
        const nowOpen = !rowEl.classList.contains("expanded");
        expandedSymbols[rowKey] = nowOpen;
        rowEl.classList.toggle("expanded", nowOpen);
        detailEl.classList.toggle("hidden", !nowOpen);
        summaryEl.setAttribute("aria-expanded", String(nowOpen));
        updateToggleAllLabel(filtered);
        if (nowOpen && klineWrap && !klineWrap._bound) {
          klineWrap._bound = true;
          requestAnimationFrame(function () { bindInteractiveKline(klineWrap, pick); });
        } else if (nowOpen && klineWrap) {
          const cv = klineWrap.querySelector("canvas");
          if (cv) requestAnimationFrame(function () { drawKlineOnCanvas(cv, pick, null); });
        }
      }

      summaryEl.addEventListener("click", function (e) {
        if (e.target.closest("button")) return;
        toggleRow();
      });
      summaryEl.addEventListener("keydown", function (e) {
        if (e.target.closest("button")) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggleRow();
        }
      });
    });

    // Action buttons
    listEl.querySelectorAll(".btn-copy-ai").forEach(function (btn) {
      btn.addEventListener("click", async function (e) {
        e.stopPropagation();
        const pick = filtered[Number(btn.getAttribute("data-pick-idx"))];
        if (!pick) return;
        try {
          await copyToClipboard(buildAiReviewPrompt(pick, currentReport));
          window.RadarApp.showToast("已複製「" + pick.symbol + " " + pick.name + "」AI 複盤提示詞");
        } catch (err) {
          window.RadarApp.showToast("無法存取剪貼簿，請改點「預覽」複製");
        }
      });
    });

    listEl.querySelectorAll(".btn-preview-ai").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        const pick = filtered[Number(btn.getAttribute("data-pick-idx"))];
        if (pick) openPromptModal(pick);
      });
    });

    listEl.querySelectorAll(".btn-poe").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        const pick = filtered[Number(btn.getAttribute("data-pick-idx"))];
        if (pick) openPoeModal(pick);
      });
    });
  }

  // Redraw visible K-line canvases on theme switch or resize
  function redrawOpenCharts() {
    const filtered = getFilteredPicks();
    document.querySelectorAll(".pick-row.expanded").forEach(function (rowEl) {
      const idx = Number(rowEl.getAttribute("data-pick-idx"));
      const cv = rowEl.querySelector(".kline-wrap canvas");
      if (cv && filtered[idx]) drawKlineOnCanvas(cv, filtered[idx], null);
    });
  }
  window.addEventListener("radar-theme-changed", redrawOpenCharts);
  window.addEventListener("resize", redrawOpenCharts);

  // ---------------------------------------------------------------------------
  // Data Loading Modes
  // ---------------------------------------------------------------------------
  async function loadMockData() {
    try {
      const resp = await fetch("assets/mock_data.json", { cache: "no-store" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const data = await resp.json();
      renderReport(data, "內建範例");
    } catch (err) {
      window.RadarApp.showToast("無法讀取範例資料：" + err.message);
    }
  }

  async function loadRemoteWithFailover() {
    const r2Url = document.getElementById("input-r2-url").value.trim();
    const gasUrl = document.getElementById("input-gas-url").value.trim();
    const statusEl = document.getElementById("remote-status");

    localStorage.setItem(STORAGE_R2_KEY, r2Url);
    localStorage.setItem(STORAGE_GAS_KEY, gasUrl);

    if (!r2Url && !gasUrl) {
      statusEl.textContent = "請至少填入一個網址。";
      return;
    }

    const attempts = [];
    if (r2Url) attempts.push({ label: "主要網址", url: r2Url });
    if (gasUrl) attempts.push({ label: "備援網址", url: gasUrl });

    for (let i = 0; i < attempts.length; i++) {
      const target = attempts[i];
      statusEl.textContent = "連線中：" + target.label + "...";
      try {
        const resp = await fetch(target.url, { cache: "no-store" });
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        const data = await resp.json();
        if (!data || !data.meta) throw new Error("格式不符");
        renderReport(data, target.label);
        statusEl.textContent = "已載入：" + target.label;
        window.RadarApp.showToast("已載入遠端報告");
        return true;
      } catch (err) {
        statusEl.textContent = target.label + "失敗，嘗試備援...";
      }
    }
    statusEl.textContent = "遠端網址皆無法連線，請檢查網址與權限。";
    return false;
  }

  function handleUploadedFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function (ev) {
      try {
        const data = JSON.parse(String(ev.target.result));
        if (!data.meta || !data.paper_portfolio) throw new Error("格式不符");
        renderReport(data, file.name);
        window.RadarApp.showToast("已載入 " + file.name);
      } catch (err) {
        window.RadarApp.showToast("JSON 解析失敗：" + err.message);
      }
    };
    reader.readAsText(file, "utf-8");
  }

  // ---------------------------------------------------------------------------
  // Line-Aware YAML Config Reader & Patcher
  // ---------------------------------------------------------------------------
  function stripInlineComment(rawVal) {
    let inSingle = false;
    let inDouble = false;
    for (let i = 0; i < rawVal.length; i++) {
      const ch = rawVal[i];
      if (ch === "'" && !inDouble) inSingle = !inSingle;
      else if (ch === '"' && !inSingle) inDouble = !inDouble;
      else if (ch === "#" && !inSingle && !inDouble && (i === 0 || /\s/.test(rawVal[i - 1]))) {
        return rawVal.slice(0, i).trim();
      }
    }
    return rawVal.trim();
  }

  function parseScalar(raw) {
    const val = stripInlineComment(raw);
    if (val === "true" || val === "True") return true;
    if (val === "false" || val === "False") return false;
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      return val.slice(1, -1);
    }
    if (/^-?\d+(\.\d+)?$/.test(val)) return Number(val);
    return val;
  }

  function formatYamlValue(val, type) {
    if (type === "bool") return val ? "true" : "false";
    if (type === "number") return String(Number(val || 0));
    const escaped = String(val == null ? "" : val).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    return '"' + escaped + '"';
  }

  function parseYamlToPathMap(yamlText) {
    const lines = String(yamlText || "").split(/\r?\n/);
    const stack = [];
    const map = {};
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!line.trim() || line.trim().startsWith("#")) continue;
      const m = line.match(/^(\s*)([A-Za-z0-9_]+)\s*:(.*)$/);
      if (!m) continue;
      const indent = m[1].length;
      const key = m[2];
      const rest = m[3];
      while (stack.length && stack[stack.length - 1].indent >= indent) stack.pop();
      const fullPath = stack.map(function (s) { return s.key; }).concat(key).join(".");
      if (stripInlineComment(rest) === "") stack.push({ indent: indent, key: key });
      else map[fullPath] = parseScalar(rest);
    }
    return map;
  }

  function patchYamlText(yamlText, updates) {
    const lines = String(yamlText || "").split(/\r?\n/);
    const applied = {};
    const sectionEndLine = {};
    const stack = [];

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!line.trim() || line.trim().startsWith("#")) continue;
      const m = line.match(/^(\s*)([A-Za-z0-9_]+)\s*:(.*)$/);
      if (!m) continue;
      const indent = m[1].length;
      const key = m[2];
      const rest = m[3];
      while (stack.length && stack[stack.length - 1].indent >= indent) stack.pop();
      const parentPath = stack.map(function (s) { return s.key; }).join(".");
      const fullPath = parentPath ? parentPath + "." + key : key;
      if (parentPath) sectionEndLine[parentPath] = { lineIdx: i, childIndent: indent };

      if (stripInlineComment(rest) === "") {
        stack.push({ indent: indent, key: key });
        sectionEndLine[fullPath] = { lineIdx: i, childIndent: indent + 2 };
      } else if (Object.prototype.hasOwnProperty.call(updates, fullPath)) {
        const spec = updates[fullPath];
        lines[i] = m[1] + key + ": " + formatYamlValue(spec.value, spec.type);
        applied[fullPath] = true;
      }
    }

    const insertions = [];
    Object.keys(updates).forEach(function (fullPath) {
      if (applied[fullPath]) return;
      const parts = fullPath.split(".");
      const leafKey = parts.pop();
      const target = sectionEndLine[parts.join(".")];
      const spec = updates[fullPath];
      if (target) {
        insertions.push({
          idx: target.lineIdx + 1,
          text: " ".repeat(target.childIndent) + leafKey + ": " + formatYamlValue(spec.value, spec.type)
        });
      } else if (parts.length === 2 && sectionEndLine[parts[0]]) {
        const gp = sectionEndLine[parts[0]];
        const subIndent = " ".repeat(gp.childIndent);
        const leafIndent = " ".repeat(gp.childIndent + 2);
        insertions.push({
          idx: gp.lineIdx + 1,
          text: subIndent + parts[1] + ":\n" + leafIndent + leafKey + ": " + formatYamlValue(spec.value, spec.type)
        });
      }
    });
    insertions.sort(function (a, b) { return b.idx - a.idx; });
    insertions.forEach(function (ins) { lines.splice(ins.idx, 0, ins.text); });
    return lines.join("\n");
  }

  function extractCustomThemesText(yamlText) {
    const lines = String(yamlText || "").split(/\r?\n/);
    const out = [];
    let inThemes = false;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!inThemes) {
        if (/^custom_themes\s*:/.test(line.trim())) inThemes = true;
        continue;
      }
      if (!line.trim() || line.trim().startsWith("#")) continue;
      if (!/^\s+/.test(line)) break;
      const m = line.match(/^\s+([^:#]+?)\s*:\s*(.*)$/);
      if (!m) continue;
      const name = m[1].trim().replace(/^["']|["']$/g, "");
      const rawVal = stripInlineComment(m[2]).replace(/^\[|\]$/g, "");
      const syms = rawVal.split(/[,，、]/).map(function (s) {
        return s.trim().replace(/^["']|["']$/g, "");
      }).filter(Boolean);
      if (name && syms.length) out.push(name + ": " + syms.join(", "));
    }
    return out.join("\n");
  }

  function patchCustomThemesBlock(yamlText, themesText) {
    const entries = String(themesText || "").split(/\r?\n/).map(function (ln) {
      const idx = ln.indexOf(":");
      const idxZh = ln.indexOf("：");
      const sep = idx >= 0 ? idx : idxZh;
      if (sep <= 0) return null;
      const name = ln.slice(0, sep).trim().replace(/["':]/g, "");
      const syms = ln.slice(sep + 1).split(/[,，、\s]+/).map(function (s) {
        return s.trim().replace(/^["']|["']$/g, "");
      }).filter(Boolean);
      if (!name || !syms.length) return null;
      return "  " + name + ": [" + syms.map(function (s) { return JSON.stringify(s); }).join(", ") + "]";
    }).filter(Boolean);

    const lines = String(yamlText || "").split(/\r?\n/);
    let startIdx = -1;
    let endIdx = -1;
    for (let i = 0; i < lines.length; i++) {
      if (startIdx < 0) {
        if (/^custom_themes\s*:/.test(lines[i])) {
          startIdx = i;
          endIdx = i + 1;
        }
      } else {
        if (lines[i].trim() === "" || /^\s+/.test(lines[i])) {
          if (/^\s+/.test(lines[i])) endIdx = i + 1;
        } else {
          break;
        }
      }
    }

    const newBlock = entries.length
      ? ["custom_themes:"].concat(entries)
      : ["custom_themes: {}"];

    if (startIdx >= 0) {
      lines.splice(startIdx, endIdx - startIdx, ...newBlock);
    } else if (entries.length) {
      lines.push("", "# 自訂細族群／題材概念表");
      lines.push(...newBlock);
    }
    return lines.join("\n");
  }

  function populateFormFromYaml(yamlText) {
    const m = parseYamlToPathMap(yamlText);
    const setVal = function (id, val) { const el = document.getElementById(id); if (el && val !== undefined) el.value = String(val); };
    const setChk = function (id, val) { const el = document.getElementById(id); if (el && val !== undefined) el.checked = Boolean(val); };

    setVal("cfg-finmind-token", m["data_sources.finmind.api_token"] != null ? m["data_sources.finmind.api_token"] : "");
    setVal("cfg-branch-provider", m["data_sources.branch_collector.provider"] || "exchange_real");
    setVal("cfg-branch-endpoint", m["data_sources.branch_collector.custom_endpoint"] || "");
    setVal("cfg-history-years", m["data_sources.history_years"] != null ? m["data_sources.history_years"] : 2);
    if (m["global_filters.max_next_day_trader_ratio"] != null) {
      setVal("cfg-nd-threshold", Math.round(Number(m["global_filters.max_next_day_trader_ratio"]) * 100));
    }
    setChk("cfg-exclude-nd", Boolean(m["global_filters.exclude_high_next_day_trader"]));

    setVal("cfg-initial-capital", m["paper_portfolio.initial_capital"] != null ? m["paper_portfolio.initial_capital"] : 10000000);
    if (m["paper_portfolio.max_position_pct"] != null) setVal("cfg-max-pos-pct", Math.round(Number(m["paper_portfolio.max_position_pct"]) * 100));
    if (m["paper_portfolio.max_exposure_pct"] != null) setVal("cfg-max-exp-pct", Math.round(Number(m["paper_portfolio.max_exposure_pct"]) * 100));
    setVal("cfg-exec-mode", m["paper_portfolio.execution_mode"] || "T_PLUS_1_OPEN");
    setVal("cfg-min-turnover", m["global_filters.min_avg_turnover_twd"] != null ? m["global_filters.min_avg_turnover_twd"] : 200000000);

    setChk("cfg-st-momentum", m["strategies.momentum_breakout.enabled"] !== false);
    setChk("cfg-st-trust", m["strategies.trust_buy_safe.enabled"] !== false);
    setChk("cfg-st-pullback", m["strategies.pullback_ma.enabled"] !== false);
    setChk("cfg-st-bb", m["strategies.bollinger_squeeze.enabled"] !== false);
    setChk("cfg-st-convergence", m["strategies.ma_convergence_breakout.enabled"] !== false);
    setChk("cfg-st-macdkd", m["strategies.macd_kd_turn_long.enabled"] !== false);
    setChk("cfg-st-ma60", m["strategies.ma60_reclaim.enabled"] !== false);
    setChk("cfg-st-dip", m["strategies.oversold_dip_rebound.enabled"] !== false);
    setChk("cfg-st-sector", m["strategies.sector_ignition.enabled"] !== false);
    setChk("cfg-st-breakdown", m["strategies.breakdown_volume.enabled"] !== false);
    setChk("cfg-st-bearma", m["strategies.bear_ma20_rejection.enabled"] !== false);
    setChk("cfg-st-failedbo", m["strategies.failed_breakout_short.enabled"] !== false);
    setChk("cfg-st-limitup", m["strategies.next_day_limit_up_watch.enabled"] === true);
    setVal("cfg-custom-themes", extractCustomThemesText(yamlText));

    setChk("cfg-r2-enabled", Boolean(m["exporters.cloudflare_r2.enabled"]));
    setVal("cfg-r2-account", m["exporters.cloudflare_r2.account_id"] || "");
    setVal("cfg-r2-bucket", m["exporters.cloudflare_r2.bucket_name"] || "");
    setVal("cfg-r2-key", m["exporters.cloudflare_r2.access_key_id"] || "");
    setVal("cfg-r2-secret", m["exporters.cloudflare_r2.secret_access_key"] || "");

    setChk("cfg-gas-enabled", Boolean(m["exporters.gas_webhook.enabled"]));
    setVal("cfg-gas-url", m["exporters.gas_webhook.webhook_url"] || "");
    setVal("cfg-gas-token", m["exporters.gas_webhook.auth_token"] || "");

    setChk("cfg-notify-enabled", Boolean(m["plugins.notifier.enabled"]));
    setVal("cfg-tg-token", m["plugins.notifier.telegram.bot_token"] || "");
    setVal("cfg-tg-chat", m["plugins.notifier.telegram.chat_id"] || "");
    setVal("cfg-discord-url", m["plugins.notifier.discord.webhook_url"] || "");
    syncCustomEndpointVisibility();
  }

  function applyFormToYaml(baseYaml) {
    const val = function (id) { return (document.getElementById(id) || {}).value || ""; };
    const chk = function (id) { return Boolean((document.getElementById(id) || {}).checked); };
    const tgToken = val("cfg-tg-token").trim();
    const tgChat = val("cfg-tg-chat").trim();
    const dcUrl = val("cfg-discord-url").trim();
    const notifyOn = chk("cfg-notify-enabled");
    const historyYears = Math.max(1, Math.min(10, Number(val("cfg-history-years") || 2)));

    const patched = patchYamlText(baseYaml, {
      "data_sources.history_years": { value: historyYears, type: "number" },
      "data_sources.finmind.api_token": { value: val("cfg-finmind-token").trim(), type: "string" },
      "data_sources.branch_collector.provider": { value: val("cfg-branch-provider"), type: "string" },
      "data_sources.branch_collector.custom_endpoint": { value: val("cfg-branch-endpoint").trim(), type: "string" },
      "backtest.years": { value: historyYears, type: "number" },
      "global_filters.min_avg_turnover_twd": { value: Number(val("cfg-min-turnover") || 200000000), type: "number" },
      "global_filters.max_next_day_trader_ratio": { value: Number((Number(val("cfg-nd-threshold") || 15) / 100).toFixed(4)), type: "number" },
      "global_filters.exclude_high_next_day_trader": { value: chk("cfg-exclude-nd"), type: "bool" },
      "paper_portfolio.initial_capital": { value: Number(val("cfg-initial-capital") || 10000000), type: "number" },
      "paper_portfolio.max_position_pct": { value: Number((Number(val("cfg-max-pos-pct") || 10) / 100).toFixed(4)), type: "number" },
      "paper_portfolio.max_exposure_pct": { value: Number((Number(val("cfg-max-exp-pct") || 80) / 100).toFixed(4)), type: "number" },
      "paper_portfolio.execution_mode": { value: val("cfg-exec-mode"), type: "string" },
      "strategies.momentum_breakout.enabled": { value: chk("cfg-st-momentum"), type: "bool" },
      "strategies.trust_buy_safe.enabled": { value: chk("cfg-st-trust"), type: "bool" },
      "strategies.pullback_ma.enabled": { value: chk("cfg-st-pullback"), type: "bool" },
      "strategies.bollinger_squeeze.enabled": { value: chk("cfg-st-bb"), type: "bool" },
      "strategies.ma_convergence_breakout.enabled": { value: chk("cfg-st-convergence"), type: "bool" },
      "strategies.macd_kd_turn_long.enabled": { value: chk("cfg-st-macdkd"), type: "bool" },
      "strategies.ma60_reclaim.enabled": { value: chk("cfg-st-ma60"), type: "bool" },
      "strategies.oversold_dip_rebound.enabled": { value: chk("cfg-st-dip"), type: "bool" },
      "strategies.sector_ignition.enabled": { value: chk("cfg-st-sector"), type: "bool" },
      "strategies.breakdown_volume.enabled": { value: chk("cfg-st-breakdown"), type: "bool" },
      "strategies.bear_ma20_rejection.enabled": { value: chk("cfg-st-bearma"), type: "bool" },
      "strategies.failed_breakout_short.enabled": { value: chk("cfg-st-failedbo"), type: "bool" },
      "strategies.next_day_limit_up_watch.enabled": { value: chk("cfg-st-limitup"), type: "bool" },
      "exporters.cloudflare_r2.enabled": { value: chk("cfg-r2-enabled"), type: "bool" },
      "exporters.cloudflare_r2.account_id": { value: val("cfg-r2-account").trim(), type: "string" },
      "exporters.cloudflare_r2.bucket_name": { value: val("cfg-r2-bucket").trim(), type: "string" },
      "exporters.cloudflare_r2.access_key_id": { value: val("cfg-r2-key").trim(), type: "string" },
      "exporters.cloudflare_r2.secret_access_key": { value: val("cfg-r2-secret").trim(), type: "string" },
      "exporters.gas_webhook.enabled": { value: chk("cfg-gas-enabled"), type: "bool" },
      "exporters.gas_webhook.webhook_url": { value: val("cfg-gas-url").trim(), type: "string" },
      "exporters.gas_webhook.auth_token": { value: val("cfg-gas-token").trim(), type: "string" },
      "plugins.notifier.enabled": { value: notifyOn, type: "bool" },
      "plugins.notifier.telegram.enabled": { value: notifyOn && Boolean(tgToken && tgChat), type: "bool" },
      "plugins.notifier.telegram.bot_token": { value: tgToken, type: "string" },
      "plugins.notifier.telegram.chat_id": { value: tgChat, type: "string" },
      "plugins.notifier.discord.enabled": { value: notifyOn && Boolean(dcUrl), type: "bool" },
      "plugins.notifier.discord.webhook_url": { value: dcUrl, type: "string" }
    });
    return patchCustomThemesBlock(patched, val("cfg-custom-themes"));
  }

  function syncCustomEndpointVisibility() {
    const providerEl = document.getElementById("cfg-branch-provider");
    const wrap = document.getElementById("cfg-custom-endpoint-wrap");
    if (!providerEl || !wrap) return;
    wrap.style.opacity = providerEl.value === "custom" ? "1" : "0.55";
  }

  let activeCfgTab = "form";

  // ---------------------------------------------------------------------------
  // Desktop Local Bridge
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

  function renderScheduleStatus(status) {
    const badge = document.getElementById("tauri-sched-status");
    const detail = document.getElementById("tauri-sched-detail");
    const timeEl = document.getElementById("tauri-sched-time");
    if (!status || !badge || !detail) return;
    if (status.schedule_time && timeEl) timeEl.value = status.schedule_time;
    if (!status.supported) {
      badge.className = "tag";
      badge.textContent = "僅支援 Windows";
      detail.textContent = "macOS / Linux 請參考使用說明頁設定排程。";
    } else if (status.enabled) {
      badge.className = "tag tag-ok";
      badge.innerHTML = '<span class="status-dot dot-ok"></span>已啟用（' + escapeHtml(status.schedule_time) + '）';
      detail.textContent = "週一至週五 " + status.schedule_time + " 背景執行 • 日誌：" + status.log_path;
    } else {
      badge.className = "tag";
      badge.textContent = "未設定";
      detail.textContent = "背景靜默執行，不跳視窗。";
    }
  }

  async function initDesktopBridge() {
    const invoke = getTauriInvoke();
    const listen = getTauriListen();
    const badge = document.getElementById("tauri-env-badge");

    if (invoke) {
      try {
        const envInfo = await invoke("check_python_env");
        if (envInfo && envInfo.available) {
          badge.innerHTML = '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>就緒 • ' + escapeHtml(envInfo.label) + '</span>';
        } else {
          badge.innerHTML = '<span class="tag tag-danger"><span class="status-dot dot-danger"></span>' + escapeHtml((envInfo && envInfo.label) || "未找到執行環境") + '</span>';
        }
      } catch (e) {
        badge.innerHTML = '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>本機模式就緒</span>';
      }

      if (listen) {
        listen("python-progress", function (event) {
          const p = event.payload || {};
          setTauriProgress(p.percent, p.message || "");
          appendTauriLog(p.percent + "% - " + (p.message || ""));
        });
        listen("python-log", function (event) {
          appendTauriLog(String(event.payload || ""));
        });
      }
      try {
        const rawCfg = await invoke("read_config_yaml");
        document.getElementById("tauri-config-editor").value = rawCfg;
        populateFormFromYaml(rawCfg);
      } catch (e) {
        appendTauriLog("[Config] " + e);
      }
      try {
        const ov = await invoke("get_engine_override");
        if (ov) {
          document.getElementById("cfg-custom-python").value = ov.python_exe || "";
          document.getElementById("cfg-custom-script").value = ov.script_path || "";
        }
      } catch (e) {}
      try {
        renderScheduleStatus(await invoke("get_windows_schedule"));
      } catch (e) {}

      // If user enabled auto-load remote (e.g. intranet server / R2 / GAS), fetch it automatically on startup
      const wantAutoRemote = localStorage.getItem(STORAGE_AUTOLOAD_KEY) === "1" &&
        Boolean((localStorage.getItem(STORAGE_R2_KEY) || "").trim() || (localStorage.getItem(STORAGE_GAS_KEY) || "").trim());
      if (wantAutoRemote) {
        switchSourceTab("remote");
        const ok = await loadRemoteWithFailover();
        if (!ok) {
          try {
            const rawJson = await invoke("read_latest_report");
            if (rawJson) renderReport(JSON.parse(rawJson), "本機報告");
          } catch (e) {
            loadMockData();
          }
        }
      } else {
        switchSourceTab("tauri");
        try {
          const rawJson = await invoke("read_latest_report");
          if (rawJson) renderReport(JSON.parse(rawJson), "本機報告");
        } catch (e) {
          loadMockData();
        }
      }
    } else {
      badge.innerHTML = '<span class="tag tag-warn"><span class="status-dot dot-warn"></span>目前為網頁模式，本機執行與寫入設定請使用桌面版。</span>';
      const wantAutoRemote = localStorage.getItem(STORAGE_AUTOLOAD_KEY) === "1" &&
        Boolean((localStorage.getItem(STORAGE_R2_KEY) || "").trim() || (localStorage.getItem(STORAGE_GAS_KEY) || "").trim());
      if (wantAutoRemote) {
        switchSourceTab("remote");
        const ok = await loadRemoteWithFailover();
        if (!ok) loadMockData();
      } else if (window.location.protocol === "http:") {
        // When opened directly from LAN serve_lan.py (http://<LAN-IP>:8787/dashboard.html),
        // auto-load same-origin ./daily_report.json with zero configuration.
        try {
          const resp = await fetch("./daily_report.json", { cache: "no-store" });
          if (resp.ok) {
            const data = await resp.json();
            if (data && data.meta && Array.isArray(data.picks)) {
              renderReport(data, "內網伺服器即時報告");
              badge.innerHTML = '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>已直接連線內網伺服器即時報告。</span>';
            } else {
              loadMockData();
            }
          } else {
            loadMockData();
          }
        } catch (e) {
          loadMockData();
        }
      } else {
        loadMockData();
      }
    }

    async function runMode(mode) {
      const inv = getTauriInvoke();
      const useDemo = document.getElementById("tauri-demo-flag").checked;
      if (!inv) {
        window.RadarApp.showToast("網頁模式無法執行本機任務，請使用桌面版");
        return;
      }
      setTauriProgress(5, "啟動中...");
      appendTauriLog(">> 執行 " + mode + (useDemo ? " (測試模式)" : ""));
      try {
        const resultMsg = await inv("run_python_pipeline", { mode: mode, demo: useDemo });
        setTauriProgress(100, "完成");
        appendTauriLog("[完成] " + resultMsg);
        window.RadarApp.showToast("執行完成");
        if (mode === "daily") {
          const rawJson = await inv("read_latest_report");
          renderReport(JSON.parse(rawJson), "本機報告");
        }
      } catch (err) {
        setTauriProgress(0, "發生錯誤");
        appendTauriLog("[錯誤] " + err);
        window.RadarApp.showToast("執行失敗：" + err);
      }
    }

    document.getElementById("btn-tauri-daily").addEventListener("click", function () { runMode("daily"); });
    document.getElementById("btn-tauri-sync").addEventListener("click", function () { runMode("sync"); });
    document.getElementById("btn-tauri-backtest").addEventListener("click", function () { runMode("backtest"); });

    document.getElementById("btn-tauri-load-local").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) { window.RadarApp.showToast("請改用「本機檔案」上傳 JSON"); return; }
      try {
        renderReport(JSON.parse(await inv("read_latest_report")), "本機報告");
        window.RadarApp.showToast("已重新載入");
      } catch (err) {
        window.RadarApp.showToast("尚未找到本機報告");
      }
    });

    document.querySelectorAll("[data-cfg-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const nextTab = btn.getAttribute("data-cfg-tab");
        const editor = document.getElementById("tauri-config-editor");
        if (nextTab === "yaml" && activeCfgTab === "form" && editor.value.trim()) editor.value = applyFormToYaml(editor.value);
        else if (nextTab === "form" && activeCfgTab === "yaml" && editor.value.trim()) populateFormFromYaml(editor.value);
        activeCfgTab = nextTab;
        document.querySelectorAll("[data-cfg-tab]").forEach(function (b) { b.classList.toggle("active", b === btn); });
        document.getElementById("cfg-view-form").classList.toggle("hidden", nextTab !== "form");
        document.getElementById("cfg-view-yaml").classList.toggle("hidden", nextTab !== "yaml");
      });
    });

    const branchSel = document.getElementById("cfg-branch-provider");
    if (branchSel) {
      branchSel.addEventListener("change", syncCustomEndpointVisibility);
      syncCustomEndpointVisibility();
    }

    document.getElementById("btn-tauri-read-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) { window.RadarApp.showToast("請於桌面版使用"); return; }
      try {
        const rawCfg = await inv("read_config_yaml");
        document.getElementById("tauri-config-editor").value = rawCfg;
        populateFormFromYaml(rawCfg);
        window.RadarApp.showToast("已重新讀取設定");
      } catch (err) {
        window.RadarApp.showToast("讀取失敗：" + err);
      }
    });

    document.getElementById("btn-tauri-save-cfg").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) { window.RadarApp.showToast("請於桌面版儲存設定"); return; }
      try {
        const editor = document.getElementById("tauri-config-editor");
        let finalYaml = editor.value;
        if (activeCfgTab === "form") { finalYaml = applyFormToYaml(finalYaml); editor.value = finalYaml; }
        else populateFormFromYaml(finalYaml);
        await inv("write_config_yaml", { content: finalYaml });

        // Also persist optional custom Python executable & script override
        const pyExe = (document.getElementById("cfg-custom-python").value || "").trim();
        const pyScript = (document.getElementById("cfg-custom-script").value || "").trim();
        const envInfo = await inv("set_engine_override", { pythonExe: pyExe, scriptPath: pyScript });
        if (envInfo) {
          badge.innerHTML = envInfo.available
            ? '<span class="tag tag-ok"><span class="status-dot dot-ok"></span>就緒 • ' + escapeHtml(envInfo.label) + '</span>'
            : '<span class="tag tag-danger"><span class="status-dot dot-danger"></span>' + escapeHtml(envInfo.label) + '</span>';
        }
        window.RadarApp.showToast("設定已儲存");
      } catch (err) {
        window.RadarApp.showToast("儲存失敗：" + err);
      }
    });

    document.getElementById("btn-tauri-sched-set").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      const timeVal = (document.getElementById("tauri-sched-time").value || "16:35").trim();
      if (!inv) { window.RadarApp.showToast("請於桌面版啟用，或執行 scripts/setup_windows_schedule.ps1"); return; }
      try {
        const status = await inv("setup_windows_schedule", { timeHhmm: timeVal });
        renderScheduleStatus(status);
        window.RadarApp.showToast("已啟用週一至週五 " + timeVal + " 自動排程");
      } catch (err) {
        window.RadarApp.showToast("設定排程失敗：" + err);
      }
    });

    document.getElementById("btn-tauri-sched-remove").addEventListener("click", async function () {
      const inv = getTauriInvoke();
      if (!inv) { window.RadarApp.showToast("請於桌面版移除排程"); return; }
      try {
        renderScheduleStatus(await inv("remove_windows_schedule"));
        window.RadarApp.showToast("已移除自動排程");
      } catch (err) {
        window.RadarApp.showToast("移除失敗：" + err);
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
    const autoLoadChk = document.getElementById("chk-remote-autoload");
    if (autoLoadChk) {
      autoLoadChk.checked = localStorage.getItem(STORAGE_AUTOLOAD_KEY) === "1";
      autoLoadChk.addEventListener("change", function () {
        localStorage.setItem(STORAGE_AUTOLOAD_KEY, autoLoadChk.checked ? "1" : "0");
      });
    }

    document.querySelectorAll("[data-source-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () { switchSourceTab(btn.getAttribute("data-source-tab")); });
    });

    document.querySelectorAll("[data-ledger-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const target = btn.getAttribute("data-ledger-tab");
        document.querySelectorAll("[data-ledger-tab]").forEach(function (b) { b.classList.toggle("active", b === btn); });
        document.querySelectorAll(".ledger-panel").forEach(function (p) { p.classList.toggle("hidden", p.id !== "ledger-" + target); });
      });
    });

    document.querySelectorAll("[data-pick-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        activePickFilter = btn.getAttribute("data-pick-filter");
        document.querySelectorAll("[data-pick-filter]").forEach(function (b) { b.classList.toggle("active", b === btn); });
        renderPicks();
      });
    });

    document.getElementById("btn-toggle-water-level").addEventListener("click", function () {
      const wrap = document.getElementById("wl-detail-wrap");
      const btn = document.getElementById("btn-toggle-water-level");
      const nowHidden = wrap.classList.toggle("hidden");
      const cnt = (currentReport && currentReport.water_level_panel && currentReport.water_level_panel.indicators)
        ? currentReport.water_level_panel.indicators.length : 0;
      btn.textContent = nowHidden ? ("展開水位指標 (" + cnt + ")") : "收合水位指標";
    });

    document.getElementById("btn-toggle-all-picks").addEventListener("click", function () {
      const filtered = getFilteredPicks();
      const allOpen = filtered.length > 0 && filtered.every(function (p) {
        return Boolean(expandedSymbols[p.symbol + "_" + p.direction]);
      });
      filtered.forEach(function (p) {
        expandedSymbols[p.symbol + "_" + p.direction] = !allOpen;
      });
      renderPicks();
    });

    document.getElementById("btn-reload-mock").addEventListener("click", loadMockData);
    document.getElementById("btn-fetch-remote").addEventListener("click", loadRemoteWithFailover);

    // AI Prompt Modal
    document.getElementById("btn-close-modal").addEventListener("click", closePromptModal);
    document.getElementById("btn-modal-cancel").addEventListener("click", closePromptModal);
    document.getElementById("prompt-modal").addEventListener("click", function (e) { if (e.target === this) closePromptModal(); });
    document.getElementById("btn-modal-copy").addEventListener("click", async function () {
      try {
        await copyToClipboard(document.getElementById("prompt-modal-text").value);
        window.RadarApp.showToast("已複製提示詞");
        closePromptModal();
      } catch (err) {
        window.RadarApp.showToast("複製失敗");
      }
    });

    // Poe Divination Modal
    document.getElementById("btn-close-poe").addEventListener("click", closePoeModal);
    document.getElementById("poe-modal").addEventListener("click", function (e) { if (e.target === this) closePoeModal(); });
    document.getElementById("btn-toss-again").addEventListener("click", function () {
      if (activePoePick) performPoeToss(activePoePick);
    });
    const muteBtn = document.getElementById("btn-poe-mute");
    if (muteBtn) {
      muteBtn.addEventListener("click", function () {
        if (!window.RadarPoe3D) return;
        const nextMuted = !window.RadarPoe3D.isMuted();
        window.RadarPoe3D.setMuted(nextMuted);
        muteBtn.textContent = nextMuted ? "音效：關" : "音效：開";
      });
    }

    // Dropzone
    const dropzone = document.getElementById("json-dropzone");
    const fileInput = document.getElementById("json-file-input");
    dropzone.addEventListener("click", function () { fileInput.click(); });
    fileInput.addEventListener("change", function (e) { handleUploadedFile(e.target.files && e.target.files[0]); });
    dropzone.addEventListener("dragover", function (e) { e.preventDefault(); dropzone.classList.add("dragover"); });
    dropzone.addEventListener("dragleave", function () { dropzone.classList.remove("dragover"); });
    dropzone.addEventListener("drop", function (e) {
      e.preventDefault();
      dropzone.classList.remove("dragover");
      handleUploadedFile(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
    });

    initDesktopBridge();
  });
})();
