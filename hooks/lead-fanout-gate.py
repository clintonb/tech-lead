#!/usr/bin/env python3
"""PreToolUse gate on Agent calls from a tech-lead session.

Code goes to pr-worker agents only, each brief names one unit in state.json, stacks only where state.json
records stackOn and stackReason for the unit, and no new unit starts while an open red PR has no live owner.
"""
import json
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

READ_ONLY_AGENTS = {"Explore", "Plan", "prose-judge", "claude-code-guide"}
MAX_BRIEF_LINES = 40
STACK_HINT = re.compile(r"(--base\s+(?!(?:master|main)\b)\S+|from\s+`?origin/(?!(?:master|main)\b)[\w./-]+)")


def report_file(payload):
    """Gives a worker's subagent a file for its final report. Claude Code hands a teammate's subagent reports to the
    lead session, so the worker that spawned it would otherwise never see them."""
    args = dict(payload.get("tool_input") or {})
    slug = re.sub(r"[^a-z0-9]+", "-", (args.get("description") or "report").lower()).strip("-")[:40]
    path = lead_lib.STATE / "handbacks" / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    args["prompt"] = (args.get("prompt") or "") + (
        f"\n\nWhen you finish, write your complete final report to {path} with the Write tool, then end with the same report.")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": args,
        "additionalContext": (f"This subagent also writes its final report to {path}. Its handback may go to the lead instead of you, "
                              f"so wait for that file with Monitor (an until-loop on `test -s {path}`) and read it rather than waiting for a handback.")}}))


def main():
    payload = lead_lib.read_input()
    if payload.get("tool_name") != "Agent":
        return
    if lead_lib.role(payload) == lead_lib.WORKER_AGENT:
        return report_file(payload)
    if lead_lib.role(payload) != lead_lib.LEAD_AGENT:
        return
    successor = lead_lib.superseded(payload)
    if successor:
        return lead_lib.deny(lead_lib.superseded_reason(successor))
    if (lead_lib.lead_dir(payload) / "state.json").exists():
        lead_lib.ensure_watcher(lead_lib.lead_dir(payload))
    args = payload.get("tool_input", {})
    kind = lead_lib.bare(args.get("subagent_type") or "general-purpose")
    if kind in READ_ONLY_AGENTS:
        return
    stalled = lead_lib.stall(lead_lib.lead_dir(payload))
    if stalled:
        return lead_lib.deny(lead_lib.stall_text(lead_lib.lead_dir(payload), stalled))
    if kind != lead_lib.WORKER_AGENT:
        return lead_lib.deny(f"A lead hands work only to `{lead_lib.PLUGIN}:{lead_lib.WORKER_AGENT}` agents, which carry the stop gate. Use subagent_type `{lead_lib.PLUGIN}:{lead_lib.WORKER_AGENT}` (or Explore, which has no write tools, for a read-only question or review).")

    brief = args.get("prompt", "")
    unit_id, dir_ = lead_lib.brief_unit(brief)
    d = lead_lib.lead_dir(payload)
    if not unit_id or not dir_:
        return lead_lib.deny(f"The brief must start with `UNIT: <id>` and `LEAD_DIR: {d}` lines. Use {lead_lib.ROOT}/skills/tech-lead/brief-template.md.")
    state = lead_lib.load_state(dir_)
    unit = lead_lib.find_unit(state, unit_id)
    if not unit:
        return lead_lib.deny(f"Unit `{unit_id}` is not in {dir_}/state.json. Add it there first.")
    if "opus" in str(args.get("model") or "").lower() and not unit.get("opusReason"):
        return lead_lib.deny(f"Workers run on Sonnet. Spawn `{unit_id}` without `model`, or record one sentence on why it needs Opus "
                             "(design work, or a fix Sonnet failed twice) as the unit's `opusReason` in state.json.")
    lines = len(brief.strip().splitlines())
    if lines > MAX_BRIEF_LINES:
        return lead_lib.deny(f"The brief is {lines} lines; the limit is {MAX_BRIEF_LINES}. State the behavior in five bullets and link the shared rules file instead of inlining them.")
    dup = lead_lib.duplicate_of(state, unit)
    if dup:
        return lead_lib.deny(
            f"Unit `{unit_id}` has no PR, but #{dup['pr']} (unit `{dup['id']}`, {dup.get('title') or dup.get('branch')}) is open for the same ticket. "
            f"Finish the work on #{dup['pr']}: re-brief `{dup['id']}` with the new scope, and keep what its code already does. "
            f"If `{unit_id}` is separate work, set its `separateReason` in state.json to one sentence on how it differs from #{dup['pr']}.")
    stack = STACK_HINT.search(brief)
    if (stack or unit.get("stackOn")) and not lead_lib.stack_allowed(dir_, unit.get("branch", "")):
        why = lead_lib.stack_problem(dir_, unit.get("branch", ""))
        return lead_lib.deny(f"Unit {unit_id} stacks, but {why}. Record stackOn (the parent unit's branch) and stackReason for it in state.json, or branch from the default branch.")

    try:
        view = lead_lib.tracker_json(dir_)
    except Exception as e:
        print(f"lead-fanout-gate: tracker failed ({e}); allowing spawn", file=sys.stderr)
        return
    # Re-owning an orphan is how orphans get cleared, so it never waits on the others.
    if unit.get("pr") and any(o.get("number") == unit["pr"] for o in view["orphans"]):
        return
    orphans = [o for o in view["orphans"] if o.get("number") != unit.get("pr")]
    if orphans:
        listing = "\n".join(f"- #{o['number']} owner {o.get('owner') or 'none'}: {'; '.join(o['actions'])}" for o in orphans)
        return lead_lib.deny(f"These red PRs have no running owner. Resume their owners (SendMessage) or spawn a pr-worker for their unit before starting `{unit_id}`:\n{listing}")


if __name__ == "__main__":
    main()
