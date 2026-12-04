#!/usr/bin/env python3
"""Usage: handoff.py <project> [--when-settled | --check]

Replaces a project's lead session with a fresh one in the same Paradev workspace. It appends each open unit's worktree
state to handoff.md, starts a Claude session there with `/tech-lead:lead <project>`, waits until that session holds the
project, then closes the old lead's terminal, which stops its workers too.

--when-settled waits for the old lead to finish its turn first, for restarts the lead didn't ask for (a plugin update).
--check only says whether the lead can be replaced automatically (exit 0) or not (exit 2).
Run from inside the old lead, it detaches, since closing that terminal ends the process that started it.
Exit 2: the lead isn't a Paradev session on this machine, so the owner has to restart it.
Exit 3: no session leads the project on this machine, so there is nothing to replace.
"""
import datetime
import glob
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

CLAIM_TIMEOUT_S = 600
SETTLE_TIMEOUT_S = 3600
PARADEV = os.environ.get("TECH_LEAD_PARADEV", "paradev")
CONFIG = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude")


def run(*args, timeout=120):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"{' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def session_row(sid):
    """The running Claude process for a session id, from its sessions file, or None."""
    for f in glob.glob(str(CONFIG / "sessions" / "*.json")):
        try:
            row = json.loads(pathlib.Path(f).read_text())
        except (OSError, ValueError):
            continue
        if row.get("sessionId") == sid:
            try:
                os.kill(row["pid"], 0)
                return row
            except (OSError, KeyError, TypeError):
                return None
    return None


def paradev_ids(pid):
    env = subprocess.run(["ps", "eww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    ws = re.search(r"\bPARADEV_WORKSPACE_ID=(\S+)", env)
    term = re.search(r"\bPARADEV_TERMINAL_ID=(\S+)", env)
    return (ws.group(1), term.group(1)) if ws and term else (None, None)


def claude_command(project):
    """The owner's Paradev `claude` preset with its standing flags, minus the prompt flags.

    A terminal, not `agents create`: the preset's prompt flags may start Claude in plan mode, where the new lead plans and
    asks instead of taking over.
    """
    try:
        rows = json.loads(run(PARADEV, "agents", "list", "--local", "--json"))
        rows = rows if isinstance(rows, list) else rows.get("agents") or rows.get("result") or []
        preset = next(r for r in rows if r.get("presetId") == "claude")
        words = [preset.get("command") or "claude", *preset.get("args", [])]
    except (RuntimeError, StopIteration, ValueError, AttributeError):
        words = ["claude"]
    return shlex.join([*words, f"/tech-lead:lead {project}"])


def other_leads(project, keep):
    """Running sessions besides `keep` that were switched to lead this project."""
    rows = []
    for f in (lead_lib.LEADS / ".sessions").glob("*"):
        try:
            mapped = f.read_text().strip()
        except OSError:
            continue
        if mapped == project and f.name != keep:
            row = session_row(f.name)
            if row:
                rows.append((f.name, row))
    return rows


def worktrees(repo_hint):
    out = subprocess.run(["git", "-C", repo_hint, "worktree", "list", "--porcelain"], capture_output=True, text=True).stdout
    by_branch = {}
    for block in out.split("\n\n"):
        path = re.search(r"^worktree (.+)$", block, re.M)
        branch = re.search(r"^branch refs/heads/(.+)$", block, re.M)
        if path and branch:
            by_branch[branch.group(1)] = path.group(1)
    return by_branch


def git(path, *args):
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True).stdout.strip()


def unit_lines(state, cwd):
    trees = worktrees(cwd)
    lines = []
    for u in state.get("units", []):
        if u.get("status") in lead_lib.DONE:
            continue
        branch = u.get("branch") or ""
        path = trees.get(branch)
        where = "no worktree on this machine"
        if path:
            dirty = len([x for x in git(path, "status", "--porcelain").splitlines() if x])
            ahead = git(path, "rev-list", "--count", "@{u}..HEAD") or "?"
            where = f"{path} at {git(path, 'rev-parse', '--short', 'HEAD')}, {ahead} commit(s) not pushed, {dirty} changed file(s)"
        lines.append(f"- {u.get('id')}: {u.get('status', 'open')}, PR {u.get('pr') or '-'}, branch {branch or '-'}, owner {u.get('owner') or '-'}. {where}")
    return lines


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        sys.exit(__doc__)
    project, settle = args[0], "--when-settled" in sys.argv
    d = lead_lib.LEADS / project
    session = json.loads((d / "session.json").read_text()) if (d / "session.json").exists() else {}
    old = lead_lib.holder(d) or session.get("session_id")
    row = session_row(old) if old else None
    if not row:
        print(f"NOT RUNNING {project}: no session leads it on this machine.")
        sys.exit(3)
    workspace, terminal = paradev_ids(row["pid"])
    if not workspace:
        print(f"RESTART {project}: its lead isn't a Paradev session, so it can't be replaced automatically. Start one with `/tech-lead:lead {project}`.")
        sys.exit(2)

    if "--check" in sys.argv:
        print(f"CAN HAND OFF {project}: lead session {old} in Paradev workspace {workspace}")
        return

    if os.environ.get("CLAUDE_CODE_SESSION_ID") == old and not os.environ.get("TECH_LEAD_HANDOFF_DETACHED"):
        log = open(d / "handoff.log", "a")
        subprocess.Popen([sys.executable, __file__, *sys.argv[1:]], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         start_new_session=True, env={**os.environ, "TECH_LEAD_HANDOFF_DETACHED": "1"})
        print(f"Handing off {project}: a successor starts in this Paradev workspace, and this session closes once it holds the project. "
              f"Progress goes to {d / 'handoff.log'}. End your turn now.")
        return

    if settle:
        run(PARADEV, "agents", "wait", "--local", "--workspace", workspace, "--terminal", terminal, "--until", "settled",
            "--timeout", str(SETTLE_TIMEOUT_S), timeout=SETTLE_TIMEOUT_S + 60)

    state = lead_lib.load_state(d) or {}
    stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    with open(d / "handoff.md", "a") as f:
        f.write(f"\n\n## Units at handoff ({stamp}, from session {old})\n\n" + ("\n".join(unit_lines(state, row.get("cwd") or os.getcwd())) or "(none open)") + "\n")

    created = json.loads(run(PARADEV, "terminals", "create", "--local", "--json", "--workspace", workspace,
                             "--cwd", row.get("cwd") or os.getcwd(), "--command", claude_command(project)))
    print(f"{stamp} started a successor for {project}: {json.dumps(created)[:300]}", flush=True)

    deadline = time.time() + CLAIM_TIMEOUT_S
    while time.time() < deadline:
        if lead_lib.holder(d) not in (None, old):
            break
        time.sleep(5)
    else:
        print(f"RESTART {project}: the successor didn't take the project within {CLAIM_TIMEOUT_S // 60} minutes, so the old lead stays open.")
        sys.exit(1)

    successor = lead_lib.holder(d)
    run(PARADEV, "terminals", "close", "--local", "--workspace", workspace, "--terminal", terminal)
    (lead_lib.LEADS / ".sessions" / old).unlink(missing_ok=True)
    # An older lead left running by an earlier restart still drives its own workers, against the same worktrees and clones.
    for sid, other in other_leads(project, successor):
        ws, term = paradev_ids(other["pid"])
        if ws:
            run(PARADEV, "terminals", "close", "--local", "--workspace", ws, "--terminal", term)
            (lead_lib.LEADS / ".sessions" / sid).unlink(missing_ok=True)
            print(f"Closed {project}'s older lead session {sid} too.")
        else:
            print(f"RESTART {project}: older lead session {sid} is still running outside Paradev. Close it by hand.")
    print(f"Handed off {project}: session {successor} leads it, and the old lead's terminal is closed.")


if __name__ == "__main__":
    main()
