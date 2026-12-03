#!/usr/bin/env python3
"""Merges a GitHub stack in one go, once the owner has ordered it.

merge-stack.py <repo> <any PR number in the stack> [--method SQUASH|REBASE|MERGE] [--dry-run]

Sets auto-merge with includeStack on the top PR, so GitHub merges every PR in the stack together when the required
checks pass, with no rerun of CI per layer. GitHub refuses that while a PR's branch is not a linear descendant of the
PR below it: the script names those PRs, and each one's owner rebases it onto the head of the PR below. ready-push
allows that rewrite while the owner's merge order for the stack stands.
"""
import argparse
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
stack{number entries(first:50){nodes{position pullRequest{id number headRefName headRefOid baseRefName state}}}}}}}"""
ENABLE = """mutation($id:ID!,$oid:GitObjectID!,$method:PullRequestMergeMethod!){enablePullRequestAutoMerge(input:{
pullRequestId:$id,expectedHeadOid:$oid,mergeMethod:$method,includeStack:true}){pullRequest{number autoMergeRequest{enabledAt}}}}"""


def gh(*args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit(out.stderr.strip() or out.stdout.strip())
    return out.stdout


def contains(repo, older, newer):
    return json.loads(gh("api", f"repos/{repo}/compare/{older}...{newer}"))["behind_by"] == 0


ap = argparse.ArgumentParser()
ap.add_argument("repo")
ap.add_argument("pr", type=int)
ap.add_argument("--method", default="SQUASH", choices=["SQUASH", "REBASE", "MERGE"])
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
owner, name = a.repo.split("/")
data = json.loads(gh("api", "graphql", "-f", f"query={QUERY}", "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"n={a.pr}"))
stack = data["data"]["repository"]["pullRequest"]["stack"]
if not stack:
    sys.exit(f"#{a.pr} is not in a GitHub stack.")
entries = sorted((e for e in stack["entries"]["nodes"] if e["pullRequest"]["state"] == "OPEN"), key=lambda e: e["position"])
prs = [e["pullRequest"] for e in entries]
print(f"Stack {stack['number']}: " + " <- ".join(f"#{p['number']}" for p in prs))

behind = [(below, above) for below, above in zip(prs, prs[1:]) if not contains(a.repo, below["headRefOid"], above["headRefOid"])]
for below, above in behind:
    print(f"REBASE #{above['number']} ({above['headRefName']}) onto #{below['number']}'s head {below['headRefOid'][:8]}: "
          f"its branch doesn't contain it. Its owner rebases and pushes with ready-push.sh --force-with-lease.")
for p in prs:
    try:
        st = lead_lib.pr_state(a.repo, p["number"])
    except Exception:
        continue
    if st.get("state") == "red":
        print(f"RED #{p['number']}: {'; '.join(st.get('actions', []))}. Auto-merge waits on required checks, not on findings.")
if behind:
    sys.exit(1)
if a.dry_run:
    sys.exit(print("Linear. Run without --dry-run to merge it."))
top = prs[-1]
gh("api", "graphql", "-f", f"query={ENABLE}", "-F", f"id={top['id']}", "-F", f"oid={top['headRefOid']}", "-F", f"method={a.method}")
print(f"Auto-merge is on for stack {stack['number']} from #{top['number']}: GitHub merges all {len(prs)} PRs together once the required checks pass.")
