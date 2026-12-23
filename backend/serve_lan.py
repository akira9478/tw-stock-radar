"""Lightweight zero-dependency LAN HTTP server for sharing output/*.json AND frontend UI with CORS enabled.

Intended for intranet Linux / PVE hosts so:
1. Desktop apps / remote clients keep fetching `http://<LAN-IP>:8787/daily_report.json` (100% backward compatible).
2. Browsers on any LAN PC/phone can open `http://<LAN-IP>:8787/dashboard.html` (or `/`) directly
   without rebuilding desktop installers, and even install it as a Chrome/Edge desktop app shortcut.

Strictly whitelists `.json` under `output/` and static web assets under `frontend/`
(never exposes SQLite `.db`, `config.yaml`, Python source, or `.env`).
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = (BACKEND_DIR.parent / "output").resolve()
DEFAULT_FRONTEND_DIR = (BACKEND_DIR.parent / "frontend").resolve()

ALLOWED_FRONTEND_EXTS = {
    ".html",
    ".css",
    ".js",
    ".json",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".ico",
    ".woff",
    ".woff2",
}


def _detect_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _safe_resolve(root: Path, rel_path: str) -> Path | None:
    """Safely resolve a relative URL path under `root`, blocking path traversal."""
    clean = unquote(rel_path).lstrip("/")
    if not clean or ".." in Path(clean).parts:
        return None
    target = (root / clean).resolve()
    root_str = str(root.resolve())
    target_str = str(target)
    if target_str != root_str and not target_str.startswith(root_str + os.sep):
        return None
    if not target.is_file():
        return None
    return target


def make_handler(output_dir: Path, frontend_dir: Path | None):
    class LanRadarHandler(BaseHTTPRequestHandler):
        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Cache-Control", "no-store")

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._send_cors_headers()
            self.end_headers()

        def _serve_file(self, file_path: Path, head_only: bool = False) -> None:
            ctype, _ = mimetypes.guess_type(str(file_path))
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            try:
                data = file_path.read_bytes()
            except OSError:
                self.send_error(500, "Failed to read file.")
                return
            self.send_response(200)
            self._send_cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def _handle_request(self, head_only: bool = False) -> None:
            raw_path = self.path.split("?", 1)[0]
            norm_path = raw_path.rstrip("/")

            # Root path: browsers expecting HTML get dashboard.html; API/JSON clients still get daily_report.json
            if norm_path in ("", "/"):
                accept = (self.headers.get("Accept") or "").lower()
                if frontend_dir and "text/html" in accept:
                    dash = _safe_resolve(frontend_dir, "dashboard.html")
                    if dash:
                        self._serve_file(dash, head_only=head_only)
                        return
                rep = _safe_resolve(output_dir, "daily_report.json")
                if rep:
                    self._serve_file(rep, head_only=head_only)
                    return
                self.send_error(404, "daily_report.json not found.")
                return

            # 1) Root-level *.json -> ALWAYS served from output_dir (preserves legacy /daily_report.json & /history_index.json)
            rel = norm_path.lstrip("/")
            if "/" not in rel and rel.lower().endswith(".json"):
                rep = _safe_resolve(output_dir, rel)
                if rep:
                    self._serve_file(rep, head_only=head_only)
                    return
                self.send_error(404, f"{rel} not found.")
                return

            # 2) Frontend static UI files (/dashboard.html, /index.html, /guide.html, /assets/*)
            if frontend_dir is not None:
                ext = Path(rel).suffix.lower()
                if ext in ALLOWED_FRONTEND_EXTS:
                    ui_file = _safe_resolve(frontend_dir, rel)
                    if ui_file:
                        self._serve_file(ui_file, head_only=head_only)
                        return
                    self.send_error(404, "File not found.")
                    return

            self.send_error(403, "Forbidden file type.")

        def do_GET(self) -> None:
            self._handle_request(head_only=False)

        def do_HEAD(self) -> None:
            self._handle_request(head_only=True)

    return LanRadarHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="TW-Stock-Radar 內網儀表板與 JSON 分享服務（含 CORS）")
    parser.add_argument("--host", default="0.0.0.0", help="監聽位址（預設 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8787, help="監聽埠號（預設 8787）")
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="報告輸出資料夾（預設 ../output）",
    )
    parser.add_argument(
        "--frontend-dir",
        type=Path,
        default=DEFAULT_FRONTEND_DIR,
        help="前端靜態介面資料夾（預設 ../frontend）",
    )
    parser.add_argument(
        "--json-only",
        action="store_true",
        help="僅提供 output/*.json，不提供前端網頁介面",
    )
    args = parser.parse_args()

    serve_dir = args.dir.expanduser().resolve()
    serve_dir.mkdir(parents=True, exist_ok=True)

    fe_dir: Path | None = None
    if not args.json_only:
        cand = args.frontend_dir.expanduser().resolve()
        if cand.is_dir():
            fe_dir = cand

    server = ThreadingHTTPServer((args.host, args.port), make_handler(serve_dir, fe_dir))
    lan_ip = _detect_lan_ip()
    print(f"[serve_lan] Serving JSON reports from: {serve_dir}")
    print(f"[serve_lan] JSON API URL:   http://{lan_ip}:{args.port}/daily_report.json")
    if fe_dir:
        print(f"[serve_lan] Web Dashboard:  http://{lan_ip}:{args.port}/dashboard.html")
    print("[serve_lan] Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[serve_lan] Stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
