#!/usr/bin/env python3
"""PreToolUse, lead and worker sessions: allows an `rm` whose every target git can restore.

Regenerating a client or a build output deletes a tracked directory first. Without this hook that delete waits on the
owner's approval prompt, though nothing is lost: every target is committed and unchanged, so `git checkout -- <path>`
brings it back. Anything else (untracked or ignored files, local edits, the worktree root, `.git`, paths outside the
worktree, or any other command in the same call) falls through to the normal permission check.
"""
import glob
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

UNSAFE = re.compile(r"[|<>`]|\$\(|(?<!&)&(?!&)")


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    return r.stdout if r.returncode == 0 else None


def restorable(cwd, target):
    top = git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return False
    top = pathlib.Path(top.strip()).resolve()
    path = (cwd / target).resolve()
    if path == top or top not in path.parents or ".git" in path.relative_to(top).parts:
        return False
    rel = str(path.relative_to(top))
    tracked = git(top, "ls-files", "--", rel)
    dirty = git(top, "status", "--porcelain", "--ignored", "--untracked-files=all", "--", rel)
    return bool(tracked and tracked.strip()) and dirty == ""


def targets(cmd, cwd):
    """The paths the command removes, with `cwd` after its `cd`s, or None when it does anything besides cd and rm."""
    if UNSAFE.search(cmd):
        return None
    paths = []
    for seg in re.split(r"&&|;|\n", cmd):
        try:
            words = shlex.split(seg)
        except ValueError:
            return None
        if not words:
            continue
        if words[0] == "cd" and len(words) == 2:
            cwd = (cwd / os.path.expanduser(words[1])).resolve()
            continue
        if words[0] != "rm":
            return None
        args = words[1:]
        flags = [a for a in args if a.startswith("-")]
        if any(not re.fullmatch(r"-[rRfv]+|--recursive|--force", f) for f in flags):
            return None
        for a in (a for a in args if not a.startswith("-")):
            hits = glob.glob(str(cwd / os.path.expanduser(a))) if glob.has_magic(a) else [str(cwd / os.path.expanduser(a))]
            if not hits:
                return None
            paths += [(cwd, h) for h in hits]
    return paths or None


def main():
    payload = lead_lib.read_input()
    if payload.get("tool_name") != "Bash" or lead_lib.role(payload) not in (lead_lib.LEAD_AGENT, lead_lib.WORKER_AGENT):
        return
    found = targets(payload.get("tool_input", {}).get("command", ""), pathlib.Path(payload.get("cwd") or os.getcwd()))
    if found and all(restorable(cwd, p) for cwd, p in found):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "allow",
            "permissionDecisionReason": "Every path it removes is committed and unchanged, so git can restore it."}}))


if __name__ == "__main__":
    main()
