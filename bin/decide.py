#!/usr/bin/env python3
"""Records a decision the lead made without the owner, so the tracker lists it for review.

decide.py <lead-dir> "<question>" "<decision>" "<why>" [--pr <url>]
decide.py <lead-dir> --reviewed <dN|all>    the owner has seen it
decide.py <lead-dir> --list
"""
import argparse
import datetime
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("dir")
ap.add_argument("text", nargs="*")
ap.add_argument("--pr")
ap.add_argument("--reviewed", metavar="ID")
ap.add_argument("--list", action="store_true")
a = ap.parse_args()
decisions = lead_lib.load_decisions(a.dir)
now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

if a.list:
    for x in decisions:
        if not x.get("reviewedAt"):
            print(f"{x['id']} {x['question']} -> {x['decision']} ({x['why']})")
    sys.exit(0)
if a.reviewed:
    hit = [x for x in decisions if not x.get("reviewedAt") and (a.reviewed == "all" or x["id"] == a.reviewed)]
    if not hit:
        sys.exit(f"no unreviewed decision {a.reviewed} in {a.dir}/decisions.json")
    for x in hit:
        x["reviewedAt"] = now
    lead_lib.save_decisions(a.dir, decisions)
    sys.exit(print(f"Marked {len(hit)} decision(s) reviewed."))
if len(a.text) != 3:
    sys.exit(__doc__)
question, decision, why = (" ".join(t.split()) for t in a.text)
x = {"id": f"d{len(decisions) + 1}", "at": now, "question": question, "decision": decision, "why": why}
if a.pr:
    x["pr"] = a.pr
decisions.append(x)
lead_lib.save_decisions(a.dir, decisions)
print(f"Recorded {x['id']}. The tracker lists it under 'Decided while you were away' until {lead_lib.owner()} has reviewed it.")
