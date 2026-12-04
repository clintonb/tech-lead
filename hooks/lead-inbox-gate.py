#!/usr/bin/env python3
"""Stop gate for tech-lead sessions: every question the owner asked has a recorded answer or owner, and inbox-wait.sh watches the inbox, so watcher lines always wake the lead."""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

WAIT = lead_lib.TRACKER / "inbox-wait.sh"
ANSWER = lead_lib.TRACKER / "answer.py"
ASK = lead_lib.BIN / "ask.py"


def alive(pidfile):
    try:
        os.kill(int(pidfile.read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def unread(inbox):
    log, off = inbox / "lead.log", inbox / ".lead.offset"
    if not log.exists():
        return ""
    data = log.read_bytes()
    try:
        seen = int(off.read_text().strip())
    except (OSError, ValueError):
        seen = 0
    seen = 0 if seen > len(data) else seen
    off.write_text(str(len(data)))
    return data[seen:].decode(errors="replace").strip()


def main():
    payload = lead_lib.read_input()
    if lead_lib.role(payload) != lead_lib.LEAD_AGENT or payload.get("stop_hook_active"):
        return
    d = lead_lib.lead_dir(payload)
    lead_lib.capture_plan_feedback(d, payload.get("transcript_path"))
    if lead_lib.closed(lead_lib.load_state(d)):
        return
    # The lead just worked, so a watcher that paused for lack of work starts again.
    if (d / "state.json").exists():
        lead_lib.ensure_watcher(d)
    away = lead_lib.offline_since(d)
    # A production write still needs the owner while they're away, so a reply about a recorded consent ask stands.
    consent_asks = [x for x in lead_lib.load_asks(d) if x.get("status") == "open" and x.get("kind") == "consent"]
    asking = lead_lib.ASKS_OWNER.search(lead_lib.last_assistant_text(payload)) if away and not consent_asks else None
    if asking:
        return print(json.dumps({"decision": "block", "reason": (
            f"{lead_lib.owner()} is offline ({away}), and your reply asks them for a decision (\"{asking.group(0)}\"). Nobody will answer until they are back, "
            f"so the work would sit all night. Decide it now with the simplest rule consistent with their rulings, record it with "
            f"`{lead_lib.BIN / 'decide.py'} {d} \"<question>\" \"<decision>\" \"<why>\"`, send it to the worker, and rewrite the reply as a report of what you decided. "
            "Never hold a PR or a review thread open waiting for them.")}))
    untracked = [] if away else lead_lib.unrecorded_questions(d, lead_lib.last_assistant_text(payload))
    if untracked:
        listing = "\n".join(f"- {q}" for q in untracked)
        return print(json.dumps({"decision": "block", "reason": (
            f"Your reply asks {lead_lib.owner()} questions the tracker doesn't show:\n{listing}\n\nRecord each one with `{ASK} {d} \"<question>\"`, "
            "which checks it against their rulings first. Apply the ruling it quotes instead of asking. "
            f"When {lead_lib.owner()} answers, run `{ASK} {d} --answered <aN> \"<answer>\"`. "
            f"If a sentence isn't a question for {lead_lib.owner()}, rewrite it as a statement.")}))
    unanswered = [q for q in lead_lib.load_questions(d) if q["status"] == "open"]
    if unanswered:
        listing = "\n".join(f"- {q['id']}: {q['text']}" for q in unanswered)
        return print(json.dumps({"decision": "block", "reason": (
            f"{lead_lib.owner()}'s questions have no recorded answer:\n{listing}\n\nFor each one, record the answer you gave in one or two sentences with "
            f"`{ANSWER} {d} <id> \"<answer>\"`. If someone is still finding out, use `--pending \"<who and what>\"`, and record the answer when it arrives. "
            f"Use `--drop` for one that wasn't really a question. The tracker shows these to {lead_lib.owner()}.")}))
    sitting = lead_lib.unstarted_problems(d)
    if sitting:
        return print(json.dumps({"decision": "block", "reason": (
            "These units have no PR and nobody is working them:\n" + "\n".join(sitting) + "\n\n"
            "Start each one now with a pr-worker. If one truly has to wait, set its status to `blocked` and `blockedOn` to the PR (`#1234`) "
            f"or unit id it waits for, and tell {lead_lib.owner()} in its own message what is held and why. Use `dropped` only when "
            f"{lead_lib.owner()} dropped it.")}))
    inbox = d / "inbox"
    if alive(inbox / ".lead.waiter"):
        return
    lines = unread(inbox)
    reason = f"Nothing is watching your inbox, so watcher lines would sit unread while you are idle. Start `{WAIT} {d}` with Bash run_in_background before ending the turn. It exits on the next inbox line, which wakes you. Act on that line, then start it again. Don't use a Monitor for this: Monitors expire after 30 minutes."
    if lines:
        reason = f"Unread inbox lines. Act on every ORPHAN and OVERLOADED line first:\n{lines[-4000:]}\n\n" + reason
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
