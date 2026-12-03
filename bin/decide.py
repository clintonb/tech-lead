#!/usr/bin/env python3
"""Records a decision the lead made without the owner, so the tracker lists it for review.

decide.py <lead-dir> "<question>" "<decision>" "<why>" [--pr <url>]
decide.py <lead-dir> --reviewed <dN|all>    the owner has seen it
decide.py <lead-dir> --list
"""
import argparse
import datetime
import pathlib
import re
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
WHO = "|".join(re.escape(w) for w in {"you", "the owner", lead_lib.owner().lower()})
FINDING = re.compile(r"\b(findings?|vori-swift|reviewers?|review threads?|P[0-3])\b", re.I)
PARKS = re.compile(rf"\b(follow-?ups?|later|out of scope|separate (platform )?(decision|call|pr)|for ({WHO})( to)?|({WHO}) to (choose|decide|pick|rule)|your call|when ({WHO}) (are|is|'re|'s) back|stays? (red|open|declined)|keeps? the [\w -]*window|won't build|not build)\b", re.I)
declines = bool(PARKS.search(decision) or re.match(r"no\b", decision, re.I))


def standing_findings():
    repo = (lead_lib.load_state(a.dir) or {}).get("repo")
    prs = set(re.findall(r"#(\d+)\b", question)) | set(re.findall(r"/pull/(\d+)", a.pr or ""))
    for n in sorted(prs) if repo else []:
        try:
            pr = lead_lib.pr_state(repo, n)
        except Exception:
            continue
        found = [x for x in pr.get("actions", []) if re.search(r"finding|unresolved thread", x)]
        if found:
            return f"#{n} still has " + "; ".join(found) + ". "
    return ""


standing = standing_findings() if declines else ""
if standing or (FINDING.search(f"{question} {decision}") and declines and (PARKS.search(decision) or re.search(r"\b(build|fix|close|address|revoke|handle)\b", question, re.I))):
    sys.exit(
        standing + "A decision can't leave a reviewer finding standing. A real finding gets built in the PR it was raised on, "
        "with a base PR underneath when it needs a schema change, and fixing it is part of that unit, not a new one. "
        f"Nothing about it waits for {lead_lib.owner()}. A finding that is wrong needs no decision: its owner disproves it on the thread "
        "with the evidence and requests a review.")
x = {"id": f"d{len(decisions) + 1}", "at": now, "question": question, "decision": decision, "why": why}
if a.pr:
    x["pr"] = a.pr
decisions.append(x)
lead_lib.save_decisions(a.dir, decisions)
print(f"Recorded {x['id']}. The tracker lists it under 'Decided while you were away' until {lead_lib.owner()} has reviewed it.")
