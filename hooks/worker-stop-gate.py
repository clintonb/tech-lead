#!/usr/bin/env python3
"""SubagentStop and TeammateIdle gate for pr-worker agents: a worker may not stop while its PR is red.

Waiting (static checks or review still running), yellow and green are allowed, and the lead's orphan sweep resumes
the worker if a late check turns the PR red. Fails open on GitHub errors so a flaky API never traps a worker.
"""
import hashlib
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402


EVENT = {}
LOG = lead_lib.LEADS / "stop-gate.log"
# The same blockers refused this many times in a row means the worker can't clear them itself (a commit signer that
# won't unlock, a deny rule). Blocking again only burns tokens, so the stop goes through and the lead hears about it.
MAX_SAME_BLOCKS = 3


def block(reason):
    with open(LOG, "a") as f:
        f.write(f"{lead_lib.now_local()} {EVENT.get('hook_event_name')} {EVENT.get('teammate_name') or EVENT.get('agent_type')}: BLOCK {reason.splitlines()[0]}\n")
    if EVENT.get("hook_event_name") == "TeammateIdle":
        print(reason, file=sys.stderr)
        sys.exit(2)
    print(json.dumps({"decision": "block", "reason": reason}))


def teammate_transcript(payload):
    """TeammateIdle carries no transcript path; teammates write under the lead session's subagents directory."""
    lead = pathlib.Path(payload.get("transcript_path", ""))
    name = payload.get("teammate_name") or ""
    found = sorted((lead.parent / lead.stem / "subagents").glob(f"agent-a{name}-*.jsonl"), key=lambda p: p.stat().st_mtime)
    return str(found[-1]) if found else ""


def main():
    payload = lead_lib.read_input()
    EVENT.update(payload)
    if payload.get("hook_event_name") == "TeammateIdle":
        path = teammate_transcript(payload)
    elif lead_lib.role(payload) == lead_lib.WORKER_AGENT:
        kind = lead_lib.stopping_agent_type(payload)
        if kind and kind != lead_lib.WORKER_AGENT:
            return
        path = payload.get("agent_transcript_path", "")
    else:
        return
    unit_id, dir_ = lead_lib.brief_unit(lead_lib.first_user_text(path))
    if not unit_id or not dir_:
        return
    d = pathlib.Path(dir_)
    state = lead_lib.load_state(d)
    if lead_lib.closed(state):
        return
    name = payload.get("teammate_name")
    # A worker past the context limit stops once its handoff note is written. A fresh worker picks the unit up.
    note = lead_lib.worker_handoff_note(d, unit_id)
    if lead_lib.over_context(path, lead_lib.WORKER_CONTEXT_BUDGET) and note.exists() and time.time() - note.stat().st_mtime < 3600:
        return
    # A worker whose unit the lead put on hold idles with local commits: no push, no review request.
    if (lead_lib.find_unit(state, unit_id) or {}).get("status") in lead_lib.HOLD:
        return
    owned = [u for u in (state or {}).get("units", []) if u.get("id") == unit_id or (name and u.get("owner") == name)]
    blockers, no_pr = [], []
    for unit in owned:
        if unit.get("kind") == "lab" or unit.get("status") in (*lead_lib.HOLD, *lead_lib.DONE):
            continue
        ref = unit.get("pr") or unit.get("branch")
        if not ref:
            blockers.append(f"Unit {unit['id']} has no branch in {d}/state.json. Ask the lead to set it, then open the draft PR against the default branch.")
            continue
        try:
            pr = lead_lib.pr_state(unit.get("repo") or state["repo"], ref)
        except Exception as e:
            print(f"worker-stop-gate: could not read PR state for {ref} ({e}); skipping it", file=sys.stderr)
            continue
        if pr["state"] == "none":
            no_pr.append(unit["id"])
        elif pr["state"] == "red":
            blockers.append(f"PR #{pr['number']} is red:\n  - " + "\n  - ".join(pr["actions"]))
    if no_pr and not blockers and no_pr_stop(d, no_pr, path):
        return
    if no_pr:
        blockers.append(f"No open PR for {', '.join(no_pr)}. Push through {lead_lib.BIN}/ready-push.sh and open the draft PR against the default "
                        "branch. If the unit needs no change (its premise was wrong), never open a PR to get past this: send the lead your "
                        "evidence in one message, then stop again, and the lead drops the unit.")
    if blockers and stuck(d, unit_id, path, blockers):
        return
    if blockers:
        request = f"comment `{lead_lib.review_request()}`, " if lead_lib.review_request() else ""
        block(
            "You own PRs that are not ready, so you cannot stop yet. Work them in this order: push a rebase that resolves a "
            f"conflict first, then CI failures, then review threads. Push through {lead_lib.BIN}/ready-push.sh, " + request +
            "and reply to and resolve every thread by ID. If a commit won't sign, commit unsigned (`git -c commit.gpgsign=false commit`). "
            "If something only the lead or owner can clear blocks you, tell the lead what it is. If the lead told you to hold "
            "a unit, ask it to set that unit's status to `blocked` in state.json: held units never block your stop.\n- " + "\n- ".join(blockers)
        )


def no_pr_stop(d, units, path):
    """True on the second stop of a worker whose units have no PR and nothing else blocking. The first stop is refused
    with the choice of opening the PR or reporting that no change is needed. The second tells the lead to decide."""
    mark = lead_lib.STATE / "stop-gate" / ("nopr-" + hashlib.sha256(f"{d}:{path}".encode()).hexdigest()[:16])
    mark.parent.mkdir(parents=True, exist_ok=True)
    if not mark.exists():
        mark.write_text("1")
        return False
    (d / "inbox").mkdir(exist_ok=True)
    with open(d / "inbox" / "lead.log", "a") as f:
        f.write(f"{lead_lib.now_local()} NOPR {', '.join(units)}: its worker stopped without a PR. Read its last message: drop the unit "
                "if it found no change is needed, or re-brief it.\n")
    return True


def stuck(d, unit_id, path, blockers):
    """True once the same blockers were refused MAX_SAME_BLOCKS times in a row. Tells the lead once."""
    sig = hashlib.sha256("\n".join(blockers).encode()).hexdigest()[:16]
    mark = lead_lib.STATE / "stop-gate" / hashlib.sha256(f"{d}:{unit_id}:{path}".encode()).hexdigest()[:16]
    mark.parent.mkdir(parents=True, exist_ok=True)
    prev_sig, count = (mark.read_text().split() + ["", "0"])[:2] if mark.exists() else ("", "0")
    count = int(count) + 1 if prev_sig == sig else 1
    mark.write_text(f"{sig} {count}")
    if count < MAX_SAME_BLOCKS:
        return False
    if count == MAX_SAME_BLOCKS:
        (d / "inbox").mkdir(exist_ok=True)
        with open(d / "inbox" / "lead.log", "a") as f:
            f.write(f"{lead_lib.now_local()} STUCK {unit_id}: its owner stopped {MAX_SAME_BLOCKS} times on the same blockers and can't clear them alone: "
                    + "; ".join(b.replace("\n", " ") for b in blockers) + ". Find what blocks it (a signer, a permission, a decision) and clear it, or reassign.\n")
    return True

if __name__ == "__main__":
    main()
