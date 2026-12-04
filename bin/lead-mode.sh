#!/usr/bin/env bash
# Usage: lead-mode.sh <project> | off   Switches the calling Claude session into (or out of) tech-lead mode.
set -euo pipefail
SID="${CLAUDE_CODE_SESSION_ID:?run this from inside a Claude Code session}"
LEADS="${TECH_LEAD_HOME:-$HOME/.claude}/leads"; DIR="$LEADS/.sessions"; mkdir -p "$DIR"
if [[ "${1:-}" == off ]]; then rm -f "$DIR/$SID"; echo "Session $SID is no longer a tech lead."; exit 0; fi
PROJECT="${1:-$(basename "$PWD")}"
mkdir -p "$LEADS/$PROJECT"
printf '%s\n' "$PROJECT" > "$DIR/$SID"
# The newest session to take a project holds it. The hooks stop any earlier lead of it from acting.
printf '%s\n' "$SID" > "$LEADS/$PROJECT/holder"
echo "Session $SID is now the tech lead for $PROJECT. Lead dir: $LEADS/$PROJECT"
# Point the tracker at this session's transcript now: no owner prompt may follow when handoff.py started this session.
python3 - "$LEADS/$PROJECT" "$SID" "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" <<'PY'
import glob, json, pathlib, sys
d, sid, config = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
path = d / "session.json"
prev = json.loads(path.read_text()) if path.exists() else {}
found = glob.glob(f"{config}/projects/*/{sid}.jsonl")
if prev.get("session_id") != sid and found:
    path.write_text(json.dumps({"transcript_path": found[0], "session_id": sid, "compactions": 0}))
    note = d / "handoff.md"
    if prev.get("session_id") and note.exists():
        print(f"You took over from session {prev['session_id']}. Read {note} before anything else, then give each open unit a fresh owner "
              "whose brief names its worktree, branch and next step: the last lead's workers stopped with it.")
PY
