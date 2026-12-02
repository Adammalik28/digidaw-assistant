#!/usr/bin/env python3
"""Optional lightweight CLI bridge to notify Digidaw instantly when a terminal coding agent finishes or starts.

Usage:
  python3 scripts/digidaw_agent_event.py --agent antigravity --status done --summary "Tes lulus"
  Or pipe a lifecycle hook JSON payload on stdin (outputs '{}' on stdout so hook contracts stay clean).
"""
import argparse
import json
import os
import pathlib
import sys
import urllib.request


def main():
    parser = argparse.ArgumentParser(description="Notify Digidaw about a coding agent lifecycle event")
    parser.add_argument("--agent", default="antigravity")
    parser.add_argument("--project", default="")
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--status", default="done")
    parser.add_argument("--summary", default="")
    args = parser.parse_args()

    hook_in = {}
    if not sys.stdin.isatty():
        try:
            raw = sys.stdin.read().strip()
            if raw.startswith("{"):
                hook_in = json.loads(raw)
        except Exception:
            hook_in = {}

    cwd = hook_in.get("cwd") or (hook_in.get("workspacePaths") or [args.cwd])[0]
    event_name = hook_in.get("hookEventName", "")
    status = args.status
    if event_name == "PreInvocation":
        status = "working"
    elif event_name == "Stop":
        status = "done"

    base = pathlib.Path(__file__).resolve().parents[1]
    token_file = base / "logs" / "hud_token"
    token = token_file.read_text(encoding="utf-8").strip() if token_file.exists() else ""
    port = os.environ.get("DIGIDAW_HUD_PORT", "8765")
    payload = json.dumps({
        "agent": args.agent,
        "project": args.project or pathlib.Path(cwd).name,
        "cwd": cwd,
        "status": status,
        "summary": args.summary or hook_in.get("terminationReason", ""),
    }).encode("utf-8")

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/agent-event",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Host": f"127.0.0.1:{port}",
            "X-Digidaw-Token": token,
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=1.5).read()
    except Exception:
        pass
    if hook_in:
        print("{}")


if __name__ == "__main__":
    main()
