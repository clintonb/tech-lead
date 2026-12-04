#!/usr/bin/env bash
# Runs the repo's static checks on HEAD and records a pass, which push-check-gate.py requires before any git push.
# Usage: check-head.sh [repo-path]
set -euo pipefail
cd "${1:-.}"
SHA=$(git rev-parse HEAD)
MARKS="${TECH_LEAD_HOME:-$HOME/.claude}/tech-lead/state/checks"
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "check-head: commit or drop tracked changes first; the checks must see exactly what gets pushed" >&2; exit 1; }
DEF=$("$(dirname "$(realpath "$0")")/default-branch.sh" .)
git fetch --quiet origin "$DEF"
# The checks are, in order: a `check` command for the repo in checks.json, a lint:strict:changed script set, a
# package.json `check` script, or an executable scripts/check or scripts/lint (the scripts-to-rule-them-all layout).
has_script() { [[ -f package.json ]] && node -e 'process.exit(require("./package.json").scripts?.[process.argv[1]] ? 0 : 1)' "$1"; }
if [[ -f .nvmrc ]]; then set +u; . ~/.nvm/nvm.sh >/dev/null && nvm use >/dev/null; set -u; fi
# go.mod pins the Go version the way .nvmrc pins Node. A newer local Go breaks linters built for the pinned one.
if [[ -f go.mod ]]; then
  GOVER=$(awk '$1=="toolchain"{print $2; exit}' go.mod); [[ -n "$GOVER" ]] || GOVER=go$(awk '$1=="go"{print $2; exit}' go.mod)
  export GOTOOLCHAIN="$GOVER"
fi
SLUG=$(git config remote.origin.url | sed -E 's#^(https://github.com/|git@github.com:)##; s#\.git$##')
DECLARED=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import lead_lib; print(lead_lib.repo_config(sys.argv[2]).get("check") or "")' "$(dirname "$(realpath "$0")")/../hooks" "$SLUG")
# Whole-repo checks take every core, so the machine runs at most TECH_LEAD_CHECK_SLOTS of them at once and the rest wait.
SLOTS="${TECH_LEAD_HOME:-$HOME/.claude}/tech-lead/state/check-slots"; MAX=${TECH_LEAD_CHECK_SLOTS:-2}; SLOT=""
mkdir -p "$SLOTS"
trap '[[ -z "$SLOT" ]] || rm -rf "$SLOT"' EXIT
while [[ -z "$SLOT" ]]; do
  for i in $(seq 1 "$MAX"); do
    if mkdir "$SLOTS/$i" 2>/dev/null; then echo $$ > "$SLOTS/$i/pid"; SLOT="$SLOTS/$i"; break; fi
    holder=$(cat "$SLOTS/$i/pid" 2>/dev/null || true)
    if [[ -n "$holder" ]] && ! kill -0 "$holder" 2>/dev/null; then rm -rf "$SLOTS/$i"; fi
  done
  if [[ -z "$SLOT" ]]; then
    [[ -n "${WAITED:-}" ]] || { echo "check-head: $MAX checks are already running on this machine; waiting for one to finish..." >&2; WAITED=1; }
    sleep 5
  fi
done
CHANGED_FILES=$( { git diff --name-only --diff-filter=d "origin/$DEF...HEAD"; } 2>/dev/null | while read -r f; do [[ -f "$f" ]] && echo "$f"; done || true)
# A small push skips lint and format but still typechecks: a 20-line change can break types as easily as a large one.
if [[ "${CHECK_MODE:-}" == typecheck ]]; then
  if grep -qE '\.(ts|tsx|mts|cts)$' <<<"$CHANGED_FILES" && has_script typecheck; then pnpm typecheck; fi
  echo "check-head: $SHA typechecks" >&2
  exit 0
fi
if [[ -n "$DECLARED" ]]; then
  bash -c "$DECLARED"
elif has_script lint:strict:changed; then
  pnpm typecheck
  pnpm lint
  pnpm lint:strict:changed
  # Only the branch's own files can have a format problem the default branch doesn't.
  FMT=$(grep -E '\.(ts|yml|yaml)$' <<<"$CHANGED_FILES" || true)
  [[ -z "$FMT" ]] || pnpm prettier --experimental-cli --check $FMT
elif has_script check; then
  pnpm check
elif [[ -x scripts/check || -x scripts/lint ]]; then
  # CI in this layout runs scripts/bootstrap first, which installs what the checks need.
  [[ ! -x scripts/bootstrap ]] || scripts/bootstrap
  if [[ -x scripts/check ]]; then scripts/check; else scripts/lint; fi
else
  echo "check-head: $SLUG has no static checks to run locally, so CI runs them. Never add a script to the repo for this. A \"check\" command for $SLUG in the tech-lead checks.json runs them before each push." >&2
fi
mkdir -p "$MARKS" && date -u +%FT%TZ > "$MARKS/$SHA"
echo "check-head: $SHA passed the static checks" >&2
