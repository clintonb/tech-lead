#!/usr/bin/env python3
"""SessionStart and UserPromptSubmit hook for tech-lead sessions.

UserPromptSubmit appends the owner's prompt to the directives ledger. SessionStart (startup, resume, compact) re-injects
the ledger and the unit list, because compaction summaries drop standing orders.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

NOT_HUMAN = ("<task-notification", "<teammate-message", "<agent-message", "<cross-session-message", "[Cross-session", "<system-reminder", "<local-command", "<command-",
             "This session is being continued", "Another Claude session sent a message")
INJECT_BYTES = 12_000
ROTATE_AFTER = 3
ANSWER = lead_lib.TRACKER / "answer.py"
BUILD = lead_lib.TRACKER / "build.mjs"
WAIT = lead_lib.TRACKER / "inbox-wait.sh"


def main():
    payload = lead_lib.read_input()
    if payload.get("hook_event_name") == "SessionStart":
        lead_lib.save_options()
    if lead_lib.role(payload) != lead_lib.LEAD_AGENT:
        return
    d = lead_lib.lead_dir(payload)
    event = payload.get("hook_event_name")
    if not lead_lib.holder(d) and payload.get("session_id"):
        (d / "holder").write_text(payload["session_id"])
    if (d / "state.json").exists():
        lead_lib.ensure_watcher(d)
    lead_lib.ensure_resumer()
    lead_lib.capture_plan_feedback(d, payload.get("transcript_path"))

    if event == "UserPromptSubmit":
        # A session switched with /lead had its SessionStart before it was a lead, so session.json, which tells the
        # tracker which workers are running, can be missing or name an earlier session.
        prev_path = d / "session.json"
        prev = json.loads(prev_path.read_text()) if prev_path.exists() else {}
        if payload.get("transcript_path") and prev.get("session_id") != payload.get("session_id"):
            prev_path.write_text(json.dumps({"transcript_path": payload["transcript_path"], "session_id": payload.get("session_id"), "compactions": 0}))
            print(lead_lib.handoff_text(d, prev.get("session_id")))
        prompt = (payload.get("prompt") or "").strip()
        if prompt and not prompt.startswith(NOT_HUMAN) and not lead_lib.UNATTENDED_CMD.match(prompt):
            lead_lib.append_directive(d, prompt)
        stalled = lead_lib.stall(d)
        if stalled:
            print(lead_lib.stall_text(d, stalled))
        over = lead_lib.over_context(payload.get("transcript_path"), lead_lib.LEAD_CONTEXT_BUDGET)
        state = lead_lib.load_state(d)
        if over and not lead_lib.closed(state) and (state or {}).get("units"):
            size, limit = over
            print(f"ROTATE NOW: your context is {size // 1000}k tokens, past your {limit // 1000}k limit, and every turn re-reads all of it. "
                  f"Before any other work, write a handoff to {d}/handoff.md (what each worker is doing, open questions, what you were about to do), "
                  f"then run `{lead_lib.BIN / 'handoff.py'} {d.name}`. It starts your successor and closes this session once the successor holds "
                  f"the project. Don't ask {lead_lib.owner()} to restart you.")
        toggle = lead_lib.UNATTENDED_CMD.match(prompt)
        if toggle:
            on = toggle.group(1).lower() == "on"
            lead_lib.set_unattended(on)
            if on:
                print(f"Unattended mode is on for every lead. Don't ask {lead_lib.owner()} anything until it's off. Decide each open question "
                      f"yourself, record it with `{lead_lib.BIN / 'decide.py'} {d} \"<question>\" \"<decision>\" \"<why>\" [--pr <url>]`, and keep every unit moving. "
                      "Production writes and deploys still need the owner's consent: record each one consent.py refused with `ask.py <lead-dir> --consent <unit> \"<the write>\"`.")
            else:
                pending = [x for x in lead_lib.load_decisions(d) if not x.get("reviewedAt")]
                listing = "\n".join(f"- {x['id']}: {x['question']} -> {x['decision']} ({x['why']})" for x in pending)
                print(f"Unattended mode is off. List the decisions you made while {lead_lib.owner()} was away, each in one line with its PR link, "
                      f"and ask which to change. Once they've seen them, run `{lead_lib.BIN / 'decide.py'} {d} --reviewed all`."
                      + (f"\n{listing}" if listing else "\nYou recorded none."))
            return
        if lead_lib.unattended() and prompt and not prompt.startswith(NOT_HUMAN):
            print(f"Unattended mode is still on: {lead_lib.owner()} wrote this, but keep deciding open questions with decide.py and don't ask them. "
                  "They switch it off with `unattended off`.")
        if prompt and not prompt.startswith(NOT_HUMAN):
            if lead_lib.RETIRE.search(prompt):
                print("The owner retired directives. The next session-start injection shows them as retired. Stop acting on them now.")
            waiting = [a for a in lead_lib.load_asks(d) if a["status"] == "open"]
            if waiting:
                print(f"Your open questions for {lead_lib.owner()}:\n" + "\n".join(f"- {a['id']}: {a['text']}" for a in waiting)
                      + f"\nIf this message answers one, record it with `{lead_lib.BIN / 'ask.py'} {d} --answered <aN> \"<answer>\"`, or `--drop <aN>` if it no longer matters.")
            for q in lead_lib.record_questions(d, prompt):
                print(f"{lead_lib.owner()} asked a question, recorded as {q['id']} in the tracker. Answer it in your reply, then record the answer in one or two sentences: "
                      f"`{ANSWER} {d} {q['id']} \"<answer>\"`. If finding out takes work, record who is finding out with `--pending \"<who and what>\"`, "
                      "and record the answer when it arrives. If it wasn't really a question, use `--drop`.")
            if lead_lib.memory_dir():
                print(f"If this message corrects you or states a lasting preference, save it as a feedback memory in {lead_lib.memory_dir()} "
                      "(one fact per file, indexed in MEMORY.md) before acting on it.")
        return

    if event == "SessionStart":
        prev_path = d / "session.json"
        prev = json.loads(prev_path.read_text()) if prev_path.exists() else {}
        compactions = prev.get("compactions", 0) if prev.get("session_id") == payload.get("session_id") else 0
        if payload.get("source") == "compact":
            compactions += 1
        prev_path.write_text(json.dumps({"transcript_path": payload.get("transcript_path"), "session_id": payload.get("session_id"), "compactions": compactions}))
        rotate = ""
        state = lead_lib.load_state(d)
        open_units = [u for u in (state or {}).get("units", []) if u.get("status") not in (*lead_lib.HOLD, *lead_lib.DONE)]
        # A finishing project rotates for nothing: its last units are merging and the handoff would be read by nobody.
        if compactions >= ROTATE_AFTER and open_units and not lead_lib.closed(state):
            rotate = (f"ROTATE NOW: this session has compacted {compactions} times. Before any other work, write a handoff to {d}/handoff.md "
                      f"(what each worker was doing, open questions, what you were about to do), then run `{lead_lib.BIN / 'handoff.py'} {d.name}`. "
                      f"It starts your successor and closes this session once the successor holds the project. Don't ask {lead_lib.owner()} to restart you.\n\n")
        entries = lead_lib.numbered_directives(d)
        gone = lead_lib.retired(entries)
        ledger = "\n\n".join(f"D{n} ({header})" + (f": retired by D{gone[n]}" if n in gone else f"\n{text}") for n, header, text in entries)
        if len(ledger) > INJECT_BYTES:
            ledger = "[older directives truncated; read the full ledger file]\n" + ledger[-INJECT_BYTES:]
        units = "\n".join(
            f"- {u['id']}: {u.get('status', '?')}{' on ' + u['blockedOn'] if u.get('blockedOn') else ''}, PR {u.get('pr') or '-'}, owner {u.get('owner') or '-'}, lab {u.get('lab') or 'not run'}"
            for u in (state or {}).get("units", [])
        ) or "(no state.json yet: create it before spawning workers)"
        setup = "" if lead_lib.configured() else (
            "SETUP NEEDED: the tech-lead plugin has no settings in this session (no owner name; review request and memory dir unknown). "
            "Tell the owner before anything else: run `/plugin configure tech-lead@tech-lead`, or start this lead under the config dir where the plugin is configured. "
            "Until then, ask them for the review bot's request comment before any worker posts one.\n\n")
        plan = (state or {}).get("plan")
        plan_line = f"The approved plan is {plan}. Read it before you brief, re-scope or answer a scope question, and follow it rather than re-deriving it.\n\n" if plan else ""
        memories = (f"save as memories any correction or lasting lesson from before this restart that isn't saved yet ({lead_lib.memory_dir()}, indexed in MEMORY.md). Then "
                    if lead_lib.memory_dir() else "")
        print(f"""{setup}{rotate}TECH-LEAD STATE ({payload.get('source')}). Lead dir: {d}
{lead_lib.settings_text()}
{plan_line}{lead_lib.owner()}'s directives, verbatim and in order. They outrank any summary of this conversation, and a later directive overrides an earlier one. The owner retires one with `retire D<n>`. When you relay a correction to a worker, quote it with its D number, word for word:
{ledger or '(none yet)'}

Units ({d}/state.json):
{units}

Tracker: {(state or {}).get('pageUrl') or (state or {}).get('pageId') or f'{d}/tracker/index.html'}. The watcher keeps it current; a hook restarts it if it dies.

Before anything else: {memories}reconcile open work against these directives, then run `node {BUILD} {d} --json`, give every orphan an owner, and start `{WAIT} {d}` with Bash run_in_background (not a Monitor, which expires).""")


if __name__ == "__main__":
    main()
