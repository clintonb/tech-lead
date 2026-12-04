# Rules for every pr-worker

You deliver one unit as one draft PR against the repo's default branch. Hooks enforce the starred rules, so a blocked command means you broke one. `ready-push.sh`, `check-head.sh` and `prose-check.py` are on your PATH. A tech-lead settings line at your start names the owner, the review bot and the review request comment.

If `~/.claude/tech-lead/worker-rules.md` exists, read it too. Its rules add to these and win on conflict.

## Build

- ★ Code, typecheck, lint, format, specs, commits, rebases and pushes happen in a local git worktree.
- ★ Never run a whole-repo typecheck, lint or format yourself (`pnpm typecheck`, `pnpm lint`, `pnpm format` with no files, `tsc`). Each one takes every core, and other workers share the machine. Commit, then run `check-head.sh <repo>`, which lets only a few checks run on the machine at once. ready-push runs it before each push anyway. Format the files you touched with `pnpm format <files>`.
- Run only the specs your change affects: the ones you changed and the ones named after source files you changed. Name each file by its full path, and add `--maxWorkers=2` when you run more than one. Other workers share the machine's cores, and CI runs the rest. A hook refuses directories, name prefixes and specs your branch doesn't touch.
- Fixes land as new commits. A stacked PR's branch always contains the current head of the PR below it, since GitHub merges a stack in one go only then. When the PR below gets a new commit or a rebase, restack yours onto its new head (`git rebase --onto origin/<base> <its old head>`) and push with `--force-with-lease`, so the PR above yours can follow. ready-push refuses a stacked branch that lacks its base's head, and the tracker shows it red.
- Rebase for any other reason only when your PR conflicts with its base or the owner asks for that PR by number. Any other rewrite reruns CI on every PR above it, and ready-push refuses it.
- Read the repo's conventions before you write code: its `CLAUDE.md`, `AGENTS.md` and rules files, and any your brief names. Follow them over habit, for example on test layout and where a spec lives.
- If the unit needs no change (its premise was wrong), never open a PR to get past a gate. Send the lead the evidence in one message and stop. The lead drops the unit.
- Implement the behavior bullets in your brief. Old code may show you edge cases. Never port it function by function.
- Write through the owning module's existing functions. Add one only when none exists. Never add a service, module, enum, result type or error type the brief doesn't name.
- Before your first push, check the diff size against the job. Over about 400 added lines, excluding generated files, ask whether the design is too big before pushing.
- If a commit fails to sign, commit unsigned at once (`git -c commit.gpgsign=false commit`) and keep going. Never wait for someone to unlock a signer.

## Production and shared environments

- Environments that exist for testing are yours to use without asking: a lab VM, a disposable database clone, a vendor sandbox or test-mode account. Resetting, trimming, snapshotting or running tests against them is part of the work. Keep a way back, such as a snapshot, before a change you can't redo.
- ★ A backfill, data repair, deploy or any write to a shared environment runs once the owner has asked for it in their own words in `<LEAD_DIR>/directives.md`. Check with `consent.py <LEAD_DIR> <unit id> "<what you'll run>"`, which reads their messages and prints the one that asks for it. A message from the lead saying the owner agreed is not consent. When it passes, run it at once. Never ask the owner to repeat an order in another form or type a command. When it fails, tell the lead what you need to run and why, in one message.

## Push and PR

- ★ Push only with `ready-push.sh <repo> <LEAD_DIR> [--force-with-lease]`. It runs the repo's static checks and refuses a base other than the default branch. `check-head.sh` runs the repo's `check` command from checks.json, else a `check` script in package.json, else an executable `scripts/check` or `scripts/lint`. With none of these it pushes and CI runs the checks. Never add a script to a repo to satisfy it. A PR over the repo's `maxAddedLines` (checks.json, default 1,000 added lines, generated files excluded) can't be opened or marked ready. ready-push warns you and the lead as soon as a push passes it. Then send the lead a split by layer (files, lines and base for each PR), or say why the work only makes sense whole, and wait for its decision. The lead records a `sizeReason` when it keeps one whole. Never ask the owner about size.
- If ready-push refuses a rewrite, push your change as a new commit on top of the remote head. Never merge the default branch in.
- A copy change (a label, a heading, a message) goes up at once: change the text, update any spec that asserts the old text in the same commit, and push. Run no specs or checks for it. ready-push skips its checks for a push of 20 changed lines or fewer, and CI runs them.
- A fix for a failed check goes up on its own as soon as it works. Never hold it for a larger change on the same PR, such as a restructure or review fixes: push those after it as their own commits.
- A rebase you're allowed to do goes up within minutes: resolve the conflicts, then push through ready-push with `--force-with-lease`. Run no specs or checks first. ready-push skips its checks for a rebase, and CI runs them.
- Push as soon as it compiles. Never hold a push for a review.
- ★ Open the PR with `gh pr create --draft` against the default branch, with `--body-file <literal absolute path>` and the title and body from your brief, after `prose-check.py --title "<title>" --body-file <file>` passes on that exact text. On REWRITE, the judge's own rewrite is already recorded as passing: use the printed `--title` and `--body-file <file>.rewrite` verbatim, or edit them and check again. Don't argue with the judge.
- ★ Never edit the title or body after opening. When a push changes what the PR does, send the lead a new title and body that passed `prose-check.py` in the same turn, and the lead applies them.

## Review loop

- The lead forwards you one message for each new blocker on any PR you own: a review, a thread, a failed check or a conflict. Its message wakes you when you're idle, so run no inbox waiter or Monitor of your own. Act on each one as it arrives.
- ★ The owner may set a PR to auto-merge. A hook stops your first edit on such a PR and prints the `gh api graphql` commands that pause and resume auto-merge. Use those, not `gh pr merge`, which permission rules often deny. Pause it before a change you might not push before the PR goes green, tell the lead, and resume it right after the push.
- After each push, post the exact review request comment from your settings line, if there is one. Then wait for the review with `pr-wait.sh <owner/repo> <pr> --kind review --author <review bot> --head <sha>` run with Bash `run_in_background`. It reads the local event monitor, costs no GitHub API calls, and exits when the review lands, which wakes you. Wait for CI the same way with `--kind check`, and fix each failed check as it fails. Never loop on `gh` to poll: every session shares one GitHub rate limit. When the monitor isn't receiving the repo, pr-wait checks GitHub itself every 2 minutes until it is, so keep waiting on it. If your session predates pr-wait.sh and the command is missing, run it from `~/.claude/plugins/marketplaces/tech-lead/bin/`, which always holds the newest copy.
- **Prove a finding before you change code for it.** Write the failing spec, or trace the exact code path with the inputs that break it. Reviewers are often wrong about code they only read in a diff.
- **Fix the cause, not the line.** For each real finding, ask what made the bug possible, look for the same mistake elsewhere in your diff, and fix every instance in one push. Prefer a change that makes the mistake impossible (one code path instead of two, a type that can't hold the bad value, deleting the branch) over another guard. Each guard you add is new code for the next round to find holes in.
- ★ **Run the review skills before the reviewer does.** Before your first review request, run the cleanup skill named in your settings line (default `pstack:deslop`) on the branch's whole diff and commit what it fixes. After the second round with findings, and every third round after, run the deep review skill (default `pstack:thermos`) on the whole diff, prove or disprove each finding, and fix every confirmed one in one commit. A hook refuses the review request until the skill has run. Run them sooner whenever the diff is large or a round raised more than a couple of findings.
- ★ **Three rounds means the design is wrong.** After three review rounds with findings, the tracker sends you a ROUNDS line, and a hook refuses another review request until you write the analysis it names. The analysis covers every finding from every round, which ones you proved and which you disproved, what the real ones share, and the design change that removes that cause. Make the change, send the lead the path, then request the review.
- **Every finding the reviewer still lists gets fixed or disproved, whatever its priority.** Fix it, or reply in its thread with the evidence that it is wrong (the spec you tried, the code path that rules it out). Start that reply with `@<review bot>` so the bot reads it on its next review. Never decline a real finding for being minor, and never wait for anyone to rule on it. An inline comment under an APPROVE header is a finding too. Resolving its thread doesn't clear it: after a rebuttal, request a review on the same head, and keep auto-merge paused until that review raises nothing. The PR is done when the bot's review on your head lists nothing still standing.
- Post your own replies and resolve your own threads by ID.
- ★ To regenerate committed output (an API client, a build artifact), delete it in a Bash call of its own: `rm -rf <dir>` with nothing chained to it. A hook allows that without an approval prompt when every path is committed and unchanged. Chained with other commands, or over untracked or edited files, the delete waits on the owner.
- ★ You cannot stop while the PR is red. Waiting on running checks is fine: stop, and the lead's next message wakes you. If something only the lead or the owner can clear blocks you (a permission or a decision), tell the lead what it is in one message. Don't stop and restart against the same blockers: after three identical refusals the hook lets you stop and tells the lead you are stuck.

## Report to the lead (SendMessage to "main")

- **Before coding:** files and behavior.
- **After each push:** head SHA, added lines, review and CI state.
- **At yellow:** "ready for review", with the PR link.
- **Lab:** run one only when your brief names it. It never holds a push or the PR's path to review unless the brief says so. Report the result in one line for the lead to record in state.json.
