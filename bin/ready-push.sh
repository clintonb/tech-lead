#!/usr/bin/env bash
# The only push path for pr-worker agents: static checks, base gate, then git push.
# Usage: ready-push.sh [--dry-run] <repo-path> <lead-dir> [extra git push args, e.g. --force-with-lease]
# A base other than the repo's default branch needs the unit's stackOn and stackReason in <lead-dir>/state.json.
set -euo pipefail

DRY=""
if [[ "${1:-}" == "--dry-run" ]]; then DRY=1; shift; fi
REPO="${1:?repo path}"; LEAD_DIR="${2:?lead dir}"; shift 2

run() {
  bash -lc "cd $(printf %q "$REPO") && $1"
}
fail() { echo "ready-push: $*" >&2; exit 1; }
SMALL_PUSH_LINES=20
HERE=$(dirname "$(realpath "$0")")

DEFAULT=$("$HERE/default-branch.sh" "$REPO")
GH_REPO="${READY_PUSH_GH_REPO:-$(run "git remote get-url origin" | sed -E 's#^(https://github.com/|git@github.com:)##; s#\.git$##')}"
LIB() { python3 -c "import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; $1" "$HERE/../hooks" "${@:2}"; }
BRANCH=$(run "git rev-parse --abbrev-ref HEAD")
# A local branch under a name no unit has (say a rebase copy) that tracks a unit's branch pushes to that unit's branch.
# A unit's own branch always pushes to itself, whatever it tracks: one recreated from its base tracks the base.
IS_UNIT() { LIB 'sys.exit(0 if any(u.get("branch") == sys.argv[3] for u in (lead_lib.load_state(sys.argv[2]) or {}).get("units", [])) else 1)' "$LEAD_DIR" "$1"; }
UPSTREAM=$(run "git rev-parse --abbrev-ref --symbolic-full-name @{u} 2>/dev/null" || true)
if [[ "$UPSTREAM" == origin/* && "${UPSTREAM#origin/}" != "$BRANCH" ]] && ! IS_UNIT "$BRANCH" && IS_UNIT "${UPSTREAM#origin/}"; then
  BRANCH=${UPSTREAM#origin/}
fi
[[ "$BRANCH" != "$DEFAULT" && "$BRANCH" != "HEAD" ]] || fail "refusing to push from $BRANCH"
run "git fetch --quiet origin $DEFAULT"
PR_INFO=$(gh pr view "$BRANCH" --repo "$GH_REPO" --json baseRefName,state --jq '"\(.baseRefName) \(.state)"' 2>/dev/null || echo "$DEFAULT NONE")
BASE=${PR_INFO% *}
# Before the PR exists, a stacked unit's base is the parent state.json records.
if [[ "${PR_INFO#* }" == "NONE" ]]; then
  BASE=$(LIB 'print(lead_lib.recorded_base(sys.argv[2], sys.argv[3]) or sys.argv[4])' "$LEAD_DIR" "$BRANCH" "$DEFAULT")
fi
if [[ "$BASE" != "$DEFAULT" ]]; then
  WHY=$(LIB 'print("" if lead_lib.stack_allowed(sys.argv[2], sys.argv[3], sys.argv[4]) else lead_lib.stack_problem(sys.argv[2], sys.argv[3], sys.argv[4]))' "$LEAD_DIR" "$BRANCH" "$BASE")
  [[ -z "$WHY" ]] || fail "$BRANCH is stacked on $BASE, but $WHY. Ask the lead to record the stack, or rebase onto $DEFAULT and retarget."
  run "git fetch --quiet origin $BASE"
fi
# GitHub merges a stack in one go only when each branch contains the head of the PR below, so a stacked branch goes up
# only on top of its base's current head, and moving it there is the one rewrite a stacked PR always may make.
RESTACK=""
if [[ "$BASE" != "$DEFAULT" ]] && run "git rev-parse --verify --quiet origin/$(printf %q "$BASE")" >/dev/null; then
  run "git merge-base --is-ancestor origin/$(printf %q "$BASE") HEAD" \
    || fail "$BRANCH doesn't contain the head of $BASE, the PR below it, so GitHub can't merge the stack in one go. Rebase onto it first: git rebase --onto origin/$BASE \$(git merge-base --fork-point origin/$BASE HEAD), then push with --force-with-lease. Every PR above this one then restacks onto this one's new head the same way"
  if run "git fetch --quiet origin $(printf %q "$BRANCH")" 2>/dev/null && ! run "git merge-base --is-ancestor origin/$(printf %q "$BASE") origin/$(printf %q "$BRANCH")"; then
    RESTACK=1
  fi
fi
# The bottom of a stack may move onto the default branch's current head when a check failed on its pushed head: a stale
# base is the usual cause, as when a database validation needs migrations or metadata that landed on the default branch.
if [[ "$BASE" == "$DEFAULT" ]] && run "git merge-base --is-ancestor origin/$(printf %q "$DEFAULT") HEAD" \
  && run "git fetch --quiet origin $(printf %q "$BRANCH")" 2>/dev/null \
  && ! run "git merge-base --is-ancestor origin/$(printf %q "$DEFAULT") origin/$(printf %q "$BRANCH")"; then
  FAILED=${READY_PUSH_FAILED_CHECKS:-$(gh pr view "$BRANCH" --repo "$GH_REPO" --json statusCheckRollup --jq '[.statusCheckRollup[] | select(.conclusion == "FAILURE" or .state == "FAILURE" or .state == "ERROR")] | length' 2>/dev/null || echo 0)}
  [[ "$FAILED" == 0 || -z "$FAILED" ]] || RESTACK=1
fi
# A push that rewrites the branch's history is refused for a PR in a stack, unless it conflicts, restacks it onto the PR
# below, or the owner ordered it.
REWRITE=""
if run "git fetch --quiet origin $(printf %q "$BRANCH")" 2>/dev/null && ! run "git merge-base --is-ancestor origin/$(printf %q "$BRANCH") HEAD"; then
  REWRITE=1
  PR_NUM=$(gh pr view "$BRANCH" --repo "$GH_REPO" --json number --jq .number 2>/dev/null || true)
  MERGEABLE=${READY_PUSH_MERGEABLE:-$(gh pr view "$BRANCH" --repo "$GH_REPO" --json mergeable --jq .mergeable 2>/dev/null || echo UNKNOWN)}
  # GitHub can report UNKNOWN for a long time, so a conflict git finds between the pushed head and its base counts too.
  if [[ "$MERGEABLE" != CONFLICTING ]] && run "git fetch --quiet origin $(printf %q "$BASE")" 2>/dev/null \
    && ! run "git merge-tree --write-tree origin/$(printf %q "$BASE") origin/$(printf %q "$BRANCH")" >/dev/null 2>&1; then
    MERGEABLE=CONFLICTING
  fi
  # A parent change that breaks this branch's compile (a renamed function) merges cleanly but still needs the rebase,
  # so a failed compile or typecheck check on the pushed head counts as a conflict.
  if [[ "$MERGEABLE" != CONFLICTING ]]; then
    BROKE=${READY_PUSH_COMPILE_FAILED:-$(gh pr view "$BRANCH" --repo "$GH_REPO" --json statusCheckRollup --jq '[.statusCheckRollup[] | select((.conclusion == "FAILURE") and ((.name // .context) | test("compile|typecheck|tsc|build|static-analysis"; "i")))] | length' 2>/dev/null || echo 0)}
    [[ "$BROKE" == 0 || -z "$BROKE" ]] || MERGEABLE=CONFLICTING
  fi
  # A child that conflicts with the default branch can only be fixed once this parent sits on it, so that counts too.
  if [[ "$MERGEABLE" != CONFLICTING ]]; then
    for KID in $(gh pr list --repo "$GH_REPO" --base "$BRANCH" --state open --json headRefName --jq '.[].headRefName' 2>/dev/null; LIB 'print("\n".join(u.get("branch") for u in (lead_lib.load_state(sys.argv[2]) or {}).get("units", []) if u.get("stackOn") == sys.argv[3] and u.get("branch") and u.get("status") not in ("merged", "dropped", "closed")))' "$LEAD_DIR" "$BRANCH"); do
      if run "git fetch --quiet origin $(printf %q "$KID")" 2>/dev/null && ! run "git merge-tree --write-tree origin/$(printf %q "$DEFAULT") origin/$(printf %q "$KID")" >/dev/null 2>&1; then
        MERGEABLE=CONFLICTING; break
      fi
    done
  fi
  CHILDREN=$( { gh pr list --repo "$GH_REPO" --base "$BRANCH" --state open --json number --jq '.[] | "#\(.number)"' 2>/dev/null || true; LIB 'print("\n".join(u.get("branch") for u in (lead_lib.load_state(sys.argv[2]) or {}).get("units", []) if u.get("stackOn") == sys.argv[3] and u.get("status") not in ("merged", "dropped", "closed")))' "$LEAD_DIR" "$BRANCH"; } | grep . | sort -u | paste -sd, - || true)
  # Undoing a push that put one child unit's commits on this branch drops only commits that child alone holds.
  UNDO=""
  if run "git merge-base --is-ancestor HEAD origin/$(printf %q "$BRANCH")"; then
    KIDS=$(LIB 'print("\n".join(u["branch"] for u in (lead_lib.load_state(sys.argv[2]) or {}).get("units", []) if u.get("stackOn") == sys.argv[3] and u.get("branch") and u.get("status") not in ("merged", "dropped", "closed")))' "$LEAD_DIR" "$BRANCH")
    DROPPED=$(run "git rev-list HEAD..origin/$(printf %q "$BRANCH")")
    for KID in $KIDS; do
      run "git fetch --quiet origin $(printf %q "$KID")" 2>/dev/null || continue
      run "git merge-base --is-ancestor origin/$(printf %q "$BRANCH") origin/$(printf %q "$KID")" || continue
      UNDO=$KID
      for OTHER in $KIDS; do
        [[ "$OTHER" != "$KID" ]] && run "git fetch --quiet origin $(printf %q "$OTHER")" 2>/dev/null || continue
        for C in $DROPPED; do run "git merge-base --is-ancestor $C origin/$(printf %q "$OTHER")" && UNDO=""; done
      done
      break
    done
  fi
  [[ -z "$UNDO" ]] || echo "ready-push: $BRANCH drops only commits from $UNDO, the unit stacked on it, so this undoes a mistaken push." >&2
  [[ -n "$UNDO" ]] || WHY=$(LIB 'print(lead_lib.rewrite_problem(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], [c for c in sys.argv[7].split(",") if c], sys.argv[8] == "CONFLICTING", sys.argv[9], sys.argv[10] == "1") or "")' "$LEAD_DIR" "$BRANCH" "$PR_NUM" "$BASE" "$DEFAULT" "$CHILDREN" "$MERGEABLE" "$GH_REPO" "$RESTACK")
  [[ -z "${WHY:-}" ]] || fail "$WHY."
fi
# A base unit is what other units stack on, so it carries only the shared code they need (checks.json `basePaths`).
STRAYS=$(run "git diff --name-only origin/$BASE...HEAD" | python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print("\n".join(lead_lib.base_unit_strays(sys.argv[2], sys.argv[3], sys.argv[4], sys.stdin.read().split())))' "$HERE/../hooks" "$LEAD_DIR" "$BRANCH" "$GH_REPO")
SCHEMA=$(run "git diff --name-only origin/$BASE...HEAD" | python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print("\n".join(lead_lib.schema_outside_base(sys.argv[2], sys.argv[3], sys.argv[4], sys.stdin.read().split())))' "$HERE/../hooks" "$LEAD_DIR" "$BRANCH" "$GH_REPO")
[[ -z "$SCHEMA" ]] || fail "$BRANCH changes the schema, but it isn't a base unit. Schema changes ship first, in a base unit on $DEFAULT, so this unit can branch from $DEFAULT once it merges. Ask the lead to move these, or to record why this unit carries them as its \`schemaReason\` in state.json:
$SCHEMA"
[[ -z "$STRAYS" ]] || fail "$BRANCH is a base unit that other units stack on, so it may only touch the shared code they need (basePaths in checks.json). Move these into their own unit:
$STRAYS"


PROOF=$(LIB 'print(lead_lib.proof_problem(sys.argv[2], lead_lib.unit_for_branch(sys.argv[2], sys.argv[3]), sys.argv[4]) or "")' "$LEAD_DIR" "$BRANCH" "$(run 'git rev-parse HEAD')")
# A restack changes no code of its own, so the proof of the commit it rebases still holds.
[[ -z "$PROOF" || -n "$REWRITE" ]] || fail "$PROOF"

# A small change on top of what's already pushed (a label, a heading, a one-line fix) goes up at once.
SMALL=""
if [[ -z "$REWRITE" ]] && run "git rev-parse -q --verify origin/$(printf %q "$BRANCH")" >/dev/null 2>&1; then
  CHANGED=$(run "git diff --numstat origin/$(printf %q "$BRANCH") HEAD" | awk '{n += $1 + $2} END {print n + 0}')
  (( CHANGED > SMALL_PUSH_LINES )) || SMALL=$CHANGED
fi
[[ -z "$DRY" ]] || { echo "ready-push: dry run of $BRANCH onto $BASE, gates passed${SMALL:+, small change pushes without local checks}" >&2; exit 0; }
FREE_KB=$(df -k "$REPO" | awk 'NR==2 {print $4}')
if [[ -n "$REWRITE" ]]; then
  echo "ready-push: $BRANCH, base $BASE. A rebase changes no code of its own, so it pushes now and CI runs the checks." >&2
elif [[ -n "$SMALL" ]]; then
  echo "ready-push: $BRANCH, base $BASE. $SMALL changed lines since the last push, so it typechecks, pushes, and leaves lint and format to CI." >&2
  CHECK_MODE=typecheck "$HERE/check-head.sh" "$REPO" || fail "typecheck failed; fix it before pushing"
elif (( FREE_KB < 3 * 1024 * 1024 )); then
  echo "ready-push: under 3 GiB free, so the static checks can't run. Pushing without them. CI will run them." >&2
else
  echo "ready-push: $BRANCH, base $BASE. Running static checks..." >&2
  "$HERE/check-head.sh" "$REPO" || fail "static checks failed; fix them before pushing"
fi

# Always push HEAD to the unit's branch by name: a branch cut from origin/<default>
# tracks the default branch, and a bare `git push` would aim there. With no extra args,
# `printf '%q '` alone would emit `''` and git would read it as a repository.
EXTRA=""
(( $# == 0 )) || EXTRA=" $(printf '%q ' "$@")"
run "git push -u origin HEAD:refs/heads/$(printf %q "$BRANCH")$EXTRA"
PUSHED=$(run 'git rev-parse HEAD')
echo "ready-push: pushed $PUSHED" >&2

# A push never waits on size, but an oversized PR can't be opened or marked ready, so the lead hears about it now rather than after review rounds.
SIZE=$(run "git diff --numstat origin/$BASE...HEAD" | python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib
files = [(p, int(a)) for a, _, p in (l.split("\t", 2) for l in sys.stdin.read().splitlines()) if a.isdigit()]
print(lead_lib.size_problem(sys.argv[2], sys.argv[4], sys.argv[3], files) or "")' "$HERE/../hooks" "$LEAD_DIR" "$BRANCH" "$GH_REPO")
if [[ -n "$SIZE" ]]; then
  echo "ready-push: SIZE: $BRANCH $SIZE. Send the lead your proposed split now." >&2
  mkdir -p "$LEAD_DIR/inbox" && echo "SIZE $BRANCH: $SIZE." >> "$LEAD_DIR/inbox/lead.log"
fi
