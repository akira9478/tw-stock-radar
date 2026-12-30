"""Telegram Long-Polling Bot Daemon for `bot/` (Zero Port-Forwarding Required).

Features:
- Strictly enforces `allowed_chat_ids` whitelist (refuses to run wide-open).
- Automatically executes 30-day TTL purge on startup and once every 24 hours.
- Retries transient Telegram connection resets (3x backoff) without crashing.
- Supports direct stock queries (`3324`, `雙鴻`, `NVDA`, `/check 2330`) plus `/help`, `/status`, `/cleanup`.
"""

from __future__ import annotations

import logging
import signal
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from packages.analyzer import analyze_stock_bundle, format_telegram_report
from packages.chart_renderer import render_diagnosis_chart
from packages.data_hub import BotDataHub

logger = logging.getLogger(__name__)


class TelegramBotDaemon:
    """Resilient Telegram long-polling loop backed by `BotDataHub` + Mode-A analyzer."""

    def __init__(self, cfg: Dict[str, Any], hub: BotDataHub) -> None:
        self.cfg = cfg
        self.hub = hub
        tg = cfg.get("telegram", {}) or {}
        self.token = str(tg.get("bot_token") or "").strip()
        self.allowed_chat_ids = {str(x).strip() for x in (tg.get("allowed_chat_ids") or []) if str(x).strip()}
        self.poll_timeout = max(5, int(tg.get("poll_timeout_seconds", 25)))
        self.lookback_days = int((cfg.get("chart") or {}).get("lookback_days", 60))
        self.auto_cleanup = bool((cfg.get("cache") or {}).get("auto_cleanup_enabled", True))
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self._stop_requested = False
        self._offset: Optional[int] = None
        self._last_purge_ts: float = 0.0

    def _validate_ready(self) -> None:
        if not self.token:
            raise RuntimeError(
                "未設定 Telegram Bot Token！請先執行 `python bot/cli.py config` 或確認 `backend/config.yaml` 已設定。"
            )
        if not self.allowed_chat_ids:
            raise RuntimeError(
                "未設定 `allowed_chat_ids` 白名單！為確保私人資料安全，請先執行 `python bot/cli.py config` 填入您的 Chat ID。"
            )

    def _api_post(
        self,
        method: str,
        data: Optional[Dict[str, Any]] = None,
        file_path: Optional[Path] = None,
        file_field: str = "photo",
        timeout: int = 35,
    ) -> Optional[Dict[str, Any]]:
        url = f"{self.base_url}/{method}"
        last_err: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                if file_path is not None:
                    with file_path.open("rb") as fh:
                        resp = requests.post(url, data=data or {}, files={file_field: fh}, timeout=timeout)
                else:
                    resp = requests.post(url, data=data or {}, timeout=timeout)
                if resp.status_code == 409:
                    logger.error(
                        "Telegram 409 Conflict: 已有另一個 getUpdates 輪詢程式使用同一個 Bot Token 運行中！"
                    )
                    time.sleep(10)
                    return None
                resp.raise_for_status()
                return resp.json()
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                last_err = exc
                if attempt < 3:
                    time.sleep(2.5 * attempt)
                    continue
            except Exception as exc:
                last_err = exc
                break
        if last_err is not None:
            logger.warning("Telegram API `%s` failed: %s", method, last_err)
        return None

    def _send_text(self, chat_id: str, text: str) -> None:
        # Telegram hard limit is 4096 chars per message
        chunk_size = 3900
        for i in range(0, len(text), chunk_size):
            self._api_post("sendMessage", data={"chat_id": chat_id, "text": text[i : i + chunk_size]})

    def _send_photo(self, chat_id: str, photo_path: Path, caption: str) -> None:
        self._api_post(
            "sendPhoto",
            data={"chat_id": chat_id, "caption": caption[:1000]},
            file_path=photo_path,
            file_field="photo",
            timeout=45,
        )

    def _send_typing(self, chat_id: str) -> None:
        self._api_post("sendChatAction", data={"chat_id": chat_id, "action": "typing"}, timeout=10)

    def _maybe_run_scheduled_purge(self) -> None:
        if not self.auto_cleanup:
            return
        now = time.time()
        if (now - self._last_purge_ts) >= 86400:
            self.hub.purge_expired()
            self._last_purge_ts = now

    def _help_text(self) -> str:
        days = int((self.cfg.get("cache") or {}).get("retention_days", 30))
        return (
            "【台美股隨問即查機器人（A版規則引擎）】\n"
            "直接輸入股票代號或中文名稱，系統會自動整合 3 套資料庫 + 即時報價與盤後分點，回傳 60 日 K 線圖與白話操作建議：\n\n"
            "• 台股代號：`3324`、`2330`、`6811`\n"
            "• 台股名稱：`雙鴻`、`台積電`、`中美晶`\n"
            "• 美股代號：`NVDA`、`AVGO`、`TSM`\n"
            "• 常用指令：\n"
            "  /status — 查看 3 套資料庫連線與暫存狀態\n"
            "  /cleanup — 立即清理超過 {days} 天的暫存資料與圖檔\n"
            "  /help — 顯示說明"
        ).format(days=days)

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        text = str(msg.get("text") or "").strip()
        if not chat_id or not text:
            return

        if chat_id not in self.allowed_chat_ids:
            logger.warning("Ignored message from unauthorized chat_id=%s", chat_id)
            return

        low = text.lower().split()[0]
        if low in ("/start", "/help"):
            self._send_text(chat_id, self._help_text())
            return

        if low == "/status":
            st = self.hub.get_system_status()
            reply = (
                "【Bot 資料整合狀態】\n"
                f"• 主雷達 DB：{st['radar_db']}\n"
                f"• 保羅哥 DB：{st['paul_db']}\n"
                f"• 小哥雷達 DB：{st['xiaoge_db']}\n"
                f"• Bot 自建暫存：{st['bot_cache']}\n"
                f"• 自動保留天數：{st['retention_days']} 天（逾期自動清除）"
            )
            self._send_text(chat_id, reply)
            return

        if low == "/cleanup":
            res = self.hub.purge_expired()
            self._send_text(
                chat_id,
                f"清理完成（保留最近 {res['retention_days']} 天）：刪除 {res['deleted_rows']} 筆暫存紀錄、{res['deleted_charts']} 張舊圖檔。",
            )
            return

        meta = self.hub.resolve_query(text)
        if not meta:
            self._send_text(chat_id, "看不懂這組代號喔！請直接輸入台股 4 碼代號（如 3324）、中文股名（如 雙鴻）或美股代號（如 NVDA）。")
            return

        self._send_typing(chat_id)
        try:
            bundle = self.hub.gather_stock_bundle(meta, allow_network=True)
            diag = analyze_stock_bundle(bundle)
            if not diag.get("ok"):
                self._send_text(chat_id, str(diag.get("error") or "分析失敗，請稍後再試。"))
                return

            chart_path = render_diagnosis_chart(diag, self.hub.chart_dir, lookback_days=self.lookback_days)
            caption, full_text = format_telegram_report(diag)
            self.hub.log_query(chat_id, text, str(meta["symbol"]), str(diag["verdict"]))
            self._send_photo(chat_id, chart_path, caption)
            self._send_text(chat_id, full_text)
        except Exception as exc:
            logger.exception("Failed handling stock query '%s'", text)
            self._send_text(chat_id, f"查詢 {meta['symbol']} 時發生暫時性錯誤：{exc}")

    def run_forever(self) -> None:
        self._validate_ready()

        def _on_signal(signum: int, _frame: Any) -> None:
            logger.info("Received signal %d; shutting down Telegram bot gracefully...", signum)
            self._stop_requested = True

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _on_signal)
                except Exception:
                    pass

        self._maybe_run_scheduled_purge()
        logger.info(
            "Telegram Bot Daemon started (allowed_chat_ids=%s, retention_days=%s). Listening...",
            sorted(self.allowed_chat_ids),
            (self.cfg.get("cache") or {}).get("retention_days", 30),
        )

        backoff = 3
        while not self._stop_requested:
            self._maybe_run_scheduled_purge()
            params: Dict[str, Any] = {
                "timeout": self.poll_timeout,
                "allowed_updates": ["message"],
            }
            if self._offset is not None:
                params["offset"] = self._offset

            try:
                resp = requests.get(
                    f"{self.base_url}/getUpdates",
                    params=params,
                    timeout=self.poll_timeout + 12,
                )
                if resp.status_code == 409:
                    logger.error("409 Conflict: 另一個 bot 實例正在輪詢此 Token，等待 15 秒後重試...")
                    time.sleep(15)
                    continue
                resp.raise_for_status()
                payload = resp.json()
                backoff = 3
            except KeyboardInterrupt:
                break
            except Exception as exc:
                logger.warning("getUpdates network error (%s); retrying in %ds...", exc, backoff)
                time.sleep(backoff)
                backoff = min(60, backoff * 2)
                continue

            for upd in payload.get("result") or []:
                uid = int(upd.get("update_id", 0))
                self._offset = uid + 1
                msg = upd.get("message")
                if isinstance(msg, dict):
                    self._handle_message(msg)

        logger.info("Telegram Bot Daemon stopped cleanly.")
