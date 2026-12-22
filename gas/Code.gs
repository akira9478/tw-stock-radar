/**
 * TW-Stock-Radar Google Apps Script (GAS) 雙軌備援接收端範本
 *
 * 部署方式：
 * 1. 建立一個新的 Google Sheet，開啟「擴充功能 -> Apps Script」，貼上本程式碼。
 * 2. 在專案設定 ->「指令碼屬性 (Script Properties)」新增：
 *    - API_TOKEN：與本機 backend/config.yaml 中 exporters.gas_webhook.auth_token 一致的密鑰。
 * 3. 點擊「部署 -> 新增部署作業 -> 網頁應用程式」：
 *    - 執行身分：我 (Me)
 *    - 誰可以存取：所有人 (Anyone)
 * 4. 將產出的網頁應用程式 URL 貼入 config.yaml 與前端儀表板的「GAS 備援 URL」。
 */

const SHEET_LATEST = "LatestReport";
const SHEET_HISTORY = "HistoryLog";

function getConfiguredToken_() {
  const props = PropertiesService.getScriptProperties();
  return props.getProperty("API_TOKEN") || "";
}

function getOrCreateSheet_(name) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  return sheet;
}

function jsonOutput_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

/**
 * 接收來自 Python backend (GasWebhookExporter) 的 HTTP POST 並覆寫 Google Sheet
 */
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return jsonOutput_({ ok: false, error: "Empty POST body" });
    }

    const payload = JSON.parse(e.postData.contents);
    const expectedToken = getConfiguredToken_();
    if (expectedToken && payload.token !== expectedToken) {
      return jsonOutput_({ ok: false, error: "Unauthorized token" });
    }

    const report = payload.report;
    if (!report || !report.meta) {
      return jsonOutput_({ ok: false, error: "Invalid daily_report schema" });
    }

    const generatedAt = report.meta.generated_at || new Date().toISOString();
    const tradeDate = report.meta.trade_date || generatedAt.slice(0, 10);
    const serialized = JSON.stringify(report);

    // 1. 覆寫 LatestReport 工作表 (A1: updated_at, B1: trade_date, C1: full JSON)
    const latestSheet = getOrCreateSheet_(SHEET_LATEST);
    latestSheet.clearContents();
    latestSheet.getRange(1, 1, 1, 3).setValues([["generated_at", "trade_date", "json_payload"]]);
    latestSheet.getRange(2, 1, 1, 3).setValues([[generatedAt, tradeDate, serialized]]);

    // 2. 寫入 HistoryLog（僅保留最近 10 筆避免試算表過大）
    const historySheet = getOrCreateSheet_(SHEET_HISTORY);
    if (historySheet.getLastRow() === 0) {
      historySheet.appendRow(["trade_date", "generated_at", "weather", "picks_count", "total_equity", "json_payload"]);
    }
    const weatherStatus = (report.meta.market_weather && report.meta.market_weather.status) || "NEUTRAL";
    const picksCount = Array.isArray(report.picks) ? report.picks.length : 0;
    const totalEquity = (report.paper_portfolio && report.paper_portfolio.summary && report.paper_portfolio.summary.total_equity) || 0;

    historySheet.appendRow([tradeDate, generatedAt, weatherStatus, picksCount, totalEquity, serialized]);

    const maxKeep = 11; // 1 header + 10 records
    if (historySheet.getLastRow() > maxKeep) {
      const rowsToDelete = historySheet.getLastRow() - maxKeep;
      historySheet.deleteRows(2, rowsToDelete);
    }

    return jsonOutput_({
      ok: true,
      trade_date: tradeDate,
      picks_count: picksCount,
      stored_at: generatedAt
    });
  } catch (err) {
    return jsonOutput_({ ok: false, error: String(err) });
  }
}

/**
 * 提供前端儀表板 (dashboard.html) 透過 HTTP GET 讀取最新 daily_report.json 或歷史清單
 * - GET ?mode=latest (預設)：回傳最新 daily_report JSON
 * - GET ?mode=history：回傳近 10 日索引清單
 */
function doGet(e) {
  try {
    const mode = (e && e.parameter && e.parameter.mode) || "latest";

    if (mode === "history") {
      const historySheet = getOrCreateSheet_(SHEET_HISTORY);
      const lastRow = historySheet.getLastRow();
      const reports = [];
      if (lastRow >= 2) {
        const rows = historySheet.getRange(2, 1, lastRow - 1, 5).getValues();
        for (let i = rows.length - 1; i >= 0; i--) {
          reports.push({
            trade_date: String(rows[i][0]),
            generated_at: String(rows[i][1]),
            market_weather: String(rows[i][2]),
            picks_count: Number(rows[i][3]),
            total_equity: Number(rows[i][4])
          });
        }
      }
      return jsonOutput_({ latest: "daily_report.json", reports: reports });
    }

    const latestSheet = getOrCreateSheet_(SHEET_LATEST);
    if (latestSheet.getLastRow() < 2) {
      return jsonOutput_({ ok: false, error: "No daily report stored yet" });
    }
    const rawJson = String(latestSheet.getRange(2, 3).getValue() || "{}");
    return ContentService
      .createTextOutput(rawJson)
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return jsonOutput_({ ok: false, error: String(err) });
  }
}
