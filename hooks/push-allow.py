#!/usr/bin/env python3
"""PreToolUse, lead and worker sessions: allows a worker's `git rebase` and `ready-push.sh ... --force-with-lease` on a
branch the lead's state.json owns, and a lead's message to a worker that owns one of its units.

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


REBASE_BANNED = {"-i", "--interactive", "--exec", "-x", "--root", "--edit-todo"}


def git_step(words):
    """"ok" for a `git fetch`, `git status` or non-interactive `git rebase`, the branch name for a plain `git checkout` of
    an existing branch, or None for anything else. None of these touch anything but the worktree's own branch."""
    if words[:1] != ["git"]:
        return None
    rest = words[1:]
    if rest[:1] == ["-C"]:
        rest = rest[2:]
    if rest[:1] in (["fetch"], ["status"]):
        return "ok"
    if rest[:1] == ["rebase"]:
        return None if any(w in REBASE_BANNED or w.startswith("--exec=") for w in rest[1:]) else "ok"
    if rest[:1] == ["checkout"]:
        args = [w for w in rest[1:] if w not in ("-q", "--quiet")]
        return args[0] if len(args) == 1 and not args[0].startswith("-") else None
    return None


def invocation(cmd, cwd):
    """(worktree, lead dir or None, checked-out branch or None) when `cmd` is only cd, nvm setup, git fetch, status,
    rebase, one plain checkout and at most one ready-push.sh call, each optionally piped to a filter. None when it does
    anything else. The lead dir comes from the ready-push call."""
    cmd = strip_safe(cmd)
    if re.search(r"[;`<>]|\$\(|(?<![&|])&(?![&>])|\|\|", cmd):
        return None
    found, git_only, checkout = None, False, None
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
        step = git_step(words)
        if step:
            git_only = True
            if step != "ok":
                if checkout:
                    return None
                checkout = step
            continue
        if pathlib.Path(words[0]).name != "ready-push.sh" or found:
            return None
        args = [w for w in words[1:] if w not in PUSH_FLAGS]
        if any(w.startswith("-") for w in args) or len(args) != 2:
            return None
        found = (cwd / os.path.expanduser(args[0])).resolve(), pathlib.Path(os.path.expanduser(args[1])).resolve()
    if not (found or git_only):
        return None
    return (*(found or (cwd, None)), checkout)


def owned(worktree, lead_dir, branch=None):
    """True when the branch the command ends on (a checkout's target, else the worktree's own) is an open unit's."""
    branch = branch or subprocess.run(["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()
    state = lead_lib.load_state(lead_dir) or {}
    return bool(branch) and any(u.get("branch") == branch for u in state.get("units", []) if u.get("status") not in lead_lib.DONE)


def allow(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "permissionDecisionReason": reason}}))


def main():
    payload = lead_lib.read_input()
    role = lead_lib.role(payload)
    if role == lead_lib.LEAD_AGENT and payload.get("tool_name") == "SendMessage":
        to = str((payload.get("tool_input") or {}).get("to") or "")
        units = (lead_lib.load_state(lead_lib.lead_dir(payload)) or {}).get("units", [])
        if to and any(u.get("owner") == to and u.get("status") not in lead_lib.DONE for u in units):
            allow("The lead is directing a worker that owns one of its units.")
        return
    if payload.get("tool_name") != "Bash" or role != lead_lib.WORKER_AGENT:
        return
    cmd = payload.get("tool_input", {}).get("command", "")
    if "--force-with-lease" not in cmd and not re.search(r"\bgit\s+(?:-C\s+\S+\s+)?(rebase|fetch|checkout)\b", cmd):
        return
    found = invocation(cmd, pathlib.Path(payload.get("cwd") or os.getcwd()))
    if not found:
        return
    worktree, lead_dir, checkout = found
    if lead_dir is None:
        lead_dir = lead_lib.brief_unit(lead_lib.first_user_text(lead_lib.own_transcript(payload)))[1]
        lead_dir = pathlib.Path(lead_dir).resolve() if lead_dir else None
    if lead_dir and lead_lib.LEADS.resolve() in lead_dir.parents and owned(worktree, lead_dir, checkout):
        allow("ready-push.sh guards this push and the rebase only moves the worker's own unit branch.")

if __name__ == "__main__":
    main()
