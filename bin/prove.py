#!/usr/bin/env python3
"""Usage: prove.py <worktree> <lead-dir>

Runs the unit's `proof` command from state.json in the worktree, and on exit 0 records that the commit passed it.
ready-push.sh and review requests for a unit with a proof need that record for the commit being pushed, so code that
hasn't been shown to work in the real environment never costs a CI run or a review round.
The worktree must be clean: the record names the commit, and an uncommitted change would make it lie.
"""
import datetime
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

TAIL_LINES = 40


def git(worktree, *args):
    return subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True).stdout.strip()


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    worktree, d = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(sys.argv[2]).resolve()
    branch = git(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    unit = lead_lib.unit_for_branch(d, branch)
    if not unit or not unit.get("proof"):
        sys.exit(f"prove: no unit with a `proof` command owns {branch} in {d}/state.json. The lead sets it.")
    if git(worktree, "status", "--porcelain", "--untracked-files=no"):
        sys.exit("prove: commit or drop tracked changes first, so the proof is for exactly what gets pushed.")
    sha = git(worktree, "rev-parse", "HEAD")
    print(f"prove: running `{unit['proof']}` on {sha[:10]} ({unit['id']})", flush=True)
    run = subprocess.run(unit["proof"], shell=True, cwd=worktree, capture_output=True, text=True)
    out = (run.stdout + run.stderr).splitlines()
    print("\n".join(out[-TAIL_LINES:]))
    if run.returncode:
        sys.exit(f"prove: {unit['proof']} exited {run.returncode} on {sha[:10]}. Fix it and prove again before pushing.")
    marks = lead_lib.proof_dir(d)
    marks.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    (marks / sha).write_text(f"{stamp} {unit['id']} {unit['proof']}\n" + "\n".join(out[-TAIL_LINES:]) + "\n")
    print(f"prove: {sha[:10]} passed. ready-push can push it now.")


if __name__ == "__main__":
    main()
