#!/usr/bin/env bash
# Feeds recorded tool calls to the hooks and checks each decision. The orphan and stop tests read live PR state, so they
# need an open red PR and a merged PR of yours in TEST_REPO.
# Usage: TEST_REPO=owner/name TEST_MERGED_PR=<n> tests/run.sh
set -uo pipefail
REPO="${TEST_REPO:?set TEST_REPO=owner/name}"; MERGED="${TEST_MERGED_PR:?set TEST_MERGED_PR to a merged PR number in TEST_REPO}"
ROOT=$(cd "$(dirname "$0")/.." && pwd); H="$ROOT/hooks"; T=$(mktemp -d); PASS=0; FAILN=0
# Leads, pass records and the copied settings live under TECH_LEAD_HOME, and plans under CLAUDE_CONFIG_DIR, so the run
# can't touch real ones.
export CLAUDE_CONFIG_DIR="$T/config" TECH_LEAD_HOME="$T/home"
export TECH_LEAD_NO_WATCHER=1
export CLAUDE_PLUGIN_OPTION_OWNER_NAME="Pat" CLAUDE_PLUGIN_OPTION_LAB_CLI="coder" CLAUDE_PLUGIN_OPTION_PROSE_GATE="all" CLAUDE_PLUGIN_OPTION_PUSH_GATE="all"
export LEAD_PROJECT="harness-test"; LD="$TECH_LEAD_HOME/leads/$LEAD_PROJECT"; mkdir -p "$LD"
trap 'rm -rf "$T"' EXIT
check() {
  local out; out=$(printf '%s' "$4" | python3 "$H/$3" 2>/dev/null)
  local got=allow; grep -q '"permissionDecision": "deny"' <<<"$out" && got=deny; grep -q '"decision": "block"' <<<"$out" && got=block; grep -q '"permissionDecision": "allow"' <<<"$out" && got=approve
  if [[ "$got" == "$2" ]]; then PASS=$((PASS+1)); echo "ok   $1"; else FAILN=$((FAILN+1)); echo "FAIL $1 (expected $2, got $got) ${out:0:200}"; fi
}
pre() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":sys.argv[1],"tool_name":sys.argv[2],"tool_input":json.loads(sys.argv[3]),"cwd":"/tmp"}))' "$@"; }
spawn() { python3 -c 'import json,sys; print(json.dumps({"subagent_type":sys.argv[1],"prompt":sys.argv[2]}))' "$@"; }
mk() { python3 -c 'import json,sys; print(json.dumps({"type":"user","message":{"role":"user","content":sys.argv[1]}}))' "$1" > "$T/$2.jsonl"; echo "$T/$2.jsonl"; }
stop() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"SubagentStop","agent_type":sys.argv[1],"agent_transcript_path":sys.argv[2],"stop_hook_active":False}))' "$@"; }

RED_PR=""
for n in ${TEST_RED_PR:-} $(gh pr list --repo "$REPO" --author @me --state open --limit 200 --json number --jq '.[].number'); do
  if [[ "$(node "$ROOT/tracker/pr-state.mjs" --repo "$REPO" "$n" | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"])')" == red ]]; then RED_PR=$n; break; fi
done
[[ -n "$RED_PR" ]] || { echo "no red PR of yours is open in $REPO; the orphan and stop tests need one"; exit 2; }
echo "using red PR #$RED_PR"
cat > "$LD/state.json" <<J
{"title":"t","repo":"$REPO","branchPrefixes":[],"units":[
 {"id":"red","pr":$RED_PR,"owner":"w-red"},
 {"id":"merged","pr":$MERGED,"owner":"w-m"},
 {"id":"fresh","branch":"me/new-feature","owner":null},
 {"id":"shared","branch":"me/shared-base","owner":null,"base":true},
 {"id":"loader","branch":"me/loader","owner":null},
 {"id":"stacked","branch":"me/on-base","owner":null,"stackOn":"me/shared-base","stackReason":"Uses the shared base class from the base PR."},
 {"id":"on-loader","branch":"me/on-loader","owner":null,"stackOn":"me/loader","stackReason":"Reads the table the loader PR adds."},
 {"id":"base2","branch":"me/base2","owner":null,"base":true,"stackOn":"me/shared-base","stackReason":"Adds a column to the base table."},
 {"id":"deep","branch":"me/deep","owner":null,"stackOn":"me/base2","stackReason":"Uses the column."},
 {"id":"gone","branch":"me/gone","owner":null,"status":"dropped"},
 {"id":"on-gone","branch":"me/on-gone","owner":null,"stackOn":"me/gone","stackReason":"Uses the dropped PR's parser."}]}
J

PRC="gh pr"" create"
CODE='{"file_path":"/opt/repo/src/x.ts"}'
for W in pr-worker tech-lead:pr-worker; do
  check "$W raw git push" deny role-gate.py "$(pre $W Bash '{"command":"git push --force-with-lease"}')"
done
check "worker pushes through the lab CLI" deny role-gate.py "$(pre pr-worker Bash '{"command":"coder ssh ws -- bash -lc \"cd repo && git push\""}')"
check "worker ready-push" allow role-gate.py "$(pre pr-worker Bash '{"command":"ready-push.sh ~/repo ~/.claude/leads/x --force-with-lease"}')"
check "unrecorded stacked PR" deny role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/other-feature --body-file b.md --title x\"}")"
check "non-draft PR" deny role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --body-file b.md --title x\"}")"
check "recorded stack on its base" allow role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/shared-base --head me/on-base --body-file b.md --title x\"}")"
check "recorded stack on the wrong base" deny role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/other --head me/on-base --body-file b.md --title x\"}")"
check "recorded stack on a unit that isn't a base" allow role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/loader --head me/on-loader --body-file b.md --title x\"}")"
check "stack two deep" allow role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/base2 --head me/deep --body-file b.md --title x\"}")"
check "stack on a dropped unit" deny role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --base me/gone --head me/on-gone --body-file b.md --title x\"}")"
check "worker top-level PR comment" deny role-gate.py "$(pre pr-worker Bash '{"command":"gh pr comment 1234 --body \"Fixed in abc\""}')"
check "worker posts a review body" deny role-gate.py "$(pre pr-worker Bash '{"command":"gh api repos/o/r/pulls/1234/reviews -f event=COMMENT -f body=done"}')"
check "lead top-level PR comment" deny role-gate.py "$(pre tech-lead Bash '{"command":"gh pr comment 1234 --body \"Addressed\""}')"
check "worker reads reviews" allow role-gate.py "$(pre pr-worker Bash '{"command":"gh api repos/o/r/pulls/1234/reviews/99/comments"}')"
check "worker thread reply" allow role-gate.py "$(pre pr-worker Bash '{"command":"gh api repos/o/r/pulls/1234/comments/55/replies -f body=Fixed"}')"
check "draft PR on the default branch" allow role-gate.py "$(pre pr-worker Bash "{\"command\":\"$PRC --draft --body-file b.md --title x\"}")"
check "a worker with no unit brief can't edit a PR" deny role-gate.py "$(pre pr-worker Bash '{"command":"gh pr edit 1234 --title y"}')"
check "lead git push" deny role-gate.py "$(pre tech-lead Bash '{"command":"git push"}')"
check "lead edits repo code" deny role-gate.py "$(pre tech-lead Edit "$CODE")"
check "lead writes its state" allow role-gate.py "$(pre tech-lead Write "{\"file_path\":\"$LD/state.json\"}")"
check "lead lists PRs" allow role-gate.py "$(pre tech-lead Bash '{"command":"gh pr list --author @me"}')"
check "non-lead session untouched" allow role-gate.py "$(pre "" Bash '{"command":"git push"}')"

mkdir -p "$TECH_LEAD_HOME/tech-lead"; echo '{"default":{"basePaths":["/entities/","/migrations/"]}}' > "$TECH_LEAD_HOME/tech-lead/checks.json"
strays() { printf '%s\n' "${@:2}" | python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(" ".join(lead_lib.base_unit_strays(sys.argv[2], sys.argv[3], "o/r", sys.stdin.read().split())))' "$H" "$LD" "$1"; }
expect() { if [[ "$2" == "$3" ]]; then PASS=$((PASS+1)); echo "ok   $1"; else FAILN=$((FAILN+1)); echo "FAIL $1 (expected '$3', got '$2')"; fi; }
expect "base unit with only schema files" "$(strays me/shared-base src/x/entities/a.entity.ts db/migrations/1-a.ts)" ""
expect "base unit carrying a loader" "$(strays me/shared-base src/x/entities/a.entity.ts src/x/loader.service.ts)" "src/x/loader.service.ts"
expect "non-base unit is not path-limited" "$(strays me/loader src/x/loader.service.ts)" ""
echo '{"default":{"schemaPaths":["/migrations/"]}}' > "$TECH_LEAD_HOME/tech-lead/checks.json"
schema() { printf '%s\n' "${@:2}" | python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(" ".join(lead_lib.schema_outside_base(sys.argv[2], sys.argv[3], "o/r", sys.stdin.read().split())))' "$H" "$LD" "$1"; }
expect "behavior unit carrying a migration" "$(schema me/loader db/migrations/1-a.ts src/x/loader.service.ts)" "db/migrations/1-a.ts"
expect "base unit carrying a migration" "$(schema me/shared-base db/migrations/1-a.ts)" ""
reason() { python3 - "$LD/state.json" "$1" "$2" <<'PY'
import json, sys
p, branch, why = sys.argv[1:]; s = json.load(open(p))
for u in s["units"]:
    if u.get("branch") == branch:
        u.pop("schemaReason", None) if not why else u.update(schemaReason=why)
json.dump(s, open(p, "w"))
PY
}
reason me/loader "the owner chose this PR's original form, migration included"
expect "the lead's schemaReason lets a behavior unit carry its migration" "$(schema me/loader db/migrations/1-a.ts src/x/loader.service.ts)" ""
reason me/loader ""
expect "session outside a lead project" "$(schema me/unknown db/migrations/1-a.ts)" ""
rm "$TECH_LEAD_HOME/tech-lead/checks.json"

check "lead spawns general-purpose with a stacked brief" deny lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn general-purpose 'Your branch is `me/next`, from `origin/me/other-feature` (#1234).')")"
check "pr-worker brief without UNIT" deny lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn tech-lead:pr-worker 'Build the vendor loader.')")"
check "stacked brief" deny lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn tech-lead:pr-worker "UNIT: fresh
LEAD_DIR: $LD
Branch from origin/me/other-feature")")"
check "new unit while an orphan exists" deny lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn tech-lead:pr-worker "UNIT: fresh
LEAD_DIR: $LD
Branch from the default branch")")"
cp "$LD/state.json" "$T/state.bak"
python3 - "$LD/state.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
next(u for u in s["units"] if u["id"] == "red")["branch"] = "me/red"
s["units"].append({"id": "on-red", "branch": "me/on-red", "stackOn": "me/red", "stackReason": "Uses red's loader."})
json.dump(s, open(p, "w"))
PY
OUT=$(pre tech-lead Agent "$(spawn tech-lead:pr-worker "UNIT: on-red
LEAD_DIR: $LD
Build on red")" | python3 "$H/lead-fanout-gate.py" 2>/dev/null)
expect "a unit stacked on a PR still in review isn't held for the review" "$(grep -c 'still in review' <<<"$OUT")" 0
cp "$T/state.bak" "$LD/state.json"
for W in pr-worker tech-lead:pr-worker; do
  check "re-owning the orphan as $W" allow lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn $W "UNIT: red
LEAD_DIR: $LD
Fix the blockers")")"
done
check "lead parks a red PR" deny role-gate.py "$(pre tech-lead SendMessage '{"to":"w-red","message":"Waiting on Pat. Stop until you hear back."}')"
RW() { python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.rewrite_problem(sys.argv[2], "me/top", "77", "me/mid", "master", [], False, "o/r") is None)' "$H" "$T/mergeorder"; }
mkdir -p "$T/mergeorder"; echo '{"repo":"o/r","units":[]}' > "$T/mergeorder/state.json"; : > "$T/mergeorder/directives.md"
expect "a stacked PR's rewrite without an order is refused" "$(RW)" False
printf '\n### 2026-12-02 22:59 PST\nMerge this stack now: https://github.com/o/r/stack/501\n' >> "$T/mergeorder/directives.md"
expect "an order to merge its stack allows the restack" "$(TECH_LEAD_TEST_STACK=501 RW)" True
expect "an order to merge another stack doesn't" "$(TECH_LEAD_TEST_STACK=502 RW)" False
check "lead shuts down a red PR's owner" deny role-gate.py "$(pre tech-lead SendMessage '{"to":"w-red","message":{"type":"shutdown_request","reason":"Only the declined P1 is left, held for later."}}')"
check "lead shuts down a worker that owns no red PR" allow role-gate.py "$(pre tech-lead SendMessage '{"to":"w-gone","message":{"type":"shutdown_request","reason":"Done."}}')"
check "lead routes blockers to a red PR" allow role-gate.py "$(pre tech-lead SendMessage '{"to":"w-red","message":"Fix the two threads, push, reply and resolve."}')"
check "lead posts thread replies" deny role-gate.py "$(pre tech-lead Bash '{"command":"say.sh 1234 PRRT_x Declining"}')"
check "PR text the judge never passed" deny pr-prose-gate.py "$(pre "" Bash "{\"command\":\"$PRC --draft --title 'feat: x' --body 'This PR introduces y'\"}")"
check "PR without explicit text" deny pr-prose-gate.py "$(pre "" Bash "{\"command\":\"$PRC --draft --fill\"}")"
check "PR wording inside a script is not a PR" allow pr-prose-gate.py "$(pre "" Bash "$(python3 -c 'import json,sys; print(json.dumps({"command": "python3 -c \x27print(\"refuses " + sys.argv[1] + " until\")\x27"}))' "$PRC")")"
CLAUDE_PLUGIN_OPTION_PROSE_GATE=off check "prose gate off" allow pr-prose-gate.py "$(pre "" Bash "{\"command\":\"$PRC --draft --fill\"}")"
check "Explore always allowed" allow lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn Explore 'find x')")"

check "lead idles with nothing watching its inbox" block lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}'
echo '[{"id":"q1","asked":"2026-11-15T00:00:00+00:00","text":"Does the export include refunds?","status":"open"}]' > "$LD/questions.json"
check "lead idles with an unanswered question" block lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}'
if grep -q "include refunds" <<<"$(printf '%s' '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}' | python3 "$H/lead-inbox-gate.py")"; then PASS=$((PASS+1)); echo "ok   stop gate lists the open question"; else FAILN=$((FAILN+1)); echo "FAIL stop gate lists the open question"; fi
rm "$LD/questions.json"
if grep -q "fresh: no owner, no PR and not held" <<<"$(printf '%s' '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}' | python3 "$H/lead-inbox-gate.py")"; then PASS=$((PASS+1)); echo "ok   lead idles on a unit nobody works"; else FAILN=$((FAILN+1)); echo "FAIL lead idles on a unit nobody works"; fi
HD="$T/held"; mkdir -p "$HD"
cat > "$HD/state.json" <<J
{"title":"t","repo":"$REPO","units":[
 {"id":"base","status":"merged"},
 {"id":"on-merged-pr","status":"blocked","blockedOn":"#$MERGED"},
 {"id":"on-merged-unit","status":"blocked","blockedOn":"base"},
 {"id":"on-open-pr","status":"blocked","blockedOn":"#$RED_PR"},
 {"id":"no-reason","status":"paused"},
 {"id":"working","owner":"w-x"}]}
J
RD="$T/unit-repo"; mkdir -p "$RD"
printf '{"title":"t","repo":"o/elsewhere","units":[{"id":"red","repo":"%s","pr":%s,"owner":"w-red"}]}' "$REPO" "$RED_PR" > "$RD/state.json"
check "stop gate reads a unit's own repo" block worker-stop-gate.py "$(stop pr-worker "$(mk "UNIT: red
LEAD_DIR: $RD" unitrepo)")"
held=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print("\n".join(lead_lib.unstarted_problems(sys.argv[2])))' "$H" "$HD")
expect "held on a merged PR" "$(grep -c "on-merged-pr: held on #$MERGED, which has merged" <<<"$held")" 1
expect "held on a merged unit" "$(grep -c "on-merged-unit: held on unit base" <<<"$held")" 1
expect "held without a reason" "$(grep -c "no-reason: paused without blockedOn" <<<"$held")" 1
expect "a unit held on an open PR is told to stack on it and start" "$(grep -c "on-open-pr: held on #.*open and pushed" <<<"$held")" 1
expect "an owned unit is fine" "$(grep -c "working" <<<"$held")" 0
check "worker stop is not the lead inbox gate" allow lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"pr-worker","stop_hook_active":false,"cwd":"/tmp"}'
for W in pr-worker tech-lead:pr-worker; do
  check "$W stops with red PR #$RED_PR" block worker-stop-gate.py "$(stop $W "$(mk "UNIT: red
LEAD_DIR: $LD
go" red)")"
done
B3="$(mk "UNIT: red
LEAD_DIR: $LD
go" stuck)"
check "stuck worker: first identical stop" block worker-stop-gate.py "$(stop pr-worker "$B3")"
check "stuck worker: second identical stop" block worker-stop-gate.py "$(stop pr-worker "$B3")"
check "stuck worker: third identical stop goes through" allow worker-stop-gate.py "$(stop pr-worker "$B3")"
if grep -q "STUCK red" "$LD/inbox/lead.log" 2>/dev/null; then PASS=$((PASS+1)); echo "ok   stuck worker is reported to the lead"; else FAILN=$((FAILN+1)); echo "FAIL stuck report"; fi
check "worker stops after merge" allow worker-stop-gate.py "$(stop tech-lead:pr-worker "$(mk "UNIT: merged
LEAD_DIR: $LD
go" merged)")"
check "worker stops with no PR opened" block worker-stop-gate.py "$(stop tech-lead:pr-worker "$(mk "UNIT: fresh
LEAD_DIR: $LD
go" fresh)")"
check "worker with no PR stops on its second try" allow worker-stop-gate.py "$(stop tech-lead:pr-worker "$T/fresh.jsonl")"
if grep -q "NOPR fresh: its worker stopped without a PR" "$LD/inbox/lead.log"; then PASS=$((PASS+1)); echo "ok   the lead hears a worker stopped without a PR"; else FAILN=$((FAILN+1)); echo "FAIL nopr line"; fi
check "other subagent types unaffected" allow worker-stop-gate.py "$(stop Explore "$(mk "UNIT: red
LEAD_DIR: $LD" ex)")"

resumed() { python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.lead_dir({"session_id": "resumed-sid", "cwd": "/tmp/elsewhere"}).name)' "$H"; }
resumed >/dev/null
expect "a resumed --agent lead keeps its lead dir without LEAD_PROJECT" "$(env -u LEAD_PROJECT bash -c "$(declare -f resumed); H='$H' resumed")" "$LEAD_PROJECT"
SID="harness-test-sid"; mkdir -p "$TECH_LEAD_HOME/leads/.sessions"; echo "$LEAD_PROJECT" > "$TECH_LEAD_HOME/leads/.sessions/$SID"
pres() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","session_id":sys.argv[1],"agent_type":sys.argv[2] or None,"tool_name":sys.argv[3],"tool_input":json.loads(sys.argv[4]),"cwd":"/tmp"}))' "$@"; }
# An approval prompt in a lead session is logged and reaches the lead's inbox.
printf '%s' "{\"hook_event_name\":\"PermissionRequest\",\"session_id\":\"$SID\",\"agent_type\":\"tech-lead:pr-worker\",\"agent_id\":\"w-x\",\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"rm -rf gen/*\"},\"cwd\":\"/tmp\"}" | python3 "$H/permission-log.py"
expect "an approval prompt is logged and reaches the lead" "$(grep -c 'rm -rf gen' "$TECH_LEAD_HOME/leads/permission-prompts.log") $(grep -c 'PROMPT w-x is waiting on an approval prompt for Bash: rm -rf gen/\*' "$LD/inbox/lead.log")" "1 1"
check "/lead session edits repo code" deny role-gate.py "$(pres "$SID" "" Edit "$CODE")"
check "/lead session writes its plan" allow role-gate.py "$(pres "$SID" "" Write "{\"file_path\":\"$CLAUDE_CONFIG_DIR/plans/p.md\"}")"
check "/lead session spawns general-purpose" deny lead-fanout-gate.py "$(pres "$SID" "" Agent "$(spawn general-purpose 'do x')")"
check "pr-worker inside a /lead session edits code" allow role-gate.py "$(pres "$SID" tech-lead:pr-worker Edit "$CODE")"
check "unmarked session edits repo code" allow role-gate.py "$(pres "other-sid" "" Edit "$CODE")"
check "agent self-approves PR text" deny pr-prose-gate.py "$(pre "" Bash '{"command":"prose-check.py --approve --body-file b.md"}')"
check "reading the prose gate log is not a prose mark" allow pr-prose-gate.py "$(pre "" Bash '{"command":"tail ~/.claude/tech-lead/state/prose-gate.log"}')"

printf '%s' '{"hook_event_name":"UserPromptSubmit","agent_type":"tech-lead:tech-lead","prompt":"Just start one PR until I have reviewed the base.","cwd":"/tmp"}' | python3 "$H/lead-session.py"
printf '%s' '{"hook_event_name":"UserPromptSubmit","agent_type":"tech-lead","prompt":"<teammate-message teammate_id=\"x\">done</teammate-message>","cwd":"/tmp"}' | python3 "$H/lead-session.py"
if grep -q "Just start one PR" "$LD/directives.md" && ! grep -q teammate "$LD/directives.md"; then PASS=$((PASS+1)); echo "ok   ledger records human prompts only"; else FAILN=$((FAILN+1)); echo "FAIL ledger"; fi
INJ=$(printf '%s' '{"hook_event_name":"SessionStart","source":"compact","agent_type":"tech-lead","transcript_path":"/tmp/x.jsonl","cwd":"/tmp"}' | python3 "$H/lead-session.py")
if grep -q "Just start one PR" <<<"$INJ" && grep -q -- "- red: " <<<"$INJ" && grep -q "Pat's directives" <<<"$INJ"; then PASS=$((PASS+1)); echo "ok   compaction re-injects directives and units"; else FAILN=$((FAILN+1)); echo "FAIL injection: ${INJ:0:300}"; fi
if grep -q '"owner_name": "Pat"' "$TECH_LEAD_HOME/tech-lead/config.json" 2>/dev/null; then PASS=$((PASS+1)); echo "ok   session start copies settings for scripts"; else FAILN=$((FAILN+1)); echo "FAIL settings copy"; fi

# Review-derived cases: Bash writes, outside sessions, data writes, command-position matching.
check "lead redirects into repo code" deny role-gate.py "$(pre tech-lead Bash '{"command":"echo x > /opt/repo/src/x.ts"}')"
check "lead redirects into its lead dir" allow role-gate.py "$(pre tech-lead Bash "{\"command\":\"echo x > $LD/notes.md\"}")"
check "lead redirects into a symlinked lead dir" allow role-gate.py "$(ln -s "$T/elsewhere" "$TECH_LEAD_HOME/leads/alias" 2>/dev/null; mkdir -p "$T/elsewhere"; pre tech-lead Write "{\"file_path\":\"$TECH_LEAD_HOME/leads/alias/handoff.md\"}")"
check "lead starts a Paradev worker" deny role-gate.py "$(pre tech-lead Bash '{"command":"superset workspaces create --name x --agent claude"}')"
check "lead types into another session" deny role-gate.py "$(pre tech-lead Bash '{"command":"superset terminals send --terminal t --text hi"}')"
check "lead writes to a database" deny role-gate.py "$(pre tech-lead Bash '{"command":"psql -h localhost -c \"UPDATE stores SET x = 1\""}')"
check "lead prints PR-create text" allow role-gate.py "$(pre tech-lead Bash "{\"command\":\"printf '%s' '$PRC'\"}")"
check "lead spawns Plan" allow lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn Plan 'review x')")"
check "PR body file behind an unset variable" deny pr-prose-gate.py "$(pre "" Bash "{\"command\":\"$PRC --draft --title x --body-file \$NOPE\"}")"

WS=$(printf '%s' '{"hook_event_name":"SubagentStart","agent_type":"tech-lead:pr-worker"}' | CLAUDE_PLUGIN_OPTION_REVIEW_BOT=rb CLAUDE_PLUGIN_OPTION_REVIEW_REQUEST=review python3 "$H/worker-start.py")
if grep -q '@rb review' <<<"$WS" && grep -q 'Owner: Pat' <<<"$WS"; then PASS=$((PASS+1)); echo "ok   worker start gets settings, with the bot mention added"; else FAILN=$((FAILN+1)); echo "FAIL worker start: ${WS:0:300}"; fi

TR="$T/lead.jsonl"
python3 -c 'import json,sys; print(json.dumps({"type":"user","toolDenialKind":"user-rejected","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"t1","is_error":True,"content":"The user doesn'"'"'t want to proceed with this tool use. To tell you how to proceed, the user said:\nKeep one Place ID field.\n\nNote: The user'"'"'s next message may contain a correction."}]}}))' > "$TR"
printf '%s' "{\"hook_event_name\":\"UserPromptSubmit\",\"agent_type\":\"tech-lead\",\"prompt\":\"retire D1\",\"transcript_path\":\"$TR\",\"cwd\":\"/tmp\"}" | python3 "$H/lead-session.py" >/dev/null
printf '%s' "{\"hook_event_name\":\"UserPromptSubmit\",\"agent_type\":\"tech-lead\",\"prompt\":\"ok\",\"transcript_path\":\"$TR\",\"cwd\":\"/tmp\"}" | python3 "$H/lead-session.py" >/dev/null
if [[ $(grep -c "Keep one Place ID field" "$LD/directives.md") == 1 ]]; then PASS=$((PASS+1)); echo "ok   plan-rejection feedback lands in the ledger once"; else FAILN=$((FAILN+1)); echo "FAIL plan feedback"; fi
INJ=$(printf '%s' '{"hook_event_name":"SessionStart","source":"startup","agent_type":"tech-lead","cwd":"/tmp"}' | python3 "$H/lead-session.py")
if grep -q "D1 (.*): retired by D" <<<"$INJ" && ! grep -q "Just start one PR" <<<"$INJ"; then PASS=$((PASS+1)); echo "ok   retired directive drops out of the injection"; else FAILN=$((FAILN+1)); echo "FAIL retire: ${INJ:0:400}"; fi
NOCFG=$(printf '%s' '{"hook_event_name":"SessionStart","source":"startup","agent_type":"tech-lead","cwd":"/tmp"}' | env -u CLAUDE_PLUGIN_OPTION_OWNER_NAME TECH_LEAD_HOME="$T/fresh" python3 "$H/lead-session.py")
if grep -q "SETUP NEEDED" <<<"$NOCFG"; then PASS=$((PASS+1)); echo "ok   unconfigured plugin is reported"; else FAILN=$((FAILN+1)); echo "FAIL setup warning"; fi
OTHER=$(printf '%s' '{"hook_event_name":"SessionStart","source":"startup","agent_type":"tech-lead","cwd":"/tmp"}' | env -u CLAUDE_PLUGIN_OPTION_OWNER_NAME CLAUDE_CONFIG_DIR="$T/other-config" python3 "$H/lead-session.py")
if ! grep -q "SETUP NEEDED" <<<"$OTHER" && grep -q "$LD" <<<"$OTHER"; then PASS=$((PASS+1)); echo "ok   another config dir finds the same lead and settings"; else FAILN=$((FAILN+1)); echo "FAIL config dir split: ${OTHER:0:300}"; fi

# A second unit for a ticket that already has an open PR is refused until the lead says how it differs.
dup() { python3 -c 'import sys, json; sys.path.insert(0, sys.argv[1]); import lead_lib; s = json.loads(sys.argv[2]); d = lead_lib.duplicate_of(s, s["units"][-1]); print(d["id"] if d else "")' "$H" "$1"; }
OLD='{"id":"ui","pr":5,"branch":"me/gtm-17-recaptcha","status":"open"}'
expect "new unit for a ticket with an open PR" "$(dup "{\"repo\":\"o/r\",\"units\":[$OLD,{\"id\":\"ui2\",\"branch\":\"me/gtm-17-bot-check\"}]}")" ui
expect "separateReason lets it through" "$(dup "{\"repo\":\"o/r\",\"units\":[$OLD,{\"id\":\"ui2\",\"branch\":\"me/gtm-17-deploy\",\"separateReason\":\"Deploy config only.\"}]}")" ""
expect "a merged PR for the ticket doesn't count" "$(dup "{\"repo\":\"o/r\",\"units\":[{\"id\":\"ui\",\"pr\":5,\"branch\":\"me/gtm-17-a\",\"status\":\"merged\"},{\"id\":\"ui2\",\"branch\":\"me/gtm-17-b\"}]}")" ""
expect "another repo's PR for the ticket doesn't count" "$(dup "{\"repo\":\"o/r\",\"units\":[{\"id\":\"api\",\"pr\":5,\"repo\":\"o/api\",\"branch\":\"me/gtm-17-a\",\"status\":\"open\"},{\"id\":\"ui2\",\"branch\":\"me/gtm-17-b\"}]}")" ""

# Workers run only the specs their change affects, named one by one.
R="$T/specs"; git init -q -b master "$R"; rg() { git -C "$R" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false "$@"; }
mkdir -p "$R/lib"; for f in a.ts a.spec.ts a.extra.spec.ts b.ts b.spec.ts sub.spec.ts alias.spec.ts c.spec.ts; do echo x > "$R/lib/$f"; done
echo "import { A } from './a';" > "$R/lib/sub.ts"; echo "import { A } from '@vori/lib/a';" > "$R/lib/alias.ts"; echo "import { B } from './b';" > "$R/lib/c.ts"
rg add -A; rg commit -qm base; rg update-ref refs/remotes/origin/master HEAD; rg symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/master
rg checkout -qb me/a; echo y >> "$R/lib/a.ts"; rg commit -qam a
jt() { check "$1" "$2" role-gate.py "$(pre pr-worker Bash "{\"command\":\"cd $R && pnpm jest --forceExit $3 2>&1 | tail\"}")"; }
jt "jest on a directory" deny "lib"
jt "jest on a name prefix" deny "lib/a"
jt "jest with only a name filter" deny "-t 'loads'"
jt "jest on a spec named after a changed file" allow "lib/a.spec.ts -t 'loads'"
jt "jest on two affected specs without a worker cap" deny "lib/a.spec.ts lib/a.extra.spec.ts"
jt "jest on two affected specs with a worker cap" allow "--maxWorkers=2 lib/a.spec.ts lib/a.extra.spec.ts"
jt "jest on a spec the branch doesn't touch" deny "lib/b.spec.ts"
jt "jest on a subclass's spec whose source imports a changed file" allow "lib/sub.spec.ts"
jt "jest on a spec whose source imports a changed file by alias" allow "lib/alias.spec.ts"
jt "jest on a spec whose source imports only unchanged files" deny "lib/c.spec.ts"
check "grep that mentions jest" allow role-gate.py "$(pre pr-worker Bash "{\"command\":\"ls node_modules/.bin | grep -E '^(tsx|jest)$'\"}")"

# check-head runs a repo's checks.json `check` command, and passes a repo with no checks so CI runs them.
CR="$T/checkrepo"; git init -q -b main "$CR"; git -C "$CR" remote add origin https://github.com/o/docs.git
git -C "$CR" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false commit -q --allow-empty -m x
git clone -q --bare "$CR" "$T/checkrepo.git"; git -C "$CR" config url."$T/checkrepo.git".insteadOf https://github.com/o/docs.git
git -C "$CR" fetch -q origin; git -C "$CR" remote set-head origin main
ch() { bash "$ROOT/bin/check-head.sh" "$CR" 2>&1; }
mkdir -p "$TECH_LEAD_HOME/tech-lead"; [[ -f "$TECH_LEAD_HOME/tech-lead/checks.json" ]] && cp "$TECH_LEAD_HOME/tech-lead/checks.json" "$T/checks.bak"
echo '{"o/docs": {"check": "echo DECLARED-CHECK-RAN"}}' > "$TECH_LEAD_HOME/tech-lead/checks.json"
expect "check-head runs the repo's declared check" "$(ch | grep -c DECLARED-CHECK-RAN)" 1
echo '{}' > "$TECH_LEAD_HOME/tech-lead/checks.json"
expect "check-head passes a repo with no checks" "$(ch | grep -c 'passed the static checks')" 1
expect "check-head never says to add a script" "$(ch | grep -ci 'in its own PR')" 0
if [[ -f "$T/checks.bak" ]]; then cp "$T/checks.bak" "$TECH_LEAD_HOME/tech-lead/checks.json"; else rm "$TECH_LEAD_HOME/tech-lead/checks.json"; fi

# Workers don't start whole-repo checks themselves, and a dead holder's check slot is reclaimed.
check "worker runs a whole-repo typecheck" deny role-gate.py "$(pre pr-worker Bash '{"command":"cd ~/repo && pnpm typecheck 2>&1 | tail"}')"
check "worker formats the whole repo" deny role-gate.py "$(pre pr-worker Bash '{"command":"pnpm format"}')"
check "worker formats named files" allow role-gate.py "$(pre pr-worker Bash '{"command":"pnpm format src/a.ts"}')"
mkdir -p "$TECH_LEAD_HOME/tech-lead/state/check-slots/1"; echo 999999 > "$TECH_LEAD_HOME/tech-lead/state/check-slots/1/pid"
echo '{"o/docs": {"check": "echo SLOT-CHECK-RAN"}}' > "$TECH_LEAD_HOME/tech-lead/checks.json"
expect "a dead holder's check slot is reclaimed" "$(TECH_LEAD_CHECK_SLOTS=1 timeout 20 bash "$ROOT/bin/check-head.sh" "$CR" 2>&1 | grep -c SLOT-CHECK-RAN)" 1
rm -f "$TECH_LEAD_HOME/tech-lead/checks.json"

# A merged or dropped unit's worktree and local branch are removed, unless the worktree has uncommitted changes.
CW="$T/cw"; git init -q -b master "$CW"; git -C "$CW" remote add origin https://github.com/o/r.git
git -C "$CW" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false commit -q --allow-empty -m x
git -C "$CW" worktree add -q -b me/done "$T/cw-done"; git -C "$CW" worktree add -q -b me/dirty "$T/cw-dirty"; echo x > "$T/cw-dirty/wip.txt"; git -C "$T/cw-dirty" add wip.txt
mkdir -p "$T/cwlead"; printf '{"repo":"o/r","repoDirs":{"o/r":"%s"},"units":[{"id":"done","branch":"me/done","status":"merged"},{"id":"dirty","branch":"me/dirty","status":"dropped"}]}' "$CW" > "$T/cwlead/state.json"
CLEAN=$(node "$ROOT/tracker/cleanup.mjs" "$T/cwlead")
expect "a merged unit's worktree is removed" "$(grep -c 'CLEANED done' <<<"$CLEAN") $([[ -d "$T/cw-done" ]] && echo kept || echo gone) $(git -C "$CW" branch --list me/done | wc -l | tr -d ' ')" "1 gone 0"
expect "a worktree with uncommitted changes stays" "$(grep -c 'CLEANUP dirty: .* has uncommitted changes' <<<"$CLEAN") $([[ -d "$T/cw-dirty" ]] && echo kept || echo gone)" "1 kept"

# A merged or closed PR's remote branch is deleted, unless an open PR is based on it.
RB="$T/rb/o/r.git"; git init -q --bare "$RB"; RW="$T/rw"; git init -q -b master "$RW"; git -C "$RW" remote add origin "$RB"
git -C "$RW" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false commit -q --allow-empty -m x
for b in me/gone me/base me/open; do git -C "$RW" push -q origin "master:refs/heads/$b"; done
mkdir -p "$T/rblead"; printf '{"repo":"o/r","repoDirs":{"o/r":"%s"},"units":[{"id":"gone","branch":"me/gone","pr":1,"status":"merged"}]}' "$RW" > "$T/rblead/state.json"
RBOUT=$(TECH_LEAD_TEST_GH_PR='{"state":"MERGED","children":0}' node "$ROOT/tracker/cleanup.mjs" "$T/rblead")
expect "a merged PR's remote branch is deleted" "$(grep -c 'deleted origin/me/gone' <<<"$RBOUT") $(git -C "$RB" branch --list me/gone | wc -l | tr -d ' ')" "1 0"
printf '{"repo":"o/r","repoDirs":{"o/r":"%s"},"units":[{"id":"base","branch":"me/base","pr":2,"status":"closed"}]}' "$RW" > "$T/rblead/state.json"
RBOUT=$(TECH_LEAD_TEST_GH_PR='{"state":"CLOSED","children":1}' node "$ROOT/tracker/cleanup.mjs" "$T/rblead")
expect "a closed PR's branch stays while an open PR is based on it" "$(grep -c 'kept origin/me/base' <<<"$RBOUT") $(git -C "$RB" branch --list me/base | wc -l | tr -d ' ')" "1 1"
printf '{"repo":"o/r","repoDirs":{"o/r":"%s"},"units":[{"id":"open","branch":"me/open","pr":3,"status":"dropped"}]}' "$RW" > "$T/rblead/state.json"
RBOUT=$(TECH_LEAD_TEST_GH_PR='{"state":"OPEN","children":0}' node "$ROOT/tracker/cleanup.mjs" "$T/rblead")
expect "a dropped unit's branch stays while its PR is open" "$(git -C "$RB" branch --list me/open | wc -l | tr -d ' ')" 1

# A worker edits its own PR's title and body, but never over text someone else edited.
EL="$TECH_LEAD_HOME/leads/edit-test"; mkdir -p "$EL"; echo '{"repo":"o/r","units":[{"id":"e","branch":"me/e","pr":42},{"id":"f","pr":43}]}' > "$EL/state.json"
echo "New body." > "$T/body.md"
EWT="$T/ew"; mkdir -p "$EWT/main/subagents"; python3 -c 'import json,sys; print(json.dumps({"type":"user","message":{"role":"user","content":"UNIT: e\nLEAD_DIR: "+sys.argv[1]+"\n"}}))' "$EL" > "$EWT/main/subagents/agent-ew.jsonl"
pedit() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","agent_id":"ew","transcript_path":sys.argv[2]+"/main.jsonl","tool_name":"Bash","tool_input":{"command":sys.argv[1]},"cwd":"/tmp"}))' "$1" "$EWT"; }
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"Old.","edited":null}' check "a worker edits its own unedited PR's body" allow role-gate.py "$(pedit "gh pr edit 42 --repo o/r --body-file $T/body.md")"
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"New body.","edited":"2026-12-04T09:00:00Z"}' check "it edits again over its own last edit" allow role-gate.py "$(pedit "gh pr edit 42 --repo o/r --title Better")"
TECH_LEAD_TEST_PR_TEXT='{"title":"Owner title","body":"New body.","edited":"2026-12-04T09:30:00Z"}' check "it never overwrites someone else's edit" deny role-gate.py "$(pedit "gh pr edit 42 --repo o/r --body-file $T/body.md")"
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"x","edited":null}' check "a worker doesn't edit another unit's PR" deny role-gate.py "$(pedit "gh pr edit 43 --repo o/r --title X")"
rm -rf "$EL/pr-text"
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"x","edited":"2026-12-04T10:00:00Z"}' check "an edited PR with no record of the harness setting it is refused" deny role-gate.py "$(pedit "gh pr edit 42 --repo o/r --title X")"
printf '\n### 2026-12-04 01:00 PST\nFix https://github.com/o/r/pull/42 when you can.\n' >> "$EL/directives.md"
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"x","edited":"2026-12-04T10:00:00Z"}' check "an owner's message about the PR from before the edit doesn't allow overwriting it" deny role-gate.py "$(pedit "gh pr edit 42 --repo o/r --title X")"
printf '\n### 2026-12-04 22:40 PST\nI never touched the body of https://github.com/o/r/pull/42. Fix it!\n' >> "$EL/directives.md"
TECH_LEAD_TEST_PR_TEXT='{"title":"T","body":"x","edited":"2026-12-04T10:00:00Z"}' check "an owner's message naming the PR after the edit allows the overwrite" allow role-gate.py "$(pedit "gh pr edit 42 --repo o/r --title X")"

# PR size: refused at create and ready, never at push, and only the lead's recorded sizeReason lets one through.
sz() { python3 -c 'import sys, json; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.size_problem(sys.argv[2], "o/r", sys.argv[3], json.loads(sys.argv[4])) is not None)' "$H" "$LD" "$@"; }
expect "PR over the size limit" "$(sz big '[["src/a.ts", 900], ["src/a.spec.ts", 400]]')" True
expect "PR under the size limit" "$(sz small '[["src/a.ts", 600]]')" False
expect "lockfile lines don't count" "$(sz lock '[["src/a.ts", 600], ["pnpm-lock.yaml", 5000]]')" False

# A stacked branch must contain the head of the PR below, since GitHub merges a stack in one go only then. ready-push
# refuses a child its parent has moved past and allows restacking it; the watcher never rebases stacked PRs itself.
G="$T/gh/o/r.git"; W="$T/work"; GL="$TECH_LEAD_HOME/leads/git"; mkdir -p "$GL" "$(dirname "$G")"
git init -q --bare -b master "$G"; git clone -q "$G" "$W" 2>/dev/null
g() { git -C "$W" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false "$@"; }
commit() { echo "$2" > "$W/$1"; g add "$1"; g commit -qm "$2"; }
commit base.txt base; g push -q origin master; g remote set-head origin master
g checkout -qb me/p; commit p1.txt p1; commit p2.txt p2; g push -q origin me/p
g checkout -qb me/c; commit c.txt c; g push -q origin me/c
echo '{"title":"g","repo":"o/r","units":[{"id":"p","pr":1,"branch":"me/p"},{"id":"c","pr":2,"branch":"me/c","stackOn":"me/p","stackReason":"Uses p."}]}' > "$GL/state.json"
rp() { READY_PUSH_GH_REPO=o/r bash "$ROOT/bin/ready-push.sh" --dry-run "$W" "$GL" 2>&1; }
expect "ready-push passes a child on its parent's head" "$(rp | grep -c 'gates passed')" 1
OLD_P=$(g rev-parse origin/me/p)
g checkout -q me/p; commit p3.txt p3; g push -q origin me/p; g checkout -q me/c
expect "ready-push refuses a child its parent has moved past" "$(rp | grep -c "doesn't contain the head of me/p")" 1
CHILD_HEAD=$(g rev-parse origin/me/c)
conflicting() { REBASE_REPO_DIR="$W" M="$ROOT/tracker/rebase.mjs" D="$GL" BASE="$1" CHILD="$CHILD_HEAD" node -e 'const e = process.env; import(e.M).then((m) => console.log(JSON.stringify(m.rebaseConflicting(e.D, { dryRun: true, prs: [{ repo: "o/r", number: 2, base: e.BASE, branch: "me/c", head: e.CHILD, conflicting: true, ...JSON.parse(e.EXTRA || "{}") }] }))))'; }
expect "watcher never rebases a stacked PR" "$(conflicting me/p)" "[]"
expect "watcher never rebases a PR in a GitHub stack" "$(EXTRA='{"stack":{"number":9}}' conflicting master)" "[]"
expect "a stacked PR's head is untouched" "$(git -C "$W" ls-remote origin me/c | cut -f1)" "$CHILD_HEAD"
g rebase -q --onto origin/me/p "$OLD_P"
expect "ready-push allows restacking a child onto its parent's new head" "$(rp | grep -c 'gates passed')" 1
g checkout -q me/p; g commit -q --amend -m "p3 amended"; g push -qf origin me/p; g checkout -q me/c
g rebase -q --onto origin/me/p "$(g rev-parse HEAD~1)"
expect "ready-push allows restacking a child onto a rewritten parent" "$(rp | grep -c 'gates passed')" 1
g push -qf origin me/c
# Once the child sits on its parent's head, a rewrite that isn't a restack is refused unless it conflicts or was ordered.
g commit -q --amend -m "c amended"
expect "ready-push refuses rewriting a stacked child" "$(rp | grep -c 'without moving it onto')" 1
expect "ready-push allows rewriting a child whose compile breaks on its parent" "$(READY_PUSH_COMPILE_FAILED=1 rp | grep -c 'gates passed')" 1
expect "ready-push allows rewriting a conflicting stacked child" "$(READY_PUSH_MERGEABLE=CONFLICTING rp | grep -c 'gates passed')" 1
# A unit with a proof command pushes only commits that passed it, so unproven code costs no CI run or review round.
g reset -q --hard origin/me/c; commit c2.txt c2
setproof() { python3 -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)); [u.update(proof=sys.argv[2]) for u in s["units"] if u["id"]=="c"]; json.dump(s,open(p,"w"))' "$GL/state.json" "$1"; }
setproof "test -f c2.txt && exit 1"
expect "ready-push refuses an unproven commit of a unit with a proof" "$(rp | grep -c "hasn't been shown")" 1
expect "a failing proof records nothing" "$(python3 "$ROOT/bin/prove.py" "$W" "$GL" >/dev/null 2>&1; echo $?; ls "$GL/proofs" 2>/dev/null | wc -l | tr -d ' ')" "1
0"
setproof "test -f c2.txt"
python3 "$ROOT/bin/prove.py" "$W" "$GL" >/dev/null 2>&1
expect "ready-push passes a commit that passed its proof" "$(rp | grep -c 'gates passed')" 1
CLAUDE_PLUGIN_OPTION_REVIEW_REQUEST="@vori-swift review" TECH_LEAD_TEST_PR_STATE='{"reviewRounds":0,"additions":10,"head":"deadbeef00"}' check "a review request for an unproven head is refused" deny role-gate.py "$(python3 - "$GL" <<'PY'
import json,sys,pathlib,tempfile
t=pathlib.Path(tempfile.mkdtemp()); main=t/"main.jsonl"; (t/"main"/"subagents").mkdir(parents=True)
(t/"main"/"subagents"/"agent-w.jsonl").write_text(json.dumps({"type":"user","message":{"role":"user","content":f"UNIT: c\nLEAD_DIR: {sys.argv[1]}\n"}})+"\n")
print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","agent_id":"w","transcript_path":str(main),"tool_name":"Bash","tool_input":{"command":"gh pr comment 2 --repo o/r --body '@vori-swift review'"},"cwd":"/tmp"}))
PY
)"
setproof ""
printf '\n### 2026-12-01 23:00 PST\nRebase me/c onto the new parent.\n' >> "$GL/directives.md"
expect "ready-push allows a rebase the owner ordered by branch" "$(rp | grep -c 'gates passed')" 1
rm "$GL/directives.md"
g reset -q --hard origin/me/c; commit c2.txt c2
expect "ready-push passes a new commit on a stacked child" "$(rp | grep -c 'gates passed')" 1
g checkout -q -b c-rebase --track origin/me/c
expect "a renamed local branch that tracks a unit's branch is pushed as that unit" "$(rp | grep -c 'dry run of me/c onto me/p, gates passed')" 1
g checkout -q me/c; g branch -q -D c-rebase
g branch -q -u origin/me/p me/c
expect "a unit's branch recreated from its base still pushes to itself, not the base it tracks" "$(rp | grep -c 'dry run of me/c onto me/p')" 1
g branch -q -u origin/me/c me/c
g checkout -q me/p; g reset -q --hard origin/me/p; g commit -q --amend -m "p2 again"
expect "ready-push refuses rewriting a parent with a child on top" "$(rp | grep -c 'the base of me/c')" 1
PGOOD=$(git -C "$W" rev-parse origin/me/p)
g reset -q --hard "$PGOOD"; g push -qf origin origin/me/c:refs/heads/me/p; g fetch -q origin
expect "ready-push lets a parent drop a child's commits pushed onto it by mistake" "$(rp | grep -c 'undoes a mistaken push')" 1
g commit -q --allow-empty -m "real parent work"; g push -qf origin HEAD:refs/heads/me/p; g reset -q --hard "$PGOOD"; g fetch -q origin
expect "ready-push still refuses dropping the parent's own commits" "$(rp | grep -c 'the base of me/c')" 1
g push -qf origin "$PGOOD:refs/heads/me/p"; g fetch -q origin; g commit -q --amend -m "p2 again"
g checkout -q master; echo other > "$W/c.txt"; g add c.txt; g commit -qm "master c"; g push -q origin master; g checkout -q me/p
expect "ready-push allows rewriting a parent whose child conflicts with master" "$(rp | grep -c 'gates passed')" 1
g checkout -q master; g reset -q --hard HEAD~1; g push -qf origin master; g checkout -q me/p
PBEFORE=$(git -C "$W" rev-parse HEAD)
g checkout -q master; echo d > "$W/d.txt"; g add d.txt; g commit -qm "master d"; g push -q origin master; g checkout -q me/p; g reset -q --hard origin/me/p; g rebase -q origin/master
expect "ready-push refuses moving a stack's bottom onto master when no check failed" "$(READY_PUSH_FAILED_CHECKS=0 rp | grep -c 'the base of me/c')" 1
expect "ready-push lets a stack's bottom move onto master when a check failed on its head" "$(READY_PUSH_FAILED_CHECKS=1 rp | grep -c 'gates passed')" 1
g reset -q --hard "$PBEFORE"; g checkout -q master; g reset -q --hard HEAD~1; g push -qf origin master; g checkout -q me/p
g checkout -q -b me/solo origin/master; commit s.txt s; g push -q origin me/solo; g commit -q --amend -m "s amended"
expect "ready-push allows rewriting a PR outside any stack" "$(rp | grep -c 'gates passed')" 1
g reset -q --hard origin/me/solo; commit s2.txt s2
expect "ready-push pushes a small change without local checks" "$(rp | grep -c 'small change pushes without local checks')" 1
g checkout -q me/c

python3 - "$LD/state.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p)); s["units"].append({"id": "whole", "branch": "whole", "status": "open", "sizeReason": "a new module that only reviews whole"}); json.dump(s, open(p, "w"))
PY
expect "lead's sizeReason lets one through" "$(sz whole '[["src/a.ts", 1300]]')" False
expect "an oversized PR without a sizeReason is refused" "$(sz big '[["src/a.ts", 1300]]')" True
mkdir -p "$TECH_LEAD_HOME/tech-lead"; printf '{"%s": {"maxAddedLines": 1}}' "$REPO" > "$TECH_LEAD_HOME/tech-lead/checks.json"
check "marking an oversized PR ready" deny role-gate.py "$(pre tech-lead Bash "{\"command\":\"gh pr ready $MERGED --repo $REPO\"}")"
check "undoing ready isn't size-gated" allow role-gate.py "$(pre tech-lead Bash "{\"command\":\"gh pr ready $MERGED --repo $REPO --undo\"}")"
rm "$TECH_LEAD_HOME/tech-lead/checks.json"
check "marking a small PR ready" allow role-gate.py "$(pre tech-lead Bash "{\"command\":\"gh pr ready $MERGED --repo $REPO\"}")"

# Questions: never while the owner is offline, and only after ruling-check calls them NEW.
ASK='{"questions":[{"question":"Should loyalty receipts record without a shopper?","header":"Loyalty","options":[{"label":"a","description":"a"},{"label":"b","description":"b"}],"multiSelect":false}]}'
printf '\n### 2026-12-01 00:50 PST\nI am going offline. Existing PRs can be adapted.\n' >> "$LD/directives.md"
check "lead asks while the owner is offline" deny lead-question-gate.py "$(pre tech-lead AskUserQuestion "$ASK")"
check "lead's reply asks the offline owner to decide" block lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp","last_assistant_message":"PR A is green.\n\nI need your call: record loyalty receipts now, or hold them?"}'
check "lead parks a worker on the offline owner" deny role-gate.py "$(pre tech-lead SendMessage '{"to":"w-sales","message":"Keep the loyalty thread open pending Pat."}')"
printf '\n### 2026-12-01 07:18 PST\nmorning\n' >> "$LD/directives.md"
check "lead asks an unchecked question" deny lead-question-gate.py "$(pre tech-lead AskUserQuestion "$ASK")"
python3 -c 'import sys, pathlib; sys.path.insert(0, sys.argv[1]); from importlib.machinery import SourceFileLoader as L; c = L("rc", sys.argv[2]).load_module(); c.MARKS.mkdir(parents=True, exist_ok=True); (c.MARKS / c.digest(sys.argv[3])).touch()' "$H" "$ROOT/bin/ruling-check.py" "Should loyalty receipts record without a shopper?"
check "lead asks a question ruling-check called NEW" allow lead-question-gate.py "$(pre tech-lead AskUserQuestion "$ASK")"
# Unattended mode: one switch for every lead; the lead decides, records each decision, and the tracker lists them.
up() { printf '%s' "{\"hook_event_name\":\"UserPromptSubmit\",\"agent_type\":\"tech-lead\",\"prompt\":\"$1\",\"cwd\":\"/tmp\"}" | python3 "$H/lead-session.py"; }
expect "unattended on switches it on" "$(up 'unattended on' | grep -c 'Unattended mode is on') $(python3 "$ROOT/bin/unattended.py" status)" "1 Unattended mode is on (since $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["since"])' "$TECH_LEAD_HOME/tech-lead/unattended.json"))."
check "lead asks while unattended" deny lead-question-gate.py "$(pre tech-lead AskUserQuestion "$ASK")"
python3 "$ROOT/bin/decide.py" "$LD" "Show grocers clock drift?" "No, admins only" "The ticket says admin-only." --pr https://github.com/o/r/pull/1 >/dev/null
DF="$T/decfind"; mkdir -p "$DF"; echo '{"repo":"o/r","units":[]}' > "$DF/state.json"
expect "a decision that parks a reviewer finding is refused" "$(TECH_LEAD_TEST_PR_STATE='{"number":7,"state":"red","actions":["vori-swift review on abc lists finding(s) still to fix or disprove: P1 Revoke tokens"]}' python3 "$ROOT/bin/decide.py" "$DF" "Build the active-device filter for #7?" "No. Keep the 5-minute window." "Risky." 2>&1 | grep -c "can't leave a reviewer finding")" 1
expect "a decision that defers a finding to the owner is refused" "$(python3 "$ROOT/bin/decide.py" "$DF" "Revoke issued tokens per vori-swift's P1?" "Not tonight, a follow-up for Pat to choose." "Needs a schema change." 2>&1 | grep -c "can't leave a reviewer finding")" 1
expect "a decision to build the fix is recorded" "$(TECH_LEAD_TEST_PR_STATE='{"number":7,"state":"red","actions":["vori-swift review on abc lists finding(s) still to fix or disprove: P1 Revoke tokens"]}' python3 "$ROOT/bin/decide.py" "$DF" "Close #7's token finding now?" "Yes, build it on a base PR." "Clinton's same-PR rule." | grep -c Recorded)" 1
DD="$T/dec"; mkdir -p "$DD"; echo '{"title":"d","repo":"o/r","units":[]}' > "$DD/state.json"; cp "$LD/decisions.json" "$DD/"
node "$ROOT/tracker/build.mjs" "$DD" >/dev/null 2>&1
expect "the tracker lists decisions and the unattended banner" "$(grep -c 'Decided while you were away (1)' "$DD/tracker/index.html") $(grep -c 'Unattended mode is on' "$DD/tracker/index.html")" "1 1"
expect "unattended off lists the decisions for review" "$(up 'unattended off' | grep -c 'd1: Show grocers clock drift? -> No, admins only') $(python3 "$ROOT/bin/unattended.py" status)" "1 Unattended mode is off."
python3 "$ROOT/bin/decide.py" "$LD" --reviewed all >/dev/null
expect "reviewed decisions leave the list" "$(python3 "$ROOT/bin/decide.py" "$LD" --list | wc -l | tr -d ' ')" 0
expect "an asked AskUserQuestion is tracked" "$(python3 -c 'import json,sys; print(any("loyalty receipts" in a["text"] for a in json.load(open(sys.argv[1]))))' "$LD/asks.json")" True
stopsay() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":False,"cwd":"/tmp","last_assistant_message":sys.argv[1]}))' "$1" | python3 "$H/lead-inbox-gate.py"; }
expect "lead's reply asks an untracked question" "$(stopsay $'PR A is green.\n\n**Decision for you:** what did you mean by "the lab"?' | grep -c "doesn't show")" 1
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from importlib.machinery import SourceFileLoader as L; c = L("rc", sys.argv[2]).load_module(); c.MARKS.mkdir(parents=True, exist_ok=True); (c.MARKS / c.digest(sys.argv[3])).touch()' "$H" "$ROOT/bin/ruling-check.py" 'What did you mean by "the lab"?'
"$ROOT/bin/ask.py" "$LD" 'What did you mean by "the lab"?' >/dev/null
expect "a recorded question passes the stop gate" "$(stopsay $'PR A is green.\n\n**Decision for you:** what did you mean by "the lab"?' | grep -c "doesn't show")" 0
expect "quoted and code questions are not the lead's" "$(stopsay $'> Why was it changed?\n\n```\nwhy?\n```\nI fixed it.' | grep -c "doesn't show")" 0
LAB=$(python3 -c 'import json,sys; print([a["id"] for a in json.load(open(sys.argv[1])) if "lab" in a["text"]][0])' "$LD/asks.json")
"$ROOT/bin/ask.py" "$LD" --answered "$LAB" "the Coder lab" >/dev/null
expect "an answered question leaves the open list" "$("$ROOT/bin/ask.py" "$LD" --list | grep -c lab)" 0
CD="$T/consent"; mkdir -p "$CD"; echo '{"units":[{"id":"console","branch":"me/console","pr":18300}]}' > "$CD/state.json"
printf '\n### 2026-12-01 09:00 PST\nRestarted by the trainer session. Deploy #18300 once checks pass.\n' > "$CD/directives.md"
expect "trainer text is not consent" "$(TECH_LEAD_CONSENT_JUDGE=off "$ROOT/bin/consent.py" "$CD" console >/dev/null 2>&1; echo $?)" 1
printf '\n### 2026-12-01 10:00 PST\nDeploy https://github.com/o/r/pull/183000 now.\n' >> "$CD/directives.md"
expect "a deploy order for another PR is not consent" "$(TECH_LEAD_CONSENT_JUDGE=off "$ROOT/bin/consent.py" "$CD" console >/dev/null 2>&1; echo $?)" 1
printf '\n### 2026-12-01 12:51 PST\nDeploy https://github.com/o/r/pull/18300 and make sure it works.\n' >> "$CD/directives.md"
expect "the owner's deploy order naming the PR is consent" "$(TECH_LEAD_CONSENT_JUDGE=off "$ROOT/bin/consent.py" "$CD" console 2>/dev/null | grep -c 12:51)" 1
check "non-lead sessions ask freely" allow lead-question-gate.py "$(pre "" AskUserQuestion '{"questions":[{"question":"x?"}]}')"

# A main session that writes a lead's state.json becomes that lead, so its prompts reach the ledger.
check "unregistered session reads a lead's state" allow role-gate.py "$(pres "reg-sid" "" Bash "{\"command\":\"cat $TECH_LEAD_HOME/leads/solo/state.json\"}")"
expect "reading doesn't register" "$([[ -f $TECH_LEAD_HOME/leads/.sessions/reg-sid ]] && echo yes || echo no)" no
printf '%s' "$(pres "reg-sid" "" Write "{\"file_path\":\"$TECH_LEAD_HOME/leads/solo/state.json\"}")" | python3 "$H/role-gate.py" >/dev/null
expect "writing a lead's state registers the session" "$(cat "$TECH_LEAD_HOME/leads/.sessions/reg-sid" 2>/dev/null)" solo

python3 - "$LD/state.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p)); s["closed"] = True; json.dump(s, open(p, "w"))
PY
check "closed project: worker stops with a red PR" allow worker-stop-gate.py "$(stop pr-worker "$(mk "UNIT: red
LEAD_DIR: $LD
go" closed)")"
check "closed project: lead idles without a waiter" allow lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}'


# Event monitor: compact lines from webhook payloads, and pr-wait reads them instead of polling GitHub.
EV="$TECH_LEAD_HOME/tech-lead/events"; mkdir -p "$EV"
compact() { M="$ROOT/tracker/events.mjs" K="$1" B="$2" node -e 'const e = process.env; import(e.M).then((m) => console.log(JSON.stringify(m.compact(e.K, JSON.parse(e.B)))))'; }
REVIEW='{"action":"submitted","repository":{"full_name":"o/r"},"pull_request":{"number":7,"head":{"sha":"abc123"}},"review":{"state":"commented","commit_id":"abc123","body":"P2 finding"},"sender":{"login":"review-bot[bot]"}}'
expect "a review becomes a compact event" "$(compact pull_request_review "$REVIEW" | python3 -c 'import json,sys; e=json.load(sys.stdin); print(e["kind"], e["pr"], e["head"], e["actor"])')" "pull_request_review 7 abc123 review-bot[bot]"
expect "a comment on an issue isn't a PR event" "$(compact issue_comment '{"action":"created","repository":{"full_name":"o/r"},"issue":{"number":8},"comment":{"body":"x"}}')" null
mkdir -p "$T/fakegh"; printf '#!/bin/sh\necho %s\n' "'[{\"submitted_at\":\"2099-01-01T00:00:00Z\",\"user\":{\"login\":\"review-bot\"},\"commit_id\":\"abc123\",\"state\":\"COMMENTED\",\"body\":\"ok\"}]'" > "$T/fakegh/gh"; chmod +x "$T/fakegh/gh"
expect "pr-wait without a monitor waits on GitHub instead" "$(PATH="$T/fakegh:$PATH" PR_WAIT_POLL_MS=0 node "$ROOT/tracker/pr-wait.mjs" o/r 7 --kind review --author review-bot --head abc --timeout 5 2>/dev/null | python3 -c 'import json,sys; e=json.load(sys.stdin); print(e["polled"], e["head"])')" "True abc123"
echo '{"repos":{"o/r":{"connected":true}}}' > "$EV/status.json"
( node "$ROOT/tracker/pr-wait.mjs" o/r 7 --kind review --author review-bot --head abc --timeout 15 > "$T/wait.out"; echo $? > "$T/wait.rc" ) &
sleep 1
compact pull_request_review "$(sed 's/"number":7/"number":9/' <<<"$REVIEW")" >> "$EV/events.jsonl"
compact pull_request_review "$REVIEW" >> "$EV/events.jsonl"
wait
expect "pr-wait wakes on its PR's review and skips another PR's" "$(cat "$T/wait.rc") $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pr"])' "$T/wait.out")" "0 7"
expect "pr-wait times out without a match" "$(node "$ROOT/tracker/pr-wait.mjs" o/r 7 --kind check --timeout 1 >/dev/null 2>&1; echo $?)" 3
# The review request needs the cleanup skill before round 1, the deep review skill at round 2 and every third round after.
QW=$(mk "$(printf 'UNIT: red\nLEAD_DIR: %s' "$LD")" quality-worker)
skill() { python3 -c 'import json,sys; print(json.dumps({"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","name":"Skill","input":{"skill":sys.argv[1]}}]}}))' "$1" >> "$QW"; }
ask_review() {
  printf '%s' "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","tool_name":"Bash","tool_input":{"command":"gh pr comment 4242 --body \"@rb review\""},"agent_transcript_path":sys.argv[1],"cwd":"/tmp"}))' "$QW")" \
    | CLAUDE_PLUGIN_OPTION_REVIEW_BOT=rb CLAUDE_PLUGIN_OPTION_REVIEW_REQUEST="@rb review" TECH_LEAD_TEST_PR_STATE="{\"reviewRounds\":$1,\"additions\":${2:-100}}" python3 "$H/role-gate.py" 2>/dev/null
}
verdict() { grep -q '"permissionDecision": "deny"' <<<"$1" && echo deny || echo allow; }
expect "first review request without the cleanup skill" "$(verdict "$(ask_review 0)")" deny
skill pstack:deslop
expect "first review request after the cleanup skill" "$(verdict "$(ask_review 0)")" allow
expect "round 2 without the deep review skill" "$(verdict "$(ask_review 2)")" deny
skill thermos
expect "round 2 after the deep review skill" "$(verdict "$(ask_review 2)")" allow
mkdir -p "$LD/rounds"; head -c 400 /dev/zero | tr '\0' x > "$LD/rounds/4242-4.md"
expect "round 4 rides on the round 2 deep review" "$(verdict "$(ask_review 4)")" allow
head -c 400 /dev/zero | tr '\0' x > "$LD/rounds/4242-5.md"
expect "round 5 needs a new deep review run" "$(verdict "$(ask_review 5)")" deny
skill pstack:thermos
expect "round 5 after a second deep review run" "$(verdict "$(ask_review 5)")" allow
QW=$(mk "$(printf 'UNIT: red\nLEAD_DIR: %s' "$LD")" quality-replacement)
head -c 400 /dev/zero | tr "\0" x > "$LD/rounds/4242-6.md"
expect "a replacement worker inherits the credit" "$(verdict "$(ask_review 6)")" allow
expect "round 3 without the analysis still denied" "$(verdict "$(ask_review 3)")" deny
expect "a PR that tripled since its first review request" "$(verdict "$(ask_review 6 450)")" deny
expect "a PR that grew a little" "$(verdict "$(ask_review 6 350)")" allow
ask_api_review() {
  printf '%s' "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","tool_name":"Bash","tool_input":{"command":"gh api repos/o/r/issues/4242/comments -f body=\"@rb review\" --jq .html_url"},"agent_transcript_path":sys.argv[1],"cwd":"/tmp"}))' "$QW")" \
    | CLAUDE_PLUGIN_OPTION_REVIEW_BOT=rb CLAUDE_PLUGIN_OPTION_REVIEW_REQUEST="@rb review" TECH_LEAD_TEST_PR_STATE="$1" python3 "$H/role-gate.py" 2>/dev/null
}
expect "a review request through gh api is gated too" "$(verdict "$(ask_api_review '{"reviewRounds":7,"additions":100}')")" deny
expect "a review request is refused when GitHub can't be read" "$(verdict "$(ask_api_review 'rate limited')")" deny
python3 - "$LD/state.json" <<'PY'
import json, sys
p = sys.argv[1]; s = json.load(open(p))
for u in s["units"]:
    if u["id"] == "red": u["growthReason"] = "The owner asked for the rewrite."
json.dump(s, open(p, "w"))
PY
expect "the lead's growthReason lets a grown PR through" "$(verdict "$(ask_review 6 450)")" allow
# A failed check is STALE 30 minutes after the push, even when the watcher first saw it later.
SD="$T/stale"; mkdir -p "$SD"; echo '{"repo":"o/r","units":[{"id":"u","pr":1,"owner":"w"}]}' > "$SD/state.json"
stale() { M="$ROOT/tracker/build.mjs" D="$SD" PUSHED="$1" ACTION="$2" node --input-type=module -e '
const e = process.env; const m = await import(e.M);
const p = { key: "1", label: "#1", url: "u", state: "red", head: "h", owner: "w", ownerLive: true, actions: [e.ACTION], waits: [], pushedAt: new Date(Date.now() - Number(e.PUSHED) * 60000).toISOString() };
const due = m.notify(e.D, { inProgress: [p], awaiting: [], autoMerging: [], orphans: [], state: JSON.parse((await import("node:fs")).readFileSync(e.D + "/state.json", "utf8")) });
console.log(Number.isFinite(due) ? "due" : "none");'; rm -f "$SD/notify-state.json"; }
stale 40 "tests failed: shard 8" >/dev/null
expect "a live owner's blocker goes to the lead's inbox for forwarding" "$(grep -c 'FOR w: #1 u is red' "$SD/inbox/lead.log") $(ls "$SD/inbox" | grep -vc '^lead.log$')" "1 0"
expect "a worker's inbox-wait exits at once" "$(timeout 5 bash "$ROOT/bin/inbox-wait.sh" "$SD" w | grep -c 'workers run no waiter')" 1
expect "a check failed since a push 40 min ago is STALE at once" "$(grep -c '^.* STALE #1' "$SD/inbox/lead.log")" 1
rm -rf "$SD/inbox"
expect "a fresh check failure isn't STALE yet, but has a deadline" "$(stale 5 "tests failed: shard 8") $(cat "$SD/inbox/lead.log" 2>/dev/null | grep -c STALE)" "due 0"
expect "an old head's new review finding isn't STALE at once" "$(stale 40 "vori-swift review lists 1 finding" >/dev/null; grep -c STALE "$SD/inbox/lead.log" 2>/dev/null || true)" 0

# A failed publish tells the lead once, while the local page stays current.
PD="$T/pub"; mkdir -p "$PD/bin"; echo '{"title":"p","repo":"o/r","units":[],"pageId":"pg1"}' > "$PD/state.json"
printf '#!/bin/sh\necho "Error: Not logged in" >&2\nexit 1\n' > "$PD/bin/superset"; chmod +x "$PD/bin/superset"
pub() { PATH="$PD/bin:$PATH" CLAUDE_PLUGIN_OPTION_TRACKER_PUBLISHER=superset node "$ROOT/tracker/build.mjs" "$PD" --publish >/dev/null 2>&1; }
pub; rm -f "$PD/tracker/published.json.keep"; python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["failedAt"]-=10*60*1000; d["hash"]="x"; json.dump(d,open(p,"w"))' "$PD/tracker/published.json"; pub
expect "a failed publish tells the lead once" "$(grep -c 'PUBLISH the tracker page failed to publish (Error: Not logged in)' "$PD/inbox/lead.log")" 1

# Reviews and failed checks reach an inbox from the event log alone, with no GitHub call.
RD="$T/route"; mkdir -p "$RD"
echo '{"repo":"o/r","units":[{"id":"u","pr":7,"owner":"w-gone"},{"id":"m","pr":8,"owner":"w","status":"merged"}]}' > "$RD/state.json"
node --input-type=module -e "
import { routeEvents } from '$ROOT/tracker/build.mjs';
routeEvents('$RD', [
  { repo: 'o/r', pr: 7, kind: 'pull_request_review', action: 'submitted', actor: 'review-bot[bot]', state: 'commented', head: 'abcdef123', body: '✅ APPROVE' },
  { repo: 'o/r', pr: 7, kind: 'check_suite', action: 'completed', conclusion: 'failure', app: 'github-actions', head: 'abcdef123' },
  { repo: 'o/r', pr: 8, kind: 'pull_request_review', action: 'submitted', actor: 'review-bot[bot]', state: 'commented', body: 'x' },
  { repo: 'o/r', pr: 7, kind: 'pull_request_review', action: 'submitted', actor: '$(gh api user --jq .login)', state: 'commented', body: 'my reply' },
]);" 2>/dev/null
expect "an APPROVE review and a failed check route to the lead when the owner is gone" "$(cut -d' ' -f2 "$RD/inbox/lead.log" 2>/dev/null | tr '\n' ' ')" "REVIEW CHECK "
# Heavy runs: the cube suite (node --test, one process per core) run twice beside a typecheck and a docker build hung the machine.
export TECH_LEAD_TEST_PRESSURE=1
mkdir -p "$T/cube"; echo '{"scripts":{"test":"node --test test/*.test.js","unit":"jest --maxWorkers=2"}}' > "$T/cube/package.json"
HB() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":sys.argv[1]},"cwd":sys.argv[2]}))' "$1" "${2:-$T}"; }
RD="$T/rd"; git init -q "$RD"; mkdir -p "$RD/gen/sub" "$RD/src"; echo a > "$RD/gen/a.ts"; echo b > "$RD/gen/sub/b.ts"; echo c > "$RD/src/c.ts"
git -C "$RD" add -A; git -C "$RD" -c user.email=t@t -c user.name=t -c commit.gpgsign=false commit -qm init
WB() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","tool_name":"Bash","tool_input":{"command":sys.argv[1]},"cwd":sys.argv[2]}))' "$1" "${2:-$RD}"; }
check "a worker deleting a committed, unchanged directory needs no approval" approve recoverable-delete.py "$(WB 'rm -rf ./gen/*')"
check "a cd into the worktree before the delete is fine" approve recoverable-delete.py "$(WB "cd $RD && rm -rf gen" /)"
check "a delete chained with another command still asks" allow recoverable-delete.py "$(WB 'rm -rf gen && pnpm orval')"
check "the worktree root still asks" allow recoverable-delete.py "$(WB "rm -rf $RD")"
check "a path outside the worktree still asks" allow recoverable-delete.py "$(WB 'rm -rf ../elsewhere')"
check "a main session without a tech-lead role is left alone" allow recoverable-delete.py "$(HB 'rm -rf gen' "$RD")"
echo x >> "$RD/gen/a.ts"
check "a directory with local edits still asks" allow recoverable-delete.py "$(WB 'rm -rf gen')"
git -C "$RD" checkout -q -- gen; echo new > "$RD/gen/new.ts"
check "a directory with untracked files still asks" allow recoverable-delete.py "$(WB 'rm -rf gen')"
rm "$RD/gen/new.ts"
check "npm test whose script is an uncapped node --test is denied" deny heavy-run-gate.py "$(HB 'cd cube && npm test > /tmp/x.log 2>&1')"
check "uncapped node --test is denied" deny heavy-run-gate.py "$(HB 'node --test test/*.test.js')"
check "node --test capped at 2 is allowed" allow heavy-run-gate.py "$(HB 'node --test --test-concurrency=2 test/a.test.js')"
check "node --test-concurrency=0 (unlimited) is denied" deny heavy-run-gate.py "$(HB 'node --test --test-concurrency=0 test/a.test.js')"
check "suite, typecheck and docker build started together are denied" deny heavy-run-gate.py "$(HB '(cd cube && node --test --test-concurrency=2 t.test.js) & (pnpm typecheck > t.log) & (docker build -t x .) & wait')"
check "jest over a directory with default workers is denied" deny heavy-run-gate.py "$(HB 'pnpm jest --forceExit shared/nest/libs/edge-agent/__tests__/')"
check "jest with --maxWorkers=8 is denied" deny heavy-run-gate.py "$(HB 'pnpm jest --maxWorkers=8 a.spec.ts b.spec.ts')"
check "jest on one spec file is allowed" allow heavy-run-gate.py "$(HB 'pnpm jest --forceExit shared/a/b.service.spec.ts')"
check "jest on two spec files with --maxWorkers=2 is allowed" allow heavy-run-gate.py "$(HB 'pnpm jest --forceExit --maxWorkers=2 a.spec.ts b.spec.ts')"
check "a package script with a capped runner is allowed" allow heavy-run-gate.py "$(HB 'cd cube && npm run unit')"
check "git commands are allowed" allow heavy-run-gate.py "$(HB 'git fetch origin & git status')"
TECH_LEAD_TEST_PRESSURE=4 check "a typecheck under critical memory pressure is denied" deny heavy-run-gate.py "$(HB 'pnpm typecheck')"
TECH_LEAD_TEST_PRESSURE=4 check "git under critical memory pressure is allowed" allow heavy-run-gate.py "$(HB 'git log -1')"
# A crash leaves a forwarder's relay hook behind; the monitor removes only hooks it recorded, then reconnects.
mkdir -p "$T/orphan" "$TECH_LEAD_HOME/tech-lead/events"
cat > "$T/orphan/gh" <<'SH'
#!/bin/sh
case "$*" in
  "api repos/o/r/hooks") echo '[{"id":5,"config":{"url":"https://webhook-forwarder.github.com/hook"}},{"id":6,"config":{"url":"https://ci.example.com"}},{"id":7,"config":{"url":"https://webhook-forwarder.github.com/hook"}}]' ;;
  *DELETE*) echo "$*" >> "$(dirname "$0")/deleted" ;;
esac
SH
chmod +x "$T/orphan/gh"; echo '{"o/r":[5]}' > "$TECH_LEAD_HOME/tech-lead/events/hooks.json"
expect "a leftover relay hook this machine made is removed, others stay" "$(TECH_LEAD_EVENTS_GH="$T/orphan/gh" M="$ROOT/tracker/events.mjs" node -e 'import(process.env.M).then(m => console.log(m.clearOrphanHooks("o/r")))'; cat "$T/orphan/deleted")" "1
api -X DELETE repos/o/r/hooks/5"
# A named teammate's payload can carry its name as agent_type; its meta file says it is a pr-worker.
TM="$T/tm"; mkdir -p "$TM/parent/subagents"; echo '{"agentType":"nrs-connect","customAgentType":"tech-lead:pr-worker"}' > "$TM/parent/subagents/agent-anrs-1.meta.json"
check "a named teammate that is a pr-worker gets the worker gates" deny role-gate.py "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"nrs-connect","agent_id":"anrs-1","transcript_path":sys.argv[1],"tool_name":"Bash","tool_input":{"command":"npx tsc --noEmit -p tsconfig.json"},"cwd":"/tmp"}))' "$TM/parent.jsonl")"
# A production write consent.py refuses is recorded as a consent ask, without the ruling judge.
CA="$TECH_LEAD_HOME/leads/consent-ask"; mkdir -p "$CA"; echo '{"units":[{"id":"u","status":"open"}]}' > "$CA/state.json"
echo -e "\n### 2026-12-04 12:57 PST\nWhat's needed to set this store up?\n" > "$CA/directives.md"
TECH_LEAD_CONSENT_JUDGE=off python3 "$ROOT/bin/ask.py" "$CA" --consent u "Connect store 1 in production" >/dev/null 2>&1
expect "a refused production write is recorded as a consent ask" "$(python3 -c 'import json,sys; a=json.load(open(sys.argv[1]))[-1]; print(a["kind"], a["status"])' "$CA/asks.json")" "consent open"
# A force push through ready-push.sh on a unit's own branch needs no approval.
PA="$T/pa"; git init -q "$PA"; git -C "$PA" -c user.email=t@t -c user.name=t -c commit.gpgsign=false commit -q --allow-empty -m i; git -C "$PA" checkout -q -b me/unit-a
PL="$TECH_LEAD_HOME/leads/push-allow"; mkdir -p "$PL"; echo '{"units":[{"id":"a","branch":"me/unit-a","status":"open"}]}' > "$PL/state.json"
check "a worker's force push through ready-push on its unit's branch needs no approval" approve push-allow.py "$(WB "cd $PA && ready-push.sh $PA $PL --force-with-lease 2>&1 | tail -5" /)"
check "a force push with git directly still asks" allow push-allow.py "$(WB "cd $PA && git push --force-with-lease" /)"
check "nvm setup and a log file in a temp dir don't stop the approval" approve push-allow.py "$(WB "cd $PA && . ~/.nvm/nvm.sh >/dev/null && nvm use >/dev/null && ready-push.sh $PA $PL --force-with-lease > /tmp/push.log 2>&1" /)"
check "output written over a file outside temp and lead dirs still asks" allow push-allow.py "$(WB "cd $PA && ready-push.sh $PA $PL --force-with-lease > ~/.bashrc" /)"
check "a temp-dir redirect that climbs out with .. still asks" allow push-allow.py "$(WB "cd $PA && ready-push.sh $PA $PL --force-with-lease > /tmp/../etc/x" /)"
check "ready-push chained with another command still asks" allow push-allow.py "$(WB "cd $PA && ready-push.sh $PA $PL --force-with-lease && gh pr merge 1" /)"
check "ready-push with extra git push arguments still asks" allow push-allow.py "$(WB "ready-push.sh $PA $PL --force-with-lease origin main" /)"
check "a worker's rebase onto master chained with its force push needs no approval" approve push-allow.py "$(WB "cd $PA && git fetch origin master && git rebase origin/master && ready-push.sh $PA $PL --force-with-lease" /)"
RBT="$T/rbw/main/subagents"; mkdir -p "$RBT"; python3 -c 'import json,sys; print(json.dumps({"type":"user","message":{"role":"user","content":"UNIT: a\nLEAD_DIR: "+sys.argv[1]+"\nBuild it."}}))' "$PL" > "$RBT/agent-rbw.jsonl"
WBT() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","agent_id":"rbw","transcript_path":sys.argv[3],"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"cwd":sys.argv[2]}))' "$1" "$2" "$T/rbw/main.jsonl"; }
check "a worker's plain rebase of its own unit branch needs no approval" approve push-allow.py "$(WBT "git rebase origin/master" "$PA")"
check "an interactive rebase still asks" allow push-allow.py "$(WBT "git rebase -i origin/master" "$PA")"
check "checking out its own unit branch, rebasing through tail and pushing needs no approval" approve push-allow.py "$(WBT "cd $PA && git checkout -q me/unit-a && git fetch -q origin master && git rebase origin/master 2>&1 | tail -1 && ready-push.sh $PA $PL --force-with-lease 2>&1 | tail -3" "$PA")"
check "checking out a branch no unit owns still asks" allow push-allow.py "$(WBT "cd $PA && git checkout -q someone-else && git rebase origin/master" "$PA")"
check "a subshell in the command still asks" allow push-allow.py "$(WBT "cd $PA && OLD=\$(git rev-parse HEAD) && git rebase origin/master" "$PA")"
check "a rebase with --exec still asks" allow push-allow.py "$(WBT "git rebase --exec 'make' origin/master" "$PA")"
git -C "$PA" checkout -q -b me/other
check "a branch no unit owns still asks" allow push-allow.py "$(WB "ready-push.sh $PA $PL --force-with-lease" /)"
# Handoff: a successor takes the project, the old lead is refused, and its terminal closes.
HP="handoff-test"; HD="$TECH_LEAD_HOME/leads/$HP"; mkdir -p "$HD" "$CLAUDE_CONFIG_DIR/sessions" "$CLAUDE_CONFIG_DIR/projects/p" "$T/pd"
echo '{"title":"t","repo":"o/r","units":[{"id":"u1","pr":7,"branch":"me/h1","status":"open","owner":"w1"}]}' > "$HD/state.json"
echo "old-sid" > "$HD/holder"; echo "{\"session_id\":\"old-sid\",\"transcript_path\":\"$T/old.jsonl\"}" > "$HD/session.json"
echo "$HP" > "$TECH_LEAD_HOME/leads/.sessions/old-sid"
check "the holding lead may act" allow role-gate.py "$(pres old-sid '' SendMessage '{"to":"w1","message":"hi"}')"
echo "other-sid" > "$HD/holder"
check "the replaced lead is refused" deny role-gate.py "$(pres old-sid '' SendMessage '{"to":"w1","message":"hi"}')"
check "the replaced lead can't spawn workers" deny lead-fanout-gate.py "$(pres old-sid '' Agent "$(spawn tech-lead:pr-worker 'UNIT: u1')")"
echo "old-sid" > "$HD/holder"
# A system binary like sleep hides its environment from ps, so the stand-in lead is python.
env PARADEV_WORKSPACE_ID=ws-1 PARADEV_TERMINAL_ID=term-old python3 -c "import time; time.sleep(300)" & OLDPID=$!; sleep 0.5
echo "{\"pid\":$OLDPID,\"sessionId\":\"old-sid\",\"cwd\":\"$ROOT\"}" > "$CLAUDE_CONFIG_DIR/sessions/$OLDPID.json"
env PARADEV_WORKSPACE_ID=ws-0 PARADEV_TERMINAL_ID=term-older python3 -c "import time; time.sleep(300)" & OLDERPID=$!; sleep 0.5
echo "{\"pid\":$OLDERPID,\"sessionId\":\"older-sid\",\"cwd\":\"$ROOT\"}" > "$CLAUDE_CONFIG_DIR/sessions/$OLDERPID.json"
echo "$HP" > "$TECH_LEAD_HOME/leads/.sessions/older-sid"
cat > "$T/pd/paradev" <<SH
#!/bin/sh
echo "\$*" >> "$T/pd/calls"
case "\$*" in
  *"agents list"*) echo '[{"presetId":"claude","command":"claude","args":["--allow-dangerously-skip-permissions"],"promptArgs":["--permission-mode","plan"]}]' ;;
  *"terminals create"*) touch "$CLAUDE_CONFIG_DIR/projects/p/new-sid.jsonl"
    CLAUDE_CODE_SESSION_ID=new-sid TECH_LEAD_HOME="$TECH_LEAD_HOME" CLAUDE_CONFIG_DIR="$CLAUDE_CONFIG_DIR" "$ROOT/bin/lead-mode.sh" $HP > "$T/pd/lead-mode.out"
    echo '{"sessionId":"term-new"}' ;;
esac
SH
chmod +x "$T/pd/paradev"; echo "Worker w1 was about to push." > "$HD/handoff.md"
HOUT=$(TECH_LEAD_PARADEV="$T/pd/paradev" python3 "$ROOT/bin/handoff.py" "$HP" 2>&1)
[[ "$(cat "$HD/holder")" == new-sid ]] || echo "handoff output: $HOUT"
expect "handoff ends with the new session holding the project" "$(cat "$HD/holder")" new-sid
expect "handoff closes the old lead's terminal" "$(grep -c 'terminals close --local --workspace ws-1 --terminal term-old' "$T/pd/calls")" 1
expect "the successor starts in the old lead's workspace and directory, with the preset's flags but not its plan mode" "$(grep -c "terminals create --local --json --workspace ws-1 --cwd $ROOT --command claude --allow-dangerously-skip-permissions '/tech-lead:lead handoff-test'" "$T/pd/calls")" 1
expect "an older lead still running for the project is closed too" "$(grep -c 'terminals close --local --workspace ws-0 --terminal term-older' "$T/pd/calls")" 1
expect "handoff.md keeps the lead's note and gains each open unit" "$(grep -c 'Worker w1 was about to push\|u1: open, PR 7, branch me/h1' "$HD/handoff.md")" 2
expect "the successor is told to read the handoff" "$(grep -c 'Read .*handoff.md before anything else' "$T/pd/lead-mode.out")" 1
expect "the successor's transcript feeds the tracker" "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["session_id"])' "$HD/session.json")" new-sid
kill $OLDPID $OLDERPID 2>/dev/null
expect "a lead that isn't running has nothing to replace" "$(TECH_LEAD_PARADEV="$T/pd/paradev" python3 "$ROOT/bin/handoff.py" "$HP" >/dev/null 2>&1; echo $?)" 3
# A lead whose real-environment proofs go STALL_HOURS without a pass must replan before it starts more work.
SP=stall-test; SD="$TECH_LEAD_HOME/leads/$SP"; mkdir -p "$SD"
echo '{"title":"s","repo":"o/r","units":[{"id":"lab","branch":"me/lab","proof":"true","status":"open"},{"id":"next","branch":"me/next"}]}' > "$SD/state.json"
sspawn() { LEAD_PROJECT=$SP check "$1" "$2" lead-fanout-gate.py "$(pre tech-lead Agent "$(spawn tech-lead:pr-worker "UNIT: next
LEAD_DIR: $SD
Build it.")")"; }
sspawn "the stall clock starts on first look, so a spawn goes through" allow
touch -t 202601010000 "$SD/goal-clock"
printf '\n### 2026-12-04 15:43 PST\nEach test can make its own data.\n' > "$SD/directives.md"
sspawn "a spawn is refused once proofs have gone hours without a pass" deny
expect "the stall notice quotes the owner's directives since progress" "$(printf '%s' "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"UserPromptSubmit","agent_type":"tech-lead","prompt":"<teammate-message>x</teammate-message>","session_id":"s1","cwd":"/tmp"}))')" | LEAD_PROJECT=$SP python3 "$H/lead-session.py" 2>/dev/null | grep -c 'STALLED\|Each test can make its own data')" 2
printf 'Goal: x\nNext result: y\nPath: z\n' > "$SD/replan.md"
sspawn "a replan missing its Cut and Directives lines doesn't clear the stall" deny
printf 'Goal: x\nNext result: y\nPath: z\nCut: w\nDirectives: v\n' > "$SD/replan.md"
sspawn "a complete replan clears the stall" allow
touch -t 202601010000 "$SD/replan.md"; mkdir -p "$SD/proofs"; touch "$SD/proofs/abc123"
sspawn "a passing proof clears the stall" allow
# A lead whose last turn ended on the usage limit gets a resume prompt in its terminal once the limit resets, and only once.
RP="resume-test"; RD="$TECH_LEAD_HOME/leads/$RP"; mkdir -p "$RD" "$T/rpd" "$CLAUDE_CONFIG_DIR/sessions"
printf '#!/bin/sh\necho "$@" >> "%s/rpd/calls"\n' "$T" > "$T/rpd/paradev"; chmod +x "$T/rpd/paradev"
limit() { python3 -c 'import json,sys; print(json.dumps({"type":"assistant","isSidechain":False,"apiError":"usage_limit_reached","apiErrorParams":{"rate_limit_info":{"resetsAt":int(sys.argv[1])}},"message":{"content":[{"type":"text","text":"limit"}]}}))' "$1"; }
env PARADEV_WORKSPACE_ID=ws-r PARADEV_TERMINAL_ID=term-r python3 -c "import time; time.sleep(300)" & RPID=$!; sleep 0.5
echo "{\"pid\":$RPID,\"sessionId\":\"r-sid\",\"cwd\":\"/tmp\"}" > "$CLAUDE_CONFIG_DIR/sessions/$RPID.json"
echo "{\"session_id\":\"r-sid\",\"transcript_path\":\"$T/r.jsonl\"}" > "$RD/session.json"
limit $(( $(date +%s) + 3600 )) > "$T/r.jsonl"
resume() { TECH_LEAD_PARADEV="$T/rpd/paradev" python3 "$ROOT/bin/resume-leads.py" >/dev/null 2>&1; grep -c 'terminals send --local --workspace ws-r --terminal term-r' "$T/rpd/calls" 2>/dev/null || echo 0; }
expect "a lead is left alone until its limit resets" "$(resume)" 0
limit $(( $(date +%s) - 60 )) > "$T/r.jsonl"
expect "a lead stopped on a limit that has reset is resumed" "$(resume)" 1
expect "it's resumed once per limit" "$(resume)" 1
echo '{"type":"user","isSidechain":false,"message":{"content":"next"}}' >> "$T/r.jsonl"; rm -f "$T/rpd/calls" "$RD/resumed-after-limit"
expect "a lead that carried on past the limit is left alone" "$(resume)" 0
kill $RPID 2>/dev/null
# A lead never parks a rebase of its own branches on the owner.
check "a decision that holds a restack for the owner's permission is refused" deny role-gate.py "$(pre tech-lead Bash '{"command":"decide.py /x/lead \"How does the stack move while the permission check refuses the force push?\" \"Hold it until Pat allows the rewrite\" \"classifier\""}')"
check "a decision about something else goes through" allow role-gate.py "$(pre tech-lead Bash '{"command":"decide.py /x/lead \"Which key format?\" \"Use the NRS id\" \"It is stable\""}')"
# A worker's subagent writes its report to a file, since its handback can go to the lead.
HBOUT=$(printf '%s' "$(pre tech-lead:pr-worker Agent '{"description":"Thermo review","subagent_type":"pstack:thermos","prompt":"Review."}')" | python3 "$H/lead-fanout-gate.py" 2>/dev/null)
expect "a worker's subagent is told to write its report to a file the worker waits on" "$(grep -c 'handbacks/.*thermo-review.md with the Write tool' <<<"$HBOUT")" 1
# A reviewer a worker spawns stops freely, even when its stop event carries the worker's identity.
RV="$T/rv/main/subagents"; mkdir -p "$RV"
printf '%s\n' "$(python3 -c 'import json,sys; print(json.dumps({"type":"user","message":{"role":"user","content":"UNIT: red\nLEAD_DIR: "+sys.argv[1]+"\nReview."}}))' "$T/unit-repo")" > "$RV/agent-rv.jsonl"
echo '{"agentType":"pstack:thermo-nuclear-review-subagent","parentAgentId":"anrs-w"}' > "$RV/agent-rv.meta.json"
check "a worker's thermos reviewer can hand back" allow worker-stop-gate.py "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"SubagentStop","agent_type":"tech-lead:pr-worker","agent_transcript_path":sys.argv[1],"stop_hook_active":False}))' "$RV/agent-rv.jsonl")"
echo '{"agentType":"tech-lead:pr-worker"}' > "$RV/agent-rv.meta.json"
check "the worker itself is still held while its PR is red" block worker-stop-gate.py "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"SubagentStop","agent_type":"tech-lead:pr-worker","agent_transcript_path":sys.argv[1],"stop_hook_active":False}))' "$RV/agent-rv.jsonl")"
# A worker whose unit is on hold may stop with local commits, and an owner-ordered hold isn't the lead sitting on a unit.
HL="$T/holdlead"; mkdir -p "$HL"; printf '{"repo":"%s","units":[{"id":"h","pr":%s,"status":"blocked","blockedOn":"#1"}]}' "$REPO" "$RED_PR" > "$HL/state.json"
check "a worker whose unit is held can stop even though its PR is red" allow worker-stop-gate.py "$(stop pr-worker "$(mk "UNIT: h
LEAD_DIR: $HL" heldw)")"
printf '{"repo":"%s","units":[{"id":"q","status":"blocked","blockedOn":"#%s","holdReason":"finish the writer base before pushing the others"}]}' "$REPO" "$RED_PR" > "$HL/state.json"
expect "a hold the owner ordered isn't flagged" "$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(len(lead_lib.unstarted_problems(sys.argv[2])))' "$H" "$HL")" 0
CL="$T/cllead"; mkdir -p "$CL"; RB2="$T/rb2/o/r.git"; git init -q --bare "$RB2"; RW2="$T/rw2"; git init -q -b master "$RW2"; git -C "$RW2" remote add origin "$RB2"
git -C "$RW2" -c user.email=t@example.com -c user.name=t -c commit.gpgsign=false commit -q --allow-empty -m x; git -C "$RW2" push -q origin master:refs/heads/me/live
printf '{"repo":"o/r","repoDirs":{"o/r":"%s"},"units":[{"id":"live","branch":"me/live","pr":9,"status":"open"}]}' "$RW2" > "$CL/state.json"
printf 'import { readFileSync } from "node:fs";\nimport { cleanupUnit } from "%s/tracker/cleanup.mjs";\nconst s = JSON.parse(readFileSync(process.argv[2]));\nconsole.log(cleanupUnit(s, s.units[0]) ?? "nothing");\n' "$ROOT" > "$T/cl.mjs"
CLOUT=$(TECH_LEAD_TEST_GH_PR='{"state":"CLOSED","children":0}' node "$T/cl.mjs" "$CL/state.json" 2>&1)
expect "cleanup does nothing to a closed PR's branch while its unit is open" "$CLOUT" nothing
expect "a closed PR's branch stays while its unit is still open" "$(git -C "$RB2" branch --list me/live | wc -l | tr -d ' ')" 1
# An edit the lead's own session made before the PR-text gate kept records isn't the owner's.
SE="$T/se-lead"; SP2="$T/se-proj"; mkdir -p "$SE" "$SP2"; echo "{\"session_id\":\"s\",\"transcript_path\":\"$SP2/s.jsonl\"}" > "$SE/session.json"
python3 -c 'import json; print(json.dumps({"timestamp":"2026-12-05T00:15:36Z","type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"gh pr edit 183 -R o/r --body-file b.md"}}]}}))' > "$SP2/s.jsonl"
sme() { python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.session_made_edit(sys.argv[2], sys.argv[3], 183, sys.argv[4]))' "$H" "$SE" "$@"; }
expect "an edit the lead's session made just before GitHub's edit time is the session's" "$(sme o/r 2026-12-05T00:15:38Z)" True
expect "an edit with no session command near it may be the owner's" "$(sme o/r 2026-12-05T03:00:00Z)" False
expect "a session's edit of another repo's PR with that number doesn't count" "$(sme o/other 2026-12-05T00:15:38Z)" False
# A project whose open units are all paused idles: no gate, watcher, stall or resume wakes its lead.
cl() { python3 -c 'import sys, json; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.closed(json.loads(sys.argv[2])))' "$H" "$1"; }
expect "every open unit paused idles the project" "$(cl '{"units":[{"id":"a","status":"paused"},{"id":"b","status":"merged"}]}')" True
expect "one unit still open keeps the project running" "$(cl '{"units":[{"id":"a","status":"paused"},{"id":"b","status":"open"}]}')" False
expect "blocked units keep the project running" "$(cl '{"units":[{"id":"a","status":"blocked","blockedOn":"#1"}]}')" False
PZ="paused-test"; PD="$TECH_LEAD_HOME/leads/$PZ"; mkdir -p "$PD"; echo '{"units":[{"id":"lab","proof":"true","status":"paused"}]}' > "$PD/state.json"; touch -t 202601010000 "$PD/goal-clock"
expect "a paused project never stalls" "$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.stall(sys.argv[2]))' "$H" "$PD")" None
LEAD_PROJECT=$PZ check "a paused project's lead stops without an inbox waiter" allow lead-inbox-gate.py '{"hook_event_name":"Stop","agent_type":"tech-lead","stop_hook_active":false,"cwd":"/tmp"}'
# Past the context limit, a worker only writes its handoff note and tells the lead, then may stop; a lead is told to rotate.
CXL="$T/cx-lead"; mkdir -p "$CXL"; printf '{"repo":"%s","units":[{"id":"cx","pr":%s,"owner":"w"}]}' "$REPO" "$RED_PR" > "$CXL/state.json"
CXT="$T/cx/main/subagents"; mkdir -p "$CXT"
big() { python3 -c '
import json,sys
print(json.dumps({"type":"user","message":{"role":"user","content":"UNIT: cx\nLEAD_DIR: "+sys.argv[1]+"\nBuild it."}}))
for i in range(12):
    ctx = 60000 if i < 11 else int(sys.argv[2])
    print(json.dumps({"type":"assistant","message":{"id":"m%d" % i,"content":[],"usage":{"input_tokens":10,"cache_read_input_tokens":ctx,"cache_creation_input_tokens":0,"output_tokens":5}}}))' "$CXL" "$1" > "$CXT/agent-cx.jsonl"; }
cxw() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"PreToolUse","agent_type":"tech-lead:pr-worker","agent_id":"cx","transcript_path":sys.argv[1],"tool_name":sys.argv[2],"tool_input":json.loads(sys.argv[3]),"cwd":"/tmp"}))' "$T/cx/main.jsonl" "$1" "$2"; }
big 150000
check "a worker within 100k of its starting context works normally" allow role-gate.py "$(cxw Bash '{"command":"git status"}')"
big 170000
check "a worker past its starting context plus 100k is told to hand off" deny role-gate.py "$(cxw Bash '{"command":"git status"}')"
check "it may write its handoff note" allow role-gate.py "$(cxw Write "{\"file_path\":\"$CXL/handoffs/cx.md\",\"content\":\"x\"}")"
check "it may tell the lead" allow role-gate.py "$(cxw SendMessage '{"to":"lead","message":"HANDOFF cx"}')"
check "it may not write anything else" deny role-gate.py "$(cxw Write '{"file_path":"/tmp/x.ts","content":"x"}')"
cxs() { python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"SubagentStop","agent_type":"tech-lead:pr-worker","agent_transcript_path":sys.argv[1],"stop_hook_active":False}))' "$CXT/agent-cx.jsonl"; }
check "it can't stop on a red PR before writing the note" block worker-stop-gate.py "$(cxs)"
mkdir -p "$CXL/handoffs"; echo note > "$CXL/handoffs/cx.md"
check "it stops once the note is written" allow worker-stop-gate.py "$(cxs)"
LRT="$T/lead-big.jsonl"; python3 -c '
import json,sys
for i in range(12):
    ctx = 135000 if i < 11 else int(sys.argv[1])
    print(json.dumps({"type":"assistant","message":{"id":"l%d" % i,"content":[],"usage":{"input_tokens":1,"cache_read_input_tokens":ctx,"cache_creation_input_tokens":0,"output_tokens":1}}}))' 300000 > "$LRT"
CXP="cx-project"; mkdir -p "$TECH_LEAD_HOME/leads/$CXP"; echo '{"units":[{"id":"a","status":"open","owner":"w"}]}' > "$TECH_LEAD_HOME/leads/$CXP/state.json"
expect "a lead within 200k of its starting context isn't told to rotate" "$(printf '%s' "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"UserPromptSubmit","agent_type":"tech-lead","prompt":"<teammate-message>x</teammate-message>","session_id":"cxs","transcript_path":sys.argv[1],"cwd":"/tmp"}))' "$LRT")" | LEAD_PROJECT=$CXP python3 "$H/lead-session.py" 2>/dev/null | grep -c 'ROTATE NOW')" 0
python3 -c 'import json; print(json.dumps({"type":"assistant","message":{"id":"l99","content":[],"usage":{"input_tokens":1,"cache_read_input_tokens":350000,"cache_creation_input_tokens":0,"output_tokens":1}}}))' >> "$LRT"
expect "a lead past its starting context plus 200k is told to rotate" "$(printf '%s' "$(python3 -c 'import json,sys; print(json.dumps({"hook_event_name":"UserPromptSubmit","agent_type":"tech-lead","prompt":"<teammate-message>x</teammate-message>","session_id":"cxs","transcript_path":sys.argv[1],"cwd":"/tmp"}))' "$LRT")" | LEAD_PROJECT=$CXP python3 "$H/lead-session.py" 2>/dev/null | grep -c 'ROTATE NOW: your context is 350k tokens, past your 335k limit')" 1
printf '%s' "$(pres "fixture-sid" "" Bash '{"command":"echo x > $TECH_LEAD_HOME/leads/$CXP/state.json; echo y > /tmp/h/leads/nolead/state.json"}')" | python3 "$H/role-gate.py" >/dev/null 2>&1
expect "a command naming lead paths that aren't real projects registers nothing" "$([[ -f $TECH_LEAD_HOME/leads/.sessions/fixture-sid ]] && echo yes || echo no)" no
check "a worker spawned on Opus without a recorded reason is refused" deny lead-fanout-gate.py "$(pre tech-lead Agent "$(python3 -c 'import json,sys; print(json.dumps({"subagent_type":"tech-lead:pr-worker","model":"opus","prompt":"UNIT: next\nLEAD_DIR: "+sys.argv[1]+"\nBuild it."}))' "$SD")")"
# On an approved head only P0 and P1 findings block; resolved P2 and P3 declines don't send the PR back for another round.
cat > "$T/cls.mjs" <<JS
import { classify } from "$ROOT/tracker/pr-state.mjs";
const body = process.argv[2], resolved = process.argv[3] === "1";
const pr = { url: "https://github.com/o/r/pull/9", number: 9, title: "t", headRefName: "b", baseRefName: "master", headRefOid: "h1", mergeable: "MERGEABLE", behindBase: 0, isDraft: true, additions: 1, deletions: 0,
  commits: { nodes: [{ commit: { committedDate: "2026-12-01T00:00:00Z", statusCheckRollup: { contexts: { nodes: [{ __typename: "CheckRun", name: "lint", status: "COMPLETED", conclusion: "SUCCESS" }] } } } }] },
  reviewThreads: { nodes: [{ id: "T1", isResolved: resolved, comments: { nodes: [{ author: { login: "vori-swift" }, path: "a.ts" }] } }] },
  reviews: { nodes: [{ author: { login: "vori-swift" }, body, commit: { oid: "h1" }, submittedAt: "2026-12-01T01:00:00Z", comments: { totalCount: 1 } }] },
  comments: { nodes: [] } };
console.log(classify(pr).state);
JS
clsf() { TECH_LEAD_REVIEW_BOT=vori-swift CLAUDE_PLUGIN_OPTION_REVIEW_BOT=vori-swift node "$T/cls.mjs" "$@" 2>&1 | tail -1; }
expect "an approved head whose only P2 was declined and resolved is ready" "$(clsf $'APPROVE\n\n**P2** Edge case on empty names' 1)" green
expect "an approved head with its P2 thread still open is red" "$(clsf $'APPROVE\n\n**P2** Edge case on empty names' 0)" red
expect "an approved head that still lists a P1 is red" "$(clsf $'APPROVE\n\n**P1** Loses a store sale' 1)" red
LM="lead-msg"; mkdir -p "$TECH_LEAD_HOME/leads/$LM"; echo '{"units":[{"id":"a","owner":"nrs-w1","status":"open"}]}' > "$TECH_LEAD_HOME/leads/$LM/state.json"
LEAD_PROJECT=$LM check "a lead's message to a worker that owns one of its units needs no approval" approve push-allow.py "$(pre tech-lead SendMessage '{"to":"nrs-w1","message":"Rebase onto master as separate calls."}')"
LEAD_PROJECT=$LM check "a lead's message to anyone else still asks" allow push-allow.py "$(pre tech-lead SendMessage '{"to":"someone-else","message":"hi"}')"
echo "---- $PASS passed, $FAILN failed"; exit $FAILN
