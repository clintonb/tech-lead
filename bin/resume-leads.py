#!/usr/bin/env python3
"""Usage: resume-leads.py [--watch]

Wakes every lead whose last turn ended on the usage limit, once the limit has reset, by typing a resume prompt into its
Paradev terminal. Without --watch it checks once. With --watch it checks every minute. The lead hooks start one watcher
per machine.
"""
import json
import os
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lead_lib  # noqa: E402
from handoff import PARADEV, paradev_ids, session_row  # noqa: E402

PROMPT = ("Your usage limit has reset. Resume every worker that stopped on the limit (SendMessage each one by name with its "
          "next step), restart the inbox waiter if it died, and carry on with the plan.")
TAIL_BYTES = 400_000


def limit_reset_at(transcript):
    """When the limit that ended the session's last turn resets (epoch seconds), or None if its last turn didn't end on one."""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().decode("utf8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("isSidechain") or entry.get("type") not in ("user", "assistant"):
            continue
        if entry.get("apiError") != "usage_limit_reached":
            return None
        info = (entry.get("apiErrorParams") or {}).get("rate_limit_info") or {}
        return info.get("resetsAt") or 0
    return None


def check():
    for d in sorted(p for p in lead_lib.LEADS.iterdir() if (p / "session.json").is_file()):
        try:
            session = json.loads((d / "session.json").read_text())
        except ValueError:
            continue
        if lead_lib.closed(lead_lib.load_state(d)):
            continue
        reset = limit_reset_at(session.get("transcript_path") or "")
        if reset is None or reset > time.time():
            continue
        mark = d / "resumed-after-limit"
        if mark.exists() and mark.read_text().strip() == f"{session.get('session_id')} {reset}":
            continue
        row = session_row(session.get("session_id"))
        workspace, terminal = paradev_ids(row["pid"]) if row else (None, None)
        if not terminal:
            continue
        r = subprocess.run([PARADEV, "terminals", "send", "--local", "--workspace", workspace, "--terminal", terminal, "--text", PROMPT],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            mark.write_text(f"{session.get('session_id')} {reset}\n")
            print(f"{lead_lib.now_local()} resumed {d.name} (limit reset at {time.strftime('%H:%M', time.localtime(reset))})", flush=True)
        else:
            print(f"{lead_lib.now_local()} couldn't resume {d.name}: {(r.stderr or r.stdout).strip()[:200]}", flush=True)


def main():
    if "--watch" not in sys.argv:
        return check()
    while True:
        try:
            check()
        except Exception as e:
            print(f"{lead_lib.now_local()} resume check failed: {e}", flush=True)
        time.sleep(60)


if __name__ == "__main__":
    main()
