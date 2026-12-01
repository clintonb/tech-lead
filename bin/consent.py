#!/usr/bin/env python3
"""Show the owner's consent for a unit's backfill, data repair, deploy or other write to a shared environment.

Usage: consent.py <lead-dir> <unit id>
Prints each consenting directive and exits 0, or exits 1 when there is none.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

if len(sys.argv) != 3:
    sys.exit(__doc__)
found = lead_lib.prod_consent(sys.argv[1], sys.argv[2])
for heading, text in found:
    print(f"{heading}\n{text}\n")
if not found:
    print(f"No consent for {sys.argv[2]}: no allow-prod line, and no deploy, apply, backfill or repair order naming the unit, its branch or its PR.", file=sys.stderr)
sys.exit(0 if found else 1)
