#!/usr/bin/env python3
"""Show the owner's consent for a unit's backfill, data repair, deploy or other write to a shared environment.

Usage: consent.py <lead-dir> <unit id> ["<what you are about to run>"]
Prints the consenting directives and exits 0, or exits 1 when the owner hasn't asked for it, 2 when the judge didn't run.
An order that names the unit or its PR passes at once. Otherwise a judge reads the owner's directives and decides whether
they ask for this write, the way a teammate who heard them would.
"""
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

if len(sys.argv) not in (3, 4):
    sys.exit(__doc__)
d, unit_id = sys.argv[1], sys.argv[2]
JUDGES = 2
action = sys.argv[3] if len(sys.argv) == 4 else "deploy it or run its write to a shared environment"
found = lead_lib.prod_consent(d, unit_id)
if found:
    for heading, text in found:
        print(f"{heading}\n{text}\n")
    sys.exit(0)

if os.environ.get("TECH_LEAD_CONSENT_JUDGE") == "off":
    print(f"No order names {unit_id} or its PR, and the judge is off.", file=sys.stderr)
    sys.exit(1)
unit = next((u for u in (lead_lib.load_state(d) or {}).get("units", []) if u.get("id") == unit_id), {})
entries = [(h, t) for h, t in lead_lib.directive_entries(d) if not lead_lib.TRAINER_TEXT.search(t)][-80:]
ledger = "\n\n".join(f"{h}\n{t}" for h, t in entries)
prompt = (
    f"You decide whether {lead_lib.owner()} has asked for a write to a shared environment. Below are their own messages to a tech lead, "
    f"oldest first. Unit: {unit_id}" + (f", branch {unit['branch']}" if unit.get("branch") else "") + (f", PR #{unit['pr']}" if unit.get("pr") else "")
    + (f", titled {unit['title']!r}" if unit.get("title") else "") + f".\nAbout to run: {action}\n\n"
    "Answer APPROVED when a teammate who read these messages would know the owner wants this run now: they ordered it, asked for the result, "
    "approved the plan that includes it, or ordered the work done by whatever it takes (\"get it working\", \"do what needs to be done\", "
    "\"finish the tests\") and this run is a step of that work. A lab VM, a disposable clone, a vendor sandbox or a test-mode account is a "
    "test environment, not a shared one: approve a run there whenever the owner wants the work it serves. Answer NOT APPROVED when they "
    "didn't ask for the work, said to wait, or a later message withdrew it. A question is not an order: \"what's needed to set this up?\" "
    "or \"can we run this in production?\" asks for information, not for the write. A production write needs a message that tells the lead "
    "to do it or to do work that can't finish without it. First line: APPROVED or NOT APPROVED. Then quote the message that decides it, with its heading.\n\n" + ledger
)
# The judge isn't deterministic, so two run independently and both must approve. A split verdict refuses.
runs = [subprocess.Popen(["claude", "-p", "--model", "sonnet", prompt], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(JUDGES)]
verdicts = []
for r in runs:
    out, err = r.communicate(timeout=600)
    if r.returncode or not out.strip():
        print(f"consent: the judge did not run ({err.strip()[:300]})", file=sys.stderr)
        sys.exit(2)
    verdicts.append(out.strip())
approved = [v.splitlines()[0].strip().upper() == "APPROVED" for v in verdicts]
if all(approved):
    print(verdicts[0])
    sys.exit(0)
print(next(v for v, ok in zip(verdicts, approved) if not ok))
if any(approved):
    print("\n(The judges split on this write, so it is refused. Ask the owner with `ask.py <lead-dir> --consent <unit> \"<question>\"`.)")
sys.exit(1)
