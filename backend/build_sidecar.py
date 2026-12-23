"""Build standalone PyInstaller sidecar binary for Tauri desktop releases.

Produces `src-tauri/binaries/tw-stock-radar-engine-<rust-target-triple>[.exe]`
and runs an offline `--demo` smoke test against the compiled executable.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
BINARIES_DIR = PROJECT_ROOT / "src-tauri" / "binaries"


def detect_target_triple() -> str:
    env_triple = os.getenv("TARGET_TRIPLE", "").strip()
    if env_triple:
        return env_triple

    try:
        out = subprocess.check_output(["rustc", "-vV"], text=True)
        for line in out.splitlines():
            if line.startswith("host:"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass

    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "windows":
        return "x86_64-pc-windows-msvc"
    if sys_name == "darwin":
        return "aarch64-apple-darwin" if "arm" in machine or "aarch64" in machine else "x86_64-apple-darwin"
    return "aarch64-unknown-linux-gnu" if "aarch64" in machine else "x86_64-unknown-linux-gnu"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    triple = detect_target_triple()
    ext = ".exe" if platform.system().lower() == "windows" else ""
    bin_stem = f"tw-stock-radar-engine-{triple}"
    BINARIES_DIR.mkdir(parents=True, exist_ok=True)

    hidden_imports = [
        "yaml",
        "sqlite3",
        "requests",
        "pandas",
        "numpy",
        "yfinance",
        "boto3",
        "config_loader",
        "database",
        "collectors.http_client",
        "collectors.market_collector",
        "collectors.history_collector",
        "collectors.macro_collector",
        "collectors.branch_collector",
        "collectors.demo_data",
        "strategies.base",
        "strategies.long_strategies",
        "strategies.short_strategies",
        "strategies.registry",
        "strategies.water_level",
        "strategies.decision_queue",
        "backtest.engine",
        "portfolio.paper_engine",
        "exporters.base",
        "exporters.local_exporter",
        "exporters.r2_exporter",
        "exporters.gas_exporter",
        "plugins.notifier",
    ]

    build_work = BACKEND_DIR / "build_sidecar_tmp"
    dist_dir = BACKEND_DIR / "dist_sidecar_tmp"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--clean",
        "--noconfirm",
        "--name",
        bin_stem,
        "--paths",
        str(BACKEND_DIR),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_work),
        "--specpath",
        str(build_work),
    ]
    for mod in hidden_imports:
        cmd.extend(["--hidden-import", mod])

    # Collect SSL certs and yfinance/curl_cffi data/binaries so historical backfill works in frozen binaries
    for pkg in ("certifi", "yfinance", "curl_cffi"):
        try:
            __import__(pkg)
            cmd.extend(["--collect-all", pkg])
        except ImportError:
            pass

    cmd.append(str(BACKEND_DIR / "main.py"))

    print(f"[build_sidecar] Target triple: {triple}")
    print(f"[build_sidecar] Running: {' '.join(cmd)}")
    subprocess.check_call(cmd, cwd=str(BACKEND_DIR))

    built_file = dist_dir / f"{bin_stem}{ext}"
    if not built_file.is_file():
        raise FileNotFoundError(f"Expected sidecar binary not found: {built_file}")

    target_path = BINARIES_DIR / f"{bin_stem}{ext}"
    shutil.copy2(built_file, target_path)
    if ext == "":
        os.chmod(target_path, 0o755)

    # Clean up temporary PyInstaller artifacts
    shutil.rmtree(build_work, ignore_errors=True)
    shutil.rmtree(dist_dir, ignore_errors=True)

    # Smoke-test compiled sidecar offline using --demo
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cfg_dir = tmp_dir / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cfg_file = cfg_dir / "config.yaml"
        shutil.copy2(BACKEND_DIR / "config.example.yaml", cfg_file)

        print(f"[build_sidecar] Smoke testing {target_path} --mode daily --demo --json-progress ...")
        proc = subprocess.run(
            [
                str(target_path),
                "--mode",
                "daily",
                "--demo",
                "--json-progress",
                "--config",
                str(cfg_file),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.stdout:
            print(proc.stdout)
        if proc.returncode != 0:
            if proc.stderr:
                print("[build_sidecar] STDERR:\n" + proc.stderr, file=sys.stderr)
            raise subprocess.CalledProcessError(proc.returncode, proc.args)
        report_file = tmp_dir / "output" / "daily_report.json"
        if not report_file.is_file():
            raise RuntimeError(f"Smoke test failed: {report_file} was not generated.")
        print(f"[build_sidecar] Smoke test passed! Sidecar ready at: {target_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
