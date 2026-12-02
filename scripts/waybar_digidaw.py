#!/usr/bin/env python3
"""
Lightweight Waybar helper for DIGIDAW (< 15 ms stdlib-only).
Reads the 0600 session token from logs/hud_token and talks to 127.0.0.1:8765.
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("DIGIDAW_HUD_PORT") or 8765)
TOKEN_PATH = Path(os.environ.get("DIGIDAW_TOKEN_FILE") or (BASE_DIR / "logs" / "hud_token"))
OFFLINE = {
    "text": "\u00a0",
    "tooltip": "<span color='#8e8e93'><b>◌ DIGIDAW</b>  ·  Tidak aktif</span>",
    "class": "offline",
    "alt": "offline",
}


def _read_token() -> str:
    try:
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _request(method: str, path: str, payload: dict | None = None) -> dict | None:
    token = _read_token()
    if not token:
        return None
    host = f"127.0.0.1:{PORT}"
    url = f"http://{host}{path}"
    headers = {"Host": host, "X-Digidaw-Token": token}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def main(argv: list[str] | None = None) -> int:
    cmd = (argv if argv is not None else sys.argv[1:]) or ["status"]
    action = cmd[0].lower()
    if action == "status":
        data = _request("GET", "/api/waybar") or OFFLINE
        print(json.dumps(data, ensure_ascii=False), flush=True)
        return 0
    mapped = {"talk": "talk", "pause": "toggle_pause", "hud": "open_hud"}.get(action)
    if mapped:
        _request("POST", "/api/action", {"action": mapped})
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
