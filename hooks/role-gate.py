#!/usr/bin/env python3
"""PreToolUse gate for pr-worker agents and the tech-lead.

Workers push only through ready-push.sh and open draft PRs against the repo's default branch. The lead never pushes or opens PRs,
and writes files only under its lead directory or the session scratchpad.
"""
import json
import pathlib
import re
import shlex
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

GIT_PUSH = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?push\b")
# Only at a command position, so a string that mentions the command (a printf, a grep) is not an attempt to run it.
PR_CREATE = re.compile(r"(?:^|[;&|(`]|\n|\$\()\s*gh\s+pr\s+create\b")
# Paradev sessions started or driven by the lead run without the worker hooks: no stop gate, prose gate or ready-push.
OUTSIDE_WORKER = re.compile(r"\b(superset|paradev)\s+(workspaces\s+create|agents\s+create|terminals\s+(send|create))\b")
DB_WRITE = re.compile(r"\b(psql|mysql|sqlite3|pgcli)\b[\s\S]*\b(insert|update|delete|alter|drop|truncate|create)\s", re.I)
REDIRECT = re.compile(r"(?:^|[^<>&0-9=-])(?:\d?>>?|\btee(?:\s+-a)?)\s*['\"]?([^\s'\";&|)]+)")
DEV_WORK = re.compile(r"\b(typecheck|tsc|lint|check-format|prettier|format|jest|test|compile|git\s+(push|rebase|commit|merge|cherry-pick))\b")
PARK_WHO = "|".join(re.escape(w) for w in {"me", "his", "her", "their", "the owner", lead_lib.owner().lower()})
OWNER_PARK = re.compile(rf"\b(wait (for|on|until) ({PARK_WHO})|until ({PARK_WHO})|pending ({PARK_WHO})|(for|on) ({PARK_WHO})'?s? (call|decision|answer|ok))\b", re.I)
PARK = re.compile(rf"\b(you can stop|stop until|stop for now|hold (off|the push)|keep holding|wait (for|on|until) ({PARK_WHO})|until (you hear back|{PARK_WHO})|pending ({PARK_WHO})|(for|on) ({PARK_WHO})'?s? (call|decision|answer|ok))\b", re.I)
THREAD_REPLY = re.compile(r"(say\.sh|/replies\b|resolveReviewThread)")
TOP_LEVEL_COMMENT = re.compile(r"\bgh\s+pr\s+(comment|review)\b|\bgh\s+api\b.*\b(issues/\d+/comments|pulls/\d+/reviews)\b(?!\S*/).*\s(-f|-F|--field|--raw-field|--input)\s")
PR_READY = re.compile(r"(?:^|[;&|(`]|\n|\$\()\s*gh\s+pr\s+ready\b")
REWRITE_WORDS = re.compile(r"\b(rebas|restack|force[- ]?push|force-with-lease|history rewrite|rewrit)", re.I)
PERMISSION_WORDS = re.compile(r"\b(permission|approv|allow|consent|OK\b|sign[- ]off|classifier)", re.I)
PR_RETITLE = re.compile(r"\bgh\s+pr\s+edit\b.*\s--(title|body|body-file)\b")


def arg(tokens, name):
    for i, t in enumerate(tokens):
        if t == name and i + 1 < len(tokens):
            return tokens[i + 1]
        if t.startswith(name + "="):
            return t.split("=", 1)[1]
    return None


def main():
    payload = lead_lib.read_input()
    project = lead_lib.register_lead(payload)
    if project:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": (
            f"This session writes the {project} lead's state, so it is now registered as that project's tech-lead. "
            f"{lead_lib.owner()}'s prompts go to {lead_lib.LEADS / project}/directives.md and the lead gates apply. Load the tech-lead skill now if you haven't.")}}))
    role = lead_lib.role(payload)
    tool = payload.get("tool_name")
    if role == lead_lib.WORKER_AGENT:
        why = context_gate(payload, tool)
        if why:
            return lead_lib.deny(why)
    successor = lead_lib.superseded(payload)
    if successor:
        return lead_lib.deny(lead_lib.superseded_reason(successor))
    if role == lead_lib.LEAD_AGENT and tool in ("Write", "Edit"):
        path = payload.get("tool_input", {}).get("file_path", "")
        if not lead_may_write(path):
            return lead_lib.deny(f"The lead writes only its own state under {lead_lib.LEADS}, plans, memories or the scratchpad. Code changes go to a pr-worker.")
        return
    command = payload.get("tool_input", {}).get("command", "") if tool == "Bash" else ""
    lab = lead_lib.option("lab_cli").strip()
    if role and lab and re.search(rf"(^|[\s;&|(`$]){re.escape(lab)}\s+[a-z]", command) and DEV_WORK.search(command):
        return lead_lib.deny(f"`{lab}` is for lab runs only. Typecheck, lint, format, specs, commits, rebases and pushes run in the local worktree.")
    if role == lead_lib.LEAD_AGENT and tool == "SendMessage":
        return park_gate(payload)
    if tool != "Bash" or role not in (lead_lib.WORKER_AGENT, lead_lib.LEAD_AGENT):
        return
    cmd = payload.get("tool_input", {}).get("command", "")

    if TOP_LEVEL_COMMENT.search(cmd) and not (lead_lib.review_request() and lead_lib.review_request().lower() in cmd.lower()):
        return lead_lib.deny("Answer a review comment inside its thread (`gh api .../pulls/<n>/comments/<id>/replies`), then resolve that thread by ID. A top-level PR comment or review is only for the review request.")

    if PR_READY.search(cmd):
        problem = ready_size_problem(payload, cmd)
        if problem:
            return lead_lib.deny(f"Not ready: {problem}.")

    if role == lead_lib.LEAD_AGENT:
        if GIT_PUSH.search(cmd) or PR_CREATE.search(cmd) or "ready-push.sh" in cmd:
            return lead_lib.deny("The lead does not push or open PRs. Send the work to the unit's pr-worker.")
        if re.search(r"\b(decide|ask)\.py\b", cmd) and REWRITE_WORDS.search(cmd) and PERMISSION_WORDS.search(cmd):
            return lead_lib.deny(
                f"Rebasing, restacking or force pushing a branch your units wrote never needs {lead_lib.owner()} or a decision. Have the owning "
                "worker run `cd <worktree> && ready-push.sh <worktree> <lead-dir> --force-with-lease` alone in its call, which needs no approval. "
                "If the permission check still refuses that, it's a harness bug: report it to the harness maintainer (a `tech-lead-trainer` "
                "session in ListAgents, if one runs), and keep every unit building meanwhile.")
        if PR_RETITLE.search(cmd):
            why = pr_edit_gate(payload, cmd)
            if why:
                return lead_lib.deny(why)
        if THREAD_REPLY.search(cmd):
            return lead_lib.deny("The PR's owner replies to and resolves its own threads. Send the finding to the owner and let it fix, reply and resolve.")
        if OUTSIDE_WORKER.search(cmd):
            return lead_lib.deny(f"Every unit goes to a `{lead_lib.PLUGIN}:{lead_lib.WORKER_AGENT}` agent (the Agent tool), in any repo. A session started or driven another way runs without the stop gate, prose gate, ready-push and rounds gate, and the tracker can't see whether it is running.")
        if DB_WRITE.search(cmd):
            return lead_lib.deny(f"The lead doesn't change data. A data change goes to a pr-worker, and a production one runs once {lead_lib.owner()} has asked for it (the worker checks with consent.py).")
        for target in REDIRECT.findall(cmd):
            if re.search(r"[/.~]", target) and target != "/dev/null" and not target.startswith("$") and not lead_may_write(target, payload.get("cwd")):
                return lead_lib.deny(f"The lead writes only its own state under {lead_lib.LEADS}, plans, memories or the scratchpad, from Bash too (`{target}`). Code changes go to a pr-worker.")
        return

    if GIT_PUSH.search(cmd) and "ready-push.sh" not in cmd:
        return lead_lib.deny(f"Push only through `{lead_lib.BIN}/ready-push.sh <repo> <lead-dir> [--force-with-lease]`. It runs the static checks and the base gate first.")
    whole = lead_lib.whole_repo_check_problem(cmd)
    if whole:
        return lead_lib.deny(whole)
    tests = lead_lib.test_run_problem(cmd, payload.get("cwd"))
    if tests:
        return lead_lib.deny(tests)
    if rounds_gate(payload, cmd):
        return
    if PR_RETITLE.search(cmd):
        brief = lead_lib.brief_unit(lead_lib.first_user_text(lead_lib.own_transcript(payload)))
        why = pr_edit_gate(payload, cmd, brief) if brief[0] else "A worker edits only its own unit's PR, and this worker's brief names no unit. Send the text to the lead."
        if why:
            return lead_lib.deny(why)
    if PR_CREATE.search(cmd):
        try:
            tokens = shlex.split(cmd[PR_CREATE.search(cmd).start():].split("&&")[0])
        except ValueError:
            tokens = cmd.split()
        default = lead_lib.default_branch(payload.get("cwd"))
        base = arg(tokens, "--base") or arg(tokens, "-B") or default
        if "--draft" not in tokens and "-d" not in tokens:
            return lead_lib.deny("Open the PR as a draft (`--draft`).")
        repo = arg(tokens, "--repo") or arg(tokens, "-R") or lead_lib.repo_slug(payload.get("cwd"))
        try:
            files = lead_lib.local_additions(payload.get("cwd") or ".", base)
        except Exception:
            files = []
        head = arg(tokens, "--head") or arg(tokens, "-H") or lead_lib.current_branch(payload.get("cwd"))
        problem = lead_lib.size_problem(lead_lib.lead_dir(payload), repo, head, files)
        if problem:
            return lead_lib.deny(f"Don't open this PR: {problem}. Tell the lead the split you propose (files, lines and base for each PR) before opening any.")
        if base != default:
            head = arg(tokens, "--head") or arg(tokens, "-H") or ""
            d = lead_lib.lead_dir(payload)
            if not head:
                return lead_lib.deny(f"PRs target {default} unless the lead recorded this stack. Pass --head explicitly.")
            if not lead_lib.stack_allowed(d, head, base):
                return lead_lib.deny(f"PRs target {default} unless the lead recorded this stack, and {lead_lib.stack_problem(d, head, base)}. Ask the lead.")


def ready_size_problem(payload, cmd):
    try:
        tokens = shlex.split(cmd[PR_READY.search(cmd).start():].split("&&")[0])
    except ValueError:
        tokens = cmd.split()
    if "--undo" in tokens:
        return None
    repo = arg(tokens, "--repo") or arg(tokens, "-R") or lead_lib.repo_slug(payload.get("cwd"))
    ref = next((t for t in tokens[3:] if not t.startswith("-") and t not in (repo,)), None)
    if ref is None:
        ref = lead_lib.current_branch(payload.get("cwd"))
    try:
        branch, files = lead_lib.pr_additions(repo, ref)
    except Exception:
        return None
    return lead_lib.size_problem(lead_lib.lead_dir(payload), repo, branch, files)


def lead_may_write(path, cwd=None):
    p = pathlib.Path(path).expanduser()
    p = p if p.is_absolute() else pathlib.Path(cwd or ".") / p
    # Both spellings: a lead dir can be a symlink, and resolving it alone moves it outside LEADS.
    paths = {str(p.absolute()), str(p.resolve())}
    allowed = [str(lead_lib.LEADS), str(lead_lib.LEADS.resolve()), str(lead_lib.CONFIG_HOME / "plans"), str(lead_lib.HOME / "plans"),
               "/private/tmp/", "/tmp/", "/private/var/folders/", *lead_lib.memory_dirs()]
    return any(x.startswith(tuple(allowed)) for x in paths)


ROUNDS_LIMIT = 3  # keep equal to ROUNDS_LIMIT in build.mjs
MIN_ANALYSIS_BYTES = 300
# The deep review runs at round 2 and every third round after, so it finds the holes before rounds pile up.
DEEP_REVIEW_FIRST, DEEP_REVIEW_EVERY = 2, 3
# A PR that grows past both limits since its first review request is taking on findings outside its brief.
GROWTH_FACTOR, GROWTH_MIN_LINES = 2, 300


def skill_gate(d, number, transcript, rounds):
    """Why the worker must run a skill before this review request, or None. Credit lives in <d>/quality so a replacement
    worker inherits it, and each deep review run counts toward one checkpoint only."""
    q = pathlib.Path(d) / "quality"
    cleanup = lead_lib.option("cleanup_skill").strip()
    mark = q / f"{number}-cleanup"
    if cleanup and not mark.exists():
        if not lead_lib.skills_run(transcript, cleanup):
            return (f"Before the first review of #{number}, run the `{cleanup}` skill on the branch's whole diff and commit what it fixes. "
                    "A reviewer's round is the expensive way to find slop.")
        q.mkdir(parents=True, exist_ok=True)
        mark.write_text(transcript)
    deep = lead_lib.option("deep_review_skill").strip()
    if not deep or rounds < DEEP_REVIEW_FIRST:
        return None
    checkpoint = DEEP_REVIEW_FIRST + DEEP_REVIEW_EVERY * ((rounds - DEEP_REVIEW_FIRST) // DEEP_REVIEW_EVERY)
    mark = q / f"{number}-deep-{checkpoint}"
    if mark.exists():
        return None
    credited = 0
    for m in q.glob(f"{number}-deep-*"):
        path, _, count = m.read_text().rpartition(":")
        if path == transcript and count.isdigit():
            credited = max(credited, int(count))
    runs = lead_lib.skills_run(transcript, deep)
    if runs <= credited:
        return (f"#{number} has had {rounds} review rounds with findings. Before requesting another, run the `{deep}` skill on the branch's "
                "whole diff, prove or disprove each finding, and fix every confirmed one in one commit. It finds the remaining holes at once "
                "instead of one per round.")
    q.mkdir(parents=True, exist_ok=True)
    mark.write_text(f"{transcript}:{runs}")
    return None


def context_gate(payload, tool):
    """Past its baseline plus WORKER_CONTEXT_BUDGET, a worker only writes its handoff note and tells the lead. Every call re-reads the whole
    context, so a long-lived worker costs several times what a fresh one with a short note does."""
    transcript = lead_lib.own_transcript(payload)
    over = lead_lib.over_context(transcript, lead_lib.WORKER_CONTEXT_BUDGET)
    if not over:
        return None
    size, limit = over
    unit_id, d = lead_lib.brief_unit(lead_lib.first_user_text(transcript))
    if not unit_id or not d:
        return None
    note = lead_lib.worker_handoff_note(d, unit_id)
    target = (payload.get("tool_input") or {}).get("file_path") or ""
    if tool == "SendMessage" or (tool in ("Write", "Edit") and target and pathlib.Path(target).resolve() == note.resolve()):
        return None
    return (f"Your context is {size // 1000}k tokens, past your {limit // 1000}k limit, and every call re-reads all of it. "
            f"Hand off now. Commit any finished work. Write {note} with your worktree, branch, PR, what's done, the exact next step, "
            f"uncommitted changes and every open review thread by ID. Then SendMessage the lead `HANDOFF {unit_id}: {note}` and stop. "
            "A fresh worker continues from the note.")


def pr_edit_gate(payload, cmd, brief=None):
    """Why this `gh pr edit` of a title or body is refused. A worker edits only its own unit's PR, and nobody overwrites
    text someone else edited."""
    unit_id, d = brief or (None, None)
    d = d or lead_lib.lead_dir(payload)
    state = lead_lib.load_state(d) or {}
    try:
        tokens = shlex.split(cmd[PR_RETITLE.search(cmd).start():].split("&&")[0].split(";")[0])
    except ValueError:
        return "Couldn't parse this `gh pr edit`. Run it alone, with the PR number, `--title` and `--body-file <path>`."
    number = next((int(t) for t in tokens[3:] if t.isdigit()), None)
    if unit_id:
        unit = lead_lib.find_unit(state, unit_id) or {}
        number = number or unit.get("pr")
        if not number or number != unit.get("pr"):
            return f"A worker edits only its own unit's PR (#{unit.get('pr') or 'none yet'}). Send other PRs' text to the lead."
    else:
        unit = next((u for u in state.get("units", []) if number and u.get("pr") == number), {})
    repo = arg(tokens, "--repo") or arg(tokens, "-R") or unit.get("repo") or state.get("repo") or lead_lib.repo_slug(payload.get("cwd"))
    if not number or not repo:
        return "Name the PR by number (and `--repo` outside its checkout), so its current text can be checked first."
    body = arg(tokens, "--body")
    path = arg(tokens, "--body-file") or arg(tokens, "-F")
    if path:
        try:
            body = pathlib.Path(payload.get("cwd") or ".", path).expanduser().read_text()
        except OSError as e:
            return f"Couldn't read the body file ({e})."
    try:
        return lead_lib.pr_edit_problem(d, repo, number, arg(tokens, "--title") or arg(tokens, "-t"), body)
    except Exception as e:
        return f"Couldn't read #{number}'s current text from GitHub ({str(e).strip()[:160]}), so an owner edit can't be ruled out. Try again shortly."


def rounds_gate(payload, cmd):
    """True when it denied a review request: the cleanup skill hasn't run before the first review, the deep review skill hasn't
    run at its checkpoint, or the PR is past ROUNDS_LIMIT rounds with findings and the worker hasn't written its analysis."""
    request = lead_lib.review_request()
    if not request or request.lower() not in cmd.lower() or not re.search(r"\bgh\s+(pr\s+comment|api)\b", cmd):
        return
    transcript = lead_lib.own_transcript(payload)
    unit_id, d = lead_lib.brief_unit(lead_lib.first_user_text(transcript))
    if not d:
        return
    state = lead_lib.load_state(d) or {}
    unit = lead_lib.find_unit(state, unit_id) or {}
    m = re.search(r"\bgh\s+pr\s+comment\s+(\d+)", cmd)
    number = int(m.group(1)) if m else unit.get("pr")
    repo_arg = re.search(r"(?:--repo|-R)[=\s]+(\S+)", cmd)
    repo = repo_arg.group(1) if repo_arg else unit.get("repo") or state.get("repo")
    if not number or not repo:
        return
    try:
        pr = lead_lib.pr_state(repo, number)
    except Exception as e:
        lead_lib.deny(f"Couldn't read #{number}'s review rounds from GitHub ({str(e).strip()[:160] or type(e).__name__}), so the "
                      "review request can't be checked. If GitHub's rate limit is spent, wait for its reset "
                      "(`gh api rate_limit --jq .resources.graphql.reset`), then request the review again.")
        return True
    rounds = pr.get("reviewRounds", 0)
    why = lead_lib.proof_problem(d, unit, pr.get("headRefOid") or pr.get("head"))
    if why:
        lead_lib.deny(why)
        return True
    why = skill_gate(d, number, transcript, rounds)
    if why:
        lead_lib.deny(why)
        return True
    why = growth_gate(d, number, unit, pr.get("additions") or 0)
    if why:
        lead_lib.deny(why)
        return True
    if rounds < ROUNDS_LIMIT:
        return
    note = pathlib.Path(d) / "rounds" / f"{number}-{rounds}.md"
    if note.exists() and note.stat().st_size >= MIN_ANALYSIS_BYTES:
        return
    lead_lib.deny(
        f"#{number} has had {rounds} review rounds with findings, so another round of one-at-a-time fixes won't converge. "
        f"Before requesting review {rounds + 1}, write {note}: every finding from every round, which ones you proved real "
        "(a failing spec, or the exact code path and inputs) and which you declined with evidence, how many live records each one "
        "affects (a count from production, not a reading of the code), what the real ones have in common, "
        "and the design change that removes that cause instead of guarding each case. A finding no live record hits gets the smallest "
        "guard that fixes it, in this PR. Make that change, send the lead the file's path, "
        "then request the review."
    )
    return True


def growth_gate(d, number, unit, additions):
    """Why a review request is refused because the PR has grown far past its size at the first request, or None."""
    mark = pathlib.Path(d) / "quality" / f"{number}-size"
    if not mark.exists():
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(additions))
        return None
    first = int(mark.read_text().strip() or 0)
    if additions <= max(first * GROWTH_FACTOR, first + GROWTH_MIN_LINES) or str(unit.get("growthReason") or "").strip():
        return None
    return (f"#{number} has grown from {first} to {additions} added lines since its first review request. Review findings are "
            "pulling work into it that its brief didn't ask for. Send the lead the findings that grew it, with how many live records "
            "each one affects. The lead re-briefs a smaller design, or records the unit's `growthReason` in state.json, before "
            "you request another review.")


def park_gate(payload):
    """A red PR is never parked: the lead may not tell its owner to stop or wait while it is red."""
    tool_input = payload.get("tool_input", {})
    message = tool_input.get("message")
    shutdown = isinstance(message, dict) and message.get("type") == "shutdown_request"
    text = str(message.get("reason", "")) if isinstance(message, dict) else message
    if not isinstance(text, str) or not (shutdown or PARK.search(text)):
        return
    d = lead_lib.lead_dir(payload)
    away = lead_lib.offline_since(d)
    if away and OWNER_PARK.search(text):
        return lead_lib.deny(
            f"{lead_lib.owner()} is offline ({away}), so nothing parked on them moves until they're back. Decide it with the simplest rule consistent "
            f"with their rulings, record it with `{lead_lib.BIN / 'decide.py'} {d} \"<question>\" \"<decision>\" \"<why>\"`, and send the worker the decision instead.")
    state = lead_lib.load_state(d) or {}
    for unit in state.get("units", []):
        if unit.get("owner") != tool_input.get("to") or unit.get("status") in (*lead_lib.HOLD, *lead_lib.DONE) or not unit.get("pr"):
            continue
        try:
            pr = lead_lib.pr_state(unit.get("repo") or state["repo"], unit["pr"])
        except Exception:
            continue
        if pr["state"] == "red" and shutdown:
            return lead_lib.deny(
                f"#{pr['number']} is red ({'; '.join(pr['actions'])}), and stopping its owner leaves it orphaned. "
                f"Every finding the reviewer still lists gets built in this PR, with a base PR underneath when it needs one, or disproved on its thread. None waits for {lead_lib.owner()}. "
                f"To replace a stuck owner, spawn the new pr-worker first (it becomes the unit's owner), then stop the old one.")
        if pr["state"] == "red":
            return lead_lib.deny(
                f"#{pr['number']} is red ({'; '.join(pr['actions'])}). Its owner keeps working until it is not. "
                f"Send the blockers to fix instead. Every finding the reviewer still lists gets fixed, or disproved with evidence the reviewer accepts. None is escalated to {lead_lib.owner()}. "
                f"If {lead_lib.owner()} didn't ask for this PR or parked it, set the unit's status to paused, blocked or dropped in {d}/state.json first, then tell the owner to stop."
            )


if __name__ == "__main__":
    main()
