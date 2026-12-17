#!/usr/bin/env python3
"""hub_launcher.py — Unified single-container process supervisor for qoder-wb-hub.

Starts:
1. Embedded wb2api Go engine bound strictly to 127.0.0.1:7863 (loopback-only,
   never exposed directly to LAN/WAN). Auto-initializes /app/wb_data/config.json
   with a random internal API key and disables redundant Qoder IDE auto-checkin.
2. qoder_proxy.py as the sole external HTTP gateway & password-protected dashboard.
"""

import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request

WB_BIN = os.environ.get("WB_BIN", "/app/bin/wb2api")
WB_CONFIG_PATH = os.environ.get("WB_CONFIG_PATH", "/app/wb_data/config.json")
WB_AUTH_DIR = os.environ.get("WB_AUTH_DIR", "/app/wb_auths")
WB_STATE_FILE = os.environ.get("WB_STATE_FILE", "/app/wb_data/state.json")
WB_TRAE_DATA_DIR = os.environ.get("WB_TRAE_DATA_DIR", "/app/wb_data/trae")
WB_PID_FILE = os.environ.get("WB_PID_FILE", "/tmp/wb2api.pid")
WB_LISTEN = os.environ.get("WB_LISTEN", "127.0.0.1:7863")
WB_ENABLED = os.environ.get("WB_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")

_STOP = threading.Event()
_WB_PROC = None
_QODER_PROC = None


def ensure_wb_config() -> str:
    """Create or normalize wb2api config so it binds loopback-only and has a strong internal key."""
    os.makedirs(os.path.dirname(WB_CONFIG_PATH), exist_ok=True)
    os.makedirs(WB_AUTH_DIR, exist_ok=True)
    cfg = {}
    if os.path.exists(WB_CONFIG_PATH):
        try:
            with open(WB_CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
        except Exception:
            cfg = {}

    changed = False
    if cfg.get("listen") != WB_LISTEN:
        cfg["listen"] = WB_LISTEN
        changed = True
    if not cfg.get("api_key") or cfg.get("api_key") == "test_key":
        cfg["api_key"] = "wb-int-" + secrets.token_urlsafe(24)
        changed = True
    if not cfg.get("auth_dir"):
        cfg["auth_dir"] = WB_AUTH_DIR
        changed = True
    if not cfg.get("state_file"):
        cfg["state_file"] = WB_STATE_FILE
        changed = True

    trae_cfg = cfg.get("trae")
    if not isinstance(trae_cfg, dict):
        trae_cfg = {}
    if not trae_cfg.get("data_dir"):
        default_trae = os.environ.get("WB_TRAE_DATA_DIR") or os.path.join(os.path.dirname(WB_CONFIG_PATH), "trae")
        trae_cfg["data_dir"] = default_trae
        changed = True
    if "enabled" not in trae_cfg:
        trae_cfg["enabled"] = True
        changed = True
    if not trae_cfg.get("auto_hours"):
        trae_cfg["auto_hours"] = [9, 21]
        changed = True
    if not isinstance(trae_cfg.get("chat"), dict):
        trae_cfg["chat"] = {"enabled": True}
        changed = True
    elif "enabled" not in trae_cfg["chat"]:
        trae_cfg["chat"]["enabled"] = True
        changed = True
    cfg["trae"] = trae_cfg
    os.makedirs(os.path.join(trae_cfg["data_dir"], "data"), exist_ok=True)

    sched = cfg.get("schedule")
    if not isinstance(sched, dict):
        sched = {
            "checkin_hours": [9, 21],
            "growth_hours": [1],
            "ide_checkin_hours": [9],
            "travel_hours": [9, 21],
            "activity_hours": [10],
            "keepalive_hours": [22],
            "blackcat_hours": [23],
            "checkin_enabled": True,
            "growth_enabled": True,
            "ide_checkin_enabled": True,
            "travel_enabled": True,
            "activity_enabled": True,
            "keepalive_enabled": True,
            "blackcat_enabled": True,
            "balance_refresh_enabled": True,
            "balance_refresh_minutes": 5,
            "include_disabled_in_tasks": False,
        }
        cfg["schedule"] = sched
        changed = True
    else:
        # Upgrade legacy config.json created by older hub_launcher versions
        if sched.get("ide_checkin_enabled") is False:
            sched["ide_checkin_enabled"] = True
            changed = True
        if not sched.get("ide_checkin_hours"):
            sched["ide_checkin_hours"] = [9, 21]
            changed = True
        if "checkin_enabled" not in sched:
            sched["checkin_enabled"] = True
            changed = True
        if "keepalive_enabled" not in sched:
            sched["keepalive_enabled"] = True
            changed = True
        cfg["schedule"] = sched

    if changed or not os.path.exists(WB_CONFIG_PATH):
        tmp_path = WB_CONFIG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_path, WB_CONFIG_PATH)

    return str(cfg["api_key"])


def _wait_wb_ready(timeout: float = 15.0) -> bool:
    url = f"http://{WB_LISTEN}/healthz"
    deadline = time.time() + timeout
    while time.time() < deadline and not _STOP.is_set():
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _supervise_wb():
    global _WB_PROC
    backoff = 1.0
    while not _STOP.is_set():
        if not os.path.exists(WB_BIN):
            print(f"[hub_launcher] WARN: wb2api binary not found at {WB_BIN}; running Qoder-only mode.", flush=True)
            return
        print(f"[hub_launcher] Starting embedded wb2api ({WB_LISTEN})...", flush=True)
        _WB_PROC = subprocess.Popen(
            [WB_BIN, "-config", WB_CONFIG_PATH],
            cwd="/app",
        )
        try:
            with open(WB_PID_FILE, "w", encoding="utf-8") as pf:
                pf.write(str(_WB_PROC.pid))
        except Exception:
            pass
        rc = _WB_PROC.wait()
        if _STOP.is_set():
            break
        # Clean SIGTERM (-15 / 143) is used for hot-reload (e.g. Gemini keys update).
        delay = 0.4 if rc in (0, -15, 143) else backoff
        if rc in (0, -15, 143):
            backoff = 1.0
        print(f"[hub_launcher] wb2api exited (code={rc}), restarting in {delay:.1f}s...", flush=True)
        _STOP.wait(delay)
        if rc not in (0, -15, 143):
            backoff = min(backoff * 2, 15.0)


def _shutdown(signum, _frame):
    print(f"[hub_launcher] Received signal {signum}, shutting down...", flush=True)
    _STOP.set()
    for proc in (_QODER_PROC, _WB_PROC):
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass


def main():
    global _QODER_PROC
    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    env = os.environ.copy()
    if WB_ENABLED and os.path.exists(WB_BIN):
        wb_key = ensure_wb_config()
        env["WB_INTERNAL_KEY"] = wb_key
        env["WB_INTERNAL_URL"] = f"http://{WB_LISTEN}"
        env["WB_CONFIG_PATH"] = WB_CONFIG_PATH
        env["WB_TRAE_DATA_DIR"] = WB_TRAE_DATA_DIR
        env["WB_PID_FILE"] = WB_PID_FILE
        t = threading.Thread(target=_supervise_wb, daemon=True)
        t.start()
        if _wait_wb_ready(12.0):
            print("[hub_launcher] Embedded wb2api is ready.", flush=True)
        else:
            print("[hub_launcher] WARN: wb2api healthz timed out; continuing startup.", flush=True)
    else:
        env["WB_ENABLED"] = "0"

    qoder_args = sys.argv[1:] or ["--lan"]
    cmd = [sys.executable, "/app/qoder_proxy.py", *qoder_args]
    print(f"[hub_launcher] Launching qoder-wb-hub: {' '.join(cmd)}", flush=True)
    _QODER_PROC = subprocess.Popen(cmd, env=env)
    rc = _QODER_PROC.wait()
    _STOP.set()
    if _WB_PROC and _WB_PROC.poll() is None:
        _WB_PROC.terminate()
        try:
            _WB_PROC.wait(timeout=5)
        except Exception:
            _WB_PROC.kill()
    sys.exit(rc)


if __name__ == "__main__":
    main()
