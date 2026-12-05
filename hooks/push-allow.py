#!/usr/bin/env python3
"""PreToolUse, lead and worker sessions: allows `ready-push.sh ... --force-with-lease` on a branch the lead's state.json owns.

Auto mode's classifier refuses a force push as destructive, and a refused restack parks the PR and every PR stacked on
it until the owner approves. ready-push.sh already refuses the default branch, a rewrite the stack rules forbid and a
push that lost its lease, so a force push through it on the project's own branch needs no approval. Any other command
in the call, any other git push flag, or a branch outside state.json falls through to the normal permission check.
"""
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

PUSH_FLAGS = {"--force-with-lease", "--dry-run"}
FILTERS = {"tail", "head", "grep"}
NVM = re.compile(r"^\s*(?:(?:\.|source)\s+~/\.nvm/nvm\.sh|nvm\s+use)\s*$")
# Output may go to the null device, a temp dir or a lead dir. Anywhere else, a redirect could overwrite a real file.
REDIRECT = re.compile(r"\s\d?>>?\s*(?!\S*\.\.)(/dev/null|/tmp/\S+|/private/tmp/\S+|\S*/\.claude/leads/\S+)(?=\s|$)")


def strip_safe(cmd):
    """The command without its output redirects to safe places and its nvm setup steps. A redirect elsewhere stays, and the caller refuses it."""
    cmd = REDIRECT.sub(" ", cmd.replace("2>&1", " "))
    return "&&".join(seg for seg in cmd.split("&&") if not NVM.match(seg))


def invocation(cmd, cwd):
    """(worktree, lead dir) of the one ready-push.sh call in `cmd`, or None when the call does anything else."""
    cmd = strip_safe(cmd)
    if re.search(r"[;`<>]|\$\(|(?<![&|])&(?![&>])|\|\|", cmd):
        return None
    found = None
    for seg in re.split(r"&&", cmd):
        stages = seg.split("|")
        try:
            words = shlex.split(stages[0])
        except ValueError:
            return None
        for stage in stages[1:]:
            try:
                tail = shlex.split(stage)
            except ValueError:
                return None
            if not tail or tail[0] not in FILTERS:
                return None
        if not words:
            continue
        if words[0] == "cd" and len(words) == 2 and len(stages) == 1:
            cwd = (cwd / os.path.expanduser(words[1])).resolve()
            continue
        if pathlib.Path(words[0]).name != "ready-push.sh" or found:
            return None
        args = [w for w in words[1:] if w not in PUSH_FLAGS]
        if any(w.startswith("-") for w in args) or len(args) != 2:
            return None
        found = (cwd / os.path.expanduser(args[0])).resolve(), pathlib.Path(os.path.expanduser(args[1])).resolve()
    return found


def owned(worktree, lead_dir):
    branch = subprocess.run(["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
    state = lead_lib.load_state(lead_dir) or {}
    return bool(branch) and any(u.get("branch") == branch for u in state.get("units", []) if u.get("status") not in lead_lib.DONE)


def main():
    payload = lead_lib.read_input()
    if payload.get("tool_name") != "Bash" or lead_lib.role(payload) not in (lead_lib.LEAD_AGENT, lead_lib.WORKER_AGENT):
        return
    cmd = payload.get("tool_input", {}).get("command", "")
    if "--force-with-lease" not in cmd:
        return
    found = invocation(cmd, pathlib.Path(payload.get("cwd") or os.getcwd()))
    if found and lead_lib.LEADS.resolve() in found[1].parents and owned(*found):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "allow",
            "permissionDecisionReason": "ready-push.sh guards this force push, and the branch belongs to one of the lead's units."}}))


if __name__ == "__main__":
    main()
