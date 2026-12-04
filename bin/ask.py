#!/usr/bin/env python3
"""Track a question the lead asks its owner, so the tracker shows it until it is answered.

ask.py <lead-dir> "<question>"           checks it against the owner's rulings, then records it (exit 1 when a ruling covers it)
ask.py <lead-dir> --consent <unit> "<the write>"   asks for a write consent.py refuses; records it without the ruling check
ask.py <lead-dir> --answered <aN> "<the owner's answer>"
ask.py <lead-dir> --drop <aN>            the question no longer matters
ask.py <lead-dir> --list
"""
import argparse
import datetime
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

CHECK = lead_lib.BIN / "ruling-check.py"

ap = argparse.ArgumentParser()
ap.add_argument("dir")
ap.add_argument("text", nargs="*")
ap.add_argument("--answered", metavar="ID")
ap.add_argument("--drop", metavar="ID")
ap.add_argument("--list", action="store_true")
ap.add_argument("--consent", metavar="UNIT")
a = ap.parse_args()
asks = lead_lib.load_asks(a.dir)
now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

if a.list:
    for q in asks:
        if q["status"] == "open":
            print(f"{q['id']} {q['text']}")
    sys.exit(0)

if a.answered or a.drop:
    q = next((q for q in asks if q["id"] == (a.answered or a.drop)), None)
    if not q:
        sys.exit(f"no question {a.answered or a.drop} in {a.dir}/asks.json")
    if a.answered:
        if not a.text:
            sys.exit("give the owner's answer")
        q.update(status="answered", answer=" ".join(a.text), answeredAt=now)
    else:
        q.update(status="dropped", answeredAt=now)
    lead_lib.save_asks(a.dir, asks)
    sys.exit(print(f"{q['id']} is {q['status']}."))

if not a.text:
    sys.exit(__doc__)
question = " ".join(a.text)
if a.consent:
    # consent.py is the gate the worker must pass, so its refusal is what makes the question necessary, whatever the
    # ruling judge reads into earlier messages.
    out = subprocess.run([str(lead_lib.BIN / "consent.py"), a.dir, a.consent, question], capture_output=True, text=True)
    if out.returncode == 0:
        sys.exit(print(f"Not recorded: {lead_lib.owner()} already asked for this write, so the worker runs it now.\n{out.stdout.strip()}"))
    if out.returncode != 1:
        sys.exit(f"consent.py failed, so nothing was recorded: {out.stderr.strip()[:300]}")
    q = lead_lib.record_ask(a.dir, question, kind="consent")
    sys.exit(print(f"Recorded as {q['id']}. The tracker shows it to {lead_lib.owner()}, and the worker runs the write once they ask for it."))
sys.path.insert(0, str(lead_lib.BIN))
from importlib.machinery import SourceFileLoader  # noqa: E402

ruling = SourceFileLoader("ruling_check", str(CHECK)).load_module()
if not (ruling.MARKS / ruling.digest(question)).exists():
    out = subprocess.run([str(CHECK), a.dir, question], capture_output=True, text=True)
    print(out.stdout.strip() or out.stderr.strip())
    if out.returncode:
        sys.exit(out.returncode)
q = lead_lib.record_ask(a.dir, question)
print(f"Recorded as {q['id']}. The tracker shows it to {lead_lib.owner()} until you run `{__file__} {a.dir} --answered {q['id']} \"<answer>\"`.")
