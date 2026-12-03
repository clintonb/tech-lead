#!/usr/bin/env python3
"""PreToolUse gate on AskUserQuestion in a tech-lead session.

The lead never asks while the owner is offline, and asks only a question ruling-check.py found no ruling for.
A pending AskUserQuestion also stops the lead routing its workers until someone answers.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402
from importlib.machinery import SourceFileLoader  # noqa: E402

check = SourceFileLoader("ruling_check", str(lead_lib.BIN / "ruling-check.py")).load_module()
CHECK = lead_lib.BIN / "ruling-check.py"


def main():
    payload = lead_lib.read_input()
    if payload.get("tool_name") != "AskUserQuestion" or lead_lib.role(payload) != lead_lib.LEAD_AGENT:
        return
    d = lead_lib.lead_dir(payload)
    who = lead_lib.owner()
    away = lead_lib.offline_since(d)
    if away:
        return lead_lib.deny(
            f"{who} is offline ({away} is the last thing they said). Don't ask, and don't park work on a question. Decide it yourself with "
            f"the simplest rule consistent with their rulings, record it with `{lead_lib.BIN / 'decide.py'} {d} \"<question>\" \"<decision>\" \"<why>\"` so the tracker lists it for review, "
            f"note it in the PR, and keep every unit moving. Report those decisions in one list when {who} is back.")
    questions = [q.get("question", "") for q in (payload.get("tool_input") or {}).get("questions", [])]
    unchecked = [q for q in questions if not (check.MARKS / check.digest(q)).exists()]
    if unchecked:
        listing = "\n".join(f"- {q}" for q in unchecked)
        return lead_lib.deny(
            f"Check each question against {who}'s rulings first:\n{listing}\n\nRun `{CHECK} {d} \"<question>\"` on the exact text. "
            f"COVERED quotes the ruling that answers it: apply it, say in one line which ruling settled it, and carry on. "
            f"Ask only the questions it calls NEW, with that same text.")
    for q in questions:
        lead_lib.record_ask(d, q)


if __name__ == "__main__":
    main()
