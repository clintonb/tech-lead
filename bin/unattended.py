#!/usr/bin/env python3
"""Switches unattended mode for every lead. While it's on, leads decide open questions themselves and list each
decision on the tracker for the owner to review.

unattended.py on|off|status
Typing `unattended on` or `unattended off` in any lead session does the same.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

if len(sys.argv) != 2 or sys.argv[1] not in ("on", "off", "status"):
    sys.exit(__doc__)
if sys.argv[1] != "status":
    lead_lib.set_unattended(sys.argv[1] == "on")
since = lead_lib.unattended()
print(f"Unattended mode is on (since {since})." if since else "Unattended mode is off.")
