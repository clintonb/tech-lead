#!/usr/bin/env python3
"""SubagentStart hook: gives a pr-worker the plugin settings it needs, read when it starts rather than substituted into its
agent prompt, where an unconfigured plugin leaves the literal placeholder."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402


def main():
    payload = lead_lib.read_input()
    if lead_lib.bare(payload.get("agent_type")) != lead_lib.WORKER_AGENT:
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": (
        f"tech-lead settings. {lead_lib.settings_text()} Post exactly that review request comment after each push, and start every "
        f"thread reply that asks the review bot to reconsider with @{lead_lib.option('review_bot').strip() or '<bot>'}. "
        f"Rules: {lead_lib.ROOT}/skills/tech-lead/worker-rules.md, then {lead_lib.DATA}/worker-rules.md if it exists.")}}))


if __name__ == "__main__":
    main()
