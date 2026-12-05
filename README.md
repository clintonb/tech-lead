# tech-lead

A Claude Code plugin that runs a tech-lead session. The lead splits a project into units and hands each unit to a `pr-worker` agent. Each worker delivers one draft PR and keeps it moving until CI and review are green. You review the PRs. The lead makes sure every PR that reaches you is ready, and that no open PR sits broken without an owner.

Hooks enforce the rules, so they hold after the conversation is compacted and when an agent would rather skip them.

- **Directives survive compaction.** Every message you type in a lead session goes into a ledger file, and the lead gets it back after every compaction.
- **Leads replace themselves.** After three compactions a lead writes a handoff and runs `handoff.py`, which starts a fresh lead in the same Paradev workspace and closes the old session once the new one holds the project. A plugin update does the same for every running lead after its current turn. Only the newest session for a project can act for it.
- **No orphaned PRs.** A tracker watcher checks GitHub every minute while the board is changing, every five minutes when it is quiet, and backs off while GitHub rate-limits the account. A worker can't stop while its PR is red. The lead can't start new work while a red PR has no running owner, and a PR that stays red escalates.
- **Local checks before a push.** Workers push only through `ready-push.sh`, which runs the repo's static checks, refuses an unrecorded stacked base, and refuses a stacked branch that doesn't contain its parent's current head. It allows the rewrite that restacks a branch onto its parent's head, and the tracker shows a stacked PR red while its branch lacks that head.
- **Proof before review.** A unit can name a `proof` command in state.json, the real-environment run that shows it works. `prove.py` runs it on a commit and records a pass. ready-push and review requests refuse any commit without one, except a pure restack.
- **Workers keep their own PR text current.** A worker edits its PR's title and body through the prose gate, and a hook refuses any edit over text someone else changed. The watcher deletes merged and closed PRs' remote branches.
- **Leads resume after the usage limit.** A watcher, one per machine, types a resume prompt into each Paradev lead that stopped on the usage limit once it resets. The lead then resumes its stopped workers.
- **Small contexts.** Every call re-reads the whole conversation, so a lead or worker hands off to a fresh session with a short note once it carries 200k (lead) or 100k (worker) tokens more than it did after reading itself in (`TECH_LEAD_LEAD_CONTEXT_BUDGET`, `TECH_LEAD_WORKER_CONTEXT_BUDGET`). Workers run on Sonnet unless the lead records an `opusReason`, and the inbox waiter wakes the lead once per burst of lines.
- **Stalls force a replan.** When a lead's proofs go an hour without a pass, it sees the owner's directives since then and must write a replan, with what it cuts, before it can start another worker.
- **No prompt for a delete git can undo.** In lead and worker sessions, an `rm` run alone is allowed without an approval prompt when every path it removes is committed and unchanged in the worktree, as when regenerating an API client. Anything else still asks.
- **No prompt for a guarded force push.** In lead and worker sessions, `ready-push.sh <worktree> <lead dir> --force-with-lease`, alone or piped to `tail`, `head` or `grep`, is allowed without an approval prompt when the branch belongs to an open unit in the lead's `state.json`. ready-push.sh already refuses the default branch and any rewrite the stack rules forbid.
- **PR text passes a judge.** A Sonnet judge checks each PR title and body against your writing standard before `gh pr create`.
- **The lead coordinates and never codes.** It can't push, open PRs, edit code or reply to review threads.

## Install

```
/plugin marketplace add clintonb/tech-lead
/plugin install tech-lead@tech-lead
```

Claude Code asks for the settings when you install. Change them later with `/plugin configure tech-lead@tech-lead` or in `/config`. Then run `/tech-lead:setup` to write your personal files.

You need `git`, `gh` (signed in), `node` 20 or later and `python3`.

## Use

Start a lead in any session with `/tech-lead:lead <project>`, or start a fresh session as the lead:

```
claude --agent tech-lead:tech-lead
```

`bin/lead.sh <project> [--ask]` does the same from a terminal and names the project. It starts in bypass permissions mode, where deny rules and hooks still apply. `--ask` starts with permission prompts instead. Lead state lives in `~/.claude/leads/<project>/`: the directives ledger, `state.json` with the unit list, the inbox and the generated tracker page.

`/tech-lead:lead off` turns a session back into an ordinary one.

Lead state and your personal files stay under `~/.claude/` whatever `CLAUDE_CONFIG_DIR` a session uses, so a lead resumed under another config dir finds the same directory and settings. Set `TECH_LEAD_HOME` to move them.

The owner steers a lead in plain words. The lead records its own reasons for a stack, an oversized PR or schema changes outside a base unit in state.json (`stackReason`, `sizeReason`, `schemaReason`), and a worker runs a deploy, backfill or data repair once `bin/consent.py` finds the owner asked for it. One keyword remains: `retire D<n>` drops directive D<n>. The session-start message numbers the directives.

Set `"closed": true` in `state.json` when the project is done. That stops the watcher and every gate.

## Unattended mode

Type `unattended on` in any lead session, or run `bin/unattended.py on`, when you step away. Every lead then decides open questions itself instead of asking you, and records each decision with `bin/decide.py`. The tracker shows a banner while the mode is on, and lists each decision under "Decided while you were away" until you review it. Production writes and deploys still wait for your consent. Type `unattended off` when you're back, and the lead lists its decisions for you.

## PR events

`tracker/events.mjs` runs once per machine and receives GitHub webhook events for every repo an open lead works in, through `gh webhook forward` (install it with `gh extension install cli/gh-webhook`). The extension relays through GitHub and deletes its webhook when it exits. The monitor writes one line per pull request event to `~/.claude/tech-lead/events/events.jsonl`. Trackers rebuild when an event arrives for their repos, plus every 15 minutes, and workers wait on reviews and checks with `bin/pr-wait.sh`, so neither polls GitHub. When the monitor isn't receiving a repo, both fall back to timed polling, and pr-wait does that polling itself. The lead's hooks start the monitor with the tracker.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `owner_name` | (required) | How agents refer to you. |
| `review_bot` | blank | GitHub login prefix of a review bot whose review on the head commit gates readiness. The tracker reads `**P0**` to `**P3**` findings and an `APPROVE` first line from its review body. |
| `review_request` | blank | The PR comment that asks the bot for a review. With a bot set and no `@` mention in it, the plugin posts `@<bot> <request>`. Only a comment that opens with the request counts as one. |
| `tracker_publisher` | `none` | `none` keeps the tracker as `tracker/index.html` in the lead directory. `superset` publishes it with the `superset` CLI. |
| `push_gate` | `lead` | Where a push needs `check-head.sh` to pass first: `all` sessions, `lead` and worker sessions only, or `off`. |
| `heavy_gate` | `all` | Where test, typecheck, install and build runs are kept from exhausting the shared machine: `all` sessions or `off`. It refuses `node --test` without `--test-concurrency` of 4 or less, jest and vitest over more than one spec file without `--maxWorkers` of 4 or less, several such jobs started together with `&`, and any of them while macOS reports critical memory pressure. |
| `prose_gate` | `lead` | Where PR text needs the judge to pass first: `all`, `lead` or `off`. |
| `repos_dir` | `~/workspace` | Where your checkouts live, as `<repos_dir>/<repo name>`. The watcher rebases conflicting PRs there. |
| `memory_dir` | blank | Where leads save lasting corrections as memory files. Leads may also write Claude Code's own `projects/*/memory` directories. |
| `lab_cli` | blank | A remote lab CLI, such as `coder`. Agents may use it for lab runs only. |

## Personal files

`/tech-lead:setup` writes these to `~/.claude/tech-lead/`. Each one is optional.

| File | What it does |
| --- | --- |
| `pr-writing.md` | Your PR writing standard. Replaces [`rules/pr-writing.md`](rules/pr-writing.md). |
| `checks.json` | Which CI checks are static checks, tests or ignored, per repo. |
| `lead-rules.md` | Extra rules for the lead. |
| `worker-rules.md` | Extra rules for workers. |

## Static checks

`check-head.sh` runs the checks a repo declares, in this order:

1. The repo's `check` command in `checks.json`, such as `{"owner/docs": {"check": "python3 scripts/build_index.py --check"}}`.
2. A `check` script in `package.json`, run with `pnpm check`.
3. An executable `scripts/check` or `scripts/lint`, after `scripts/bootstrap` when it exists. In a Go repo it uses the Go version that `go.mod` pins.

A repo with none of these pushes without local checks, and CI runs them.

## Tests

```
TEST_REPO=owner/name TEST_MERGED_PR=<n> tests/run.sh
```

The tests feed recorded tool calls to the hooks. The orphan and stop tests read live PR state, so they need an open red PR and a merged PR of yours in `TEST_REPO`. The run uses a temporary `TECH_LEAD_HOME` and `CLAUDE_CONFIG_DIR`, so it never touches your real leads or settings.

## License

MIT
