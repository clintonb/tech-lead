#!/usr/bin/env python3
"""PermissionRequest hook: records each approval prompt in a lead session, and tells the lead at once.

Claude Code keeps no record of which call raised a prompt, so a session that sits on one can't say what it was. This
hook never answers the prompt. It logs the tool, the input and the agent to LEADS/permission-prompts.log, and writes a
PROMPT line to the lead's inbox so the lead can change the step that prompted.
"""
import datetime
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402


def main():
    payload = lead_lib.read_input()
    if not lead_lib.role(payload) and not lead_lib.session_project(payload):
        return
    args = payload.get("tool_input") or {}
    what = args.get("command") or args.get("file_path") or json.dumps(args)[:300]
    who = lead_lib.bare(payload.get("agent_type")) or "lead"
    entry = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "session": payload.get("session_id"),
             "agent": payload.get("agent_id") or who, "tool": payload.get("tool_name"), "input": what[:2000]}
    lead_lib.LEADS.mkdir(parents=True, exist_ok=True)
    with open(lead_lib.LEADS / "permission-prompts.log", "a") as f:
        f.write(json.dumps(entry) + "\n")
    project = lead_lib.session_project(payload)
    if project:
        inbox = lead_lib.LEADS / project / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        with open(inbox / "lead.log", "a") as f:
            f.write(f"{entry['at']} PROMPT {entry['agent']} is waiting on an approval prompt for {entry['tool']}: {what[:300]}. "
                    f"Tell {lead_lib.owner()} in one line, and change that step so it runs without a prompt.\n")


if __name__ == "__main__":
    main()
