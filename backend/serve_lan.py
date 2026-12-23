"""Lightweight zero-dependency LAN HTTP server for sharing output/*.json with CORS enabled.

Intended for intranet Linux / PVE hosts so the desktop app on another PC can fetch
`http://<LAN-IP>:8787/daily_report.json` without exposing anything to the public internet
or needing Cloudflare R2 / GAS.

Only serves `.json` files inside `output/` (never exposes SQLite `.db` or `config.yaml`).
"""

from __future__ import annotations

import argparse
import socket
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = (BACKEND_DIR.parent / "output").resolve()


def _detect_lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def make_handler(directory: Path):
    class JsonOnlyCorsHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(directory), **kwargs)

        def end_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.end_headers()

        def do_GET(self) -> None:
            clean_path = self.path.split("?", 1)[0].rstrip("/")
            if clean_path in ("", "/"):
                self.path = "/daily_report.json"
                clean_path = "/daily_report.json"
            # Strictly allow .json files only (block .db, .log, .cmd, etc.)
            if not clean_path.lower().endswith(".json") or ".." in clean_path:
                self.send_error(403, "Only .json report files are served.")
                return
            super().do_GET()

    return JsonOnlyCorsHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="TW-Stock-Radar 內網 JSON 分享服務（含 CORS）")
    parser.add_argument("--host", default="0.0.0.0", help="監聽位址（預設 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8787, help="監聽埠號（預設 8787）")
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="報告輸出資料夾（預設 ../output）",
    )
    args = parser.parse_args()

    serve_dir = args.dir.expanduser().resolve()
    serve_dir.mkdir(parents=True, exist_ok=True)

    server = ThreadingHTTPServer((args.host, args.port), make_handler(serve_dir))
    lan_ip = _detect_lan_ip()
    print(f"[serve_lan] Serving JSON reports from: {serve_dir}")
    print(f"[serve_lan] Desktop / Web URL: http://{lan_ip}:{args.port}/daily_report.json")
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
