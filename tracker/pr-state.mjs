#!/usr/bin/env node
// Classifies open PRs as red (action needed), waiting, yellow (ready for the owner's review) or green.
// Usage: node pr-state.mjs [--repo owner/name] <pr-number|branch>...   (prints one JSON object per line)
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { checksFor, option, reviewRequest } from './config.mjs';

export { checksFor };
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
// The review bot whose review on the head gates readiness, and the comment that asks it for one. Blank: no bot.
const BOT = option('review_bot').trim();
const REQUEST = reviewRequest();
// The request opens the comment. Anywhere in it, a word like "review" would match ordinary discussion.
const REQUEST_RE = new RegExp(`^\\s*${escapeRe(REQUEST).replace(/\s+/g, '\\s+')}(?![\\w-])`, 'i');
export const repoOfUrl = (url) => new URL(url).pathname.split('/').slice(1, 3).join('/');

// A PR is identified by (repo, number). A unit's own `repo` overrides state.repo. PRs in state.repo keep the bare
// number as key and `#n` as label, so notify-state.json, rebase-log.json and inbox lines read as before; PRs in any
// other repo use `owner/name#n` as key and `name#n` as label.
export const unitRepo = (state, unit) => unit?.repo ?? state.repo;
export const prKey = (state, repo, number) => (repo === state.repo ? String(number) : `${repo}#${number}`);
export const prLabel = (state, repo, number) => (repo === state.repo ? `#${number}` : `${repo.split('/')[1]}#${number}`);
export const labelOfKey = (key) => (/^\d+$/.test(key) ? `#${key}` : key.split('/')[1]);
const matches = (patterns, name) => patterns.some((p) => new RegExp(p, 'i').test(name));

export const isRateLimited = (e) => /rate limit/i.test(`${e?.message ?? ''} ${e?.stdout ?? ''} ${e?.stderr ?? ''}`);

// Retrying into a rate limit only spends more of it, so a rate-limit error is thrown at once.
const retry = (fn) => {
  let err;
  for (let i = 0; i < 3; i++) {
    try { return fn(); } catch (e) { err = e; if (isRateLimited(e)) { break; } execFileSync('sleep', ['2']); }
  }
  throw err;
};
const gql = (query) => retry(() => JSON.parse(execFileSync('gh', ['api', 'graphql', '-f', `query=${query}`], { encoding: 'utf8', maxBuffer: 64 << 20 })));

const PR_FIELDS = `id number title url state isDraft additions deletions baseRefName baseRefOid headRefName mergeable headRefOid
  author { login }
  autoMergeRequest { enabledAt mergeMethod enabledBy { login } }
  reviewThreads(first: 100) { nodes { id isResolved comments(first: 1) { nodes { author { login } path } } } }
  reviews(last: 50) { nodes { author { login } submittedAt body commit { oid } comments { totalCount } } }
  comments(last: 30) { nodes { body createdAt } }
  commits(last: 1) { nodes { commit { committedDate statusCheckRollup { contexts(first: 100) { nodes { __typename
    ... on CheckRun { name conclusion status startedAt completedAt } ... on StatusContext { context state createdAt } } } } } } }`;

const FETCH_BATCH = 15;

export function fetchPrs(refs, repo) {
  const [owner, name] = repo.split('/');
  const field = (r, i) => /^\d+$/.test(String(r))
    ? `p${i}: pullRequest(number: ${r}) { ${PR_FIELDS} }`
    : `p${i}: pullRequests(headRefName: "${r}", states: OPEN, first: 1) { nodes { ${PR_FIELDS} } }`;
  const out = [];
  // GitHub answers a 502 when one query asks for too many PRs, so ask for them in batches.
  for (let start = 0; start < refs.length; start += FETCH_BATCH) {
    const batch = refs.slice(start, start + FETCH_BATCH);
    const data = gql(`{ repository(owner: "${owner}", name: "${name}") { defaultBranchRef { name } ${batch.map(field).join('\n')} } }`).data.repository;
    batch.forEach((r, i) => {
      const v = data[`p${i}`];
      const pr = v?.nodes ? v.nodes[0] ?? null : v;
      if (pr?.state === 'OPEN' && pr.baseRefName !== data.defaultBranchRef?.name) { pr.behindBase = behindBase(repo, pr); }
      out.push(pr);
    });
  }
  return out;
}

// How many of its base branch's commits a stacked PR's branch lacks. GitHub merges a stack in one go only when each
// branch contains the head of the one below, so any number above 0 breaks the stack. null when GitHub can't say.
function behindBase(repo, pr) {
  try {
    // baseRefOid can lag the base branch, so compare against the branch itself.
    const c = JSON.parse(execFileSync('gh', ['api', `repos/${repo}/compare/${encodeURIComponent(pr.baseRefName)}...${pr.headRefOid}`, '--jq', '{behind_by, base: .base_commit.sha}'], { encoding: 'utf8' }));
    pr.baseHead = c.base;
    return c.behind_by;
  } catch { return null; }
}

const isDone = (c) => (c.__typename === 'CheckRun' ? c.status === 'COMPLETED' : !['PENDING', 'EXPECTED'].includes(c.state));

// A head's rollup keeps every run of a check, including one cancelled because a newer run of the same check replaced
// it. Only the newest run per name decides the check: a run still going, else the one that started last.
export function latestRuns(contexts) {
  const rank = (c) => [isDone(c) ? 0 : 1, c.startedAt ?? c.createdAt ?? c.completedAt ?? ''];
  const newest = new Map();
  for (const c of contexts) {
    const name = c.name ?? c.context;
    const prev = newest.get(name);
    const [a, b] = [rank(c), prev && rank(prev)];
    if (!prev || a[0] > b[0] || (a[0] === b[0] && a[1] >= b[1])) { newest.set(name, c); }
  }
  return [...newest.values()];
}

export function classify(pr) {
  const repo = repoOfUrl(pr.url);
  const config = checksFor(repo);
  const head = pr.commits.nodes[0]?.commit;
  const contexts = head?.statusCheckRollup?.contexts.nodes ?? [];
  const failed = { static: [], test: [] };
  const pending = { static: [], test: [] };
  let started = 0;
  for (const c of latestRuns(contexts)) {
    const name = c.name ?? c.context;
    if (matches(config.ignore, name)) { continue; }
    started++;
    const kind = matches(config.test, name) ? 'test' : 'static';
    const done = isDone(c);
    const ok = c.__typename === 'CheckRun' ? ['SUCCESS', 'NEUTRAL', 'SKIPPED'].includes(c.conclusion) : c.state === 'SUCCESS';
    if (!done) { pending[kind].push(name); } else if (c.conclusion === 'CANCELLED') { failed[kind].push(`${name} (cancelled, re-run it)`); } else if (!ok) { failed[kind].push(name); }
  }

  const openThreads = pr.reviewThreads.nodes.filter((t) => !t.isResolved).map((t) => ({
    id: t.id, author: t.comments.nodes[0]?.author?.login, path: t.comments.nodes[0]?.path,
  }));
  const useBot = Boolean(BOT) && config.reviewBot !== false;
  const botReviews = useBot ? pr.reviews.nodes.filter((r) => (r.author?.login ?? '').startsWith(BOT) && r.body.trim()) : [];
  const onHead = botReviews.filter((r) => r.commit?.oid === pr.headRefOid).at(-1);
  // A round is a bot review on a distinct commit that still asked for something: not an APPROVE, a listed finding, or
  // an inline comment. A bot can head every review APPROVE and put its findings in threads.
  const reviewRounds = new Set(botReviews
    .filter((r) => !/APPROVE/.test(r.body.split('\n')[0]) || /\*\*P\d\*\*/.test(r.body) || r.comments?.totalCount > 0)
    .map((r) => r.commit?.oid)).size;
  // On an approved head only P0 and P1 findings block. The owner's rule: fix those, decline each P2 or P3 in a thread
  // reply that states its bound, resolve the thread, and stop. An unresolved thread still blocks through openThreads.
  const listed = onHead ? [...onHead.body.matchAll(/\*\*P(\d)\*\*\s+([^\n]+)/g)].map((m) => ({ p: Number(m[1]), title: m[2].trim() })) : [];
  const approved = Boolean(onHead) && /APPROVE/.test(onHead.body.split('\n')[0]);
  const blocking = approved ? listed.filter((f) => f.p <= 1) : listed;
  const findings = blocking.map((f) => `P${f.p} ${f.title}`);
  const minorFindings = approved ? listed.filter((f) => f.p > 1).map((f) => `P${f.p} ${f.title}`) : [];
  const inline = approved ? 0 : onHead?.comments?.totalCount ?? 0;
  const verdict = onHead ? (approved && !findings.length ? 'approve' : 'changes') : null;
  const headAt = head?.committedDate ?? '';
  const requested = Boolean(REQUEST) && pr.comments.nodes.some((c) => REQUEST_RE.test(c.body) && c.createdAt >= headAt);
  const rereview = verdict === 'changes' && Boolean(REQUEST) && pr.comments.nodes.some((c) => REQUEST_RE.test(c.body) && c.createdAt > onHead.submittedAt);

  const actions = [];
  if (pr.mergeable === 'CONFLICTING') { actions.push(`conflicts with ${pr.baseRefName}`); }
  if (pr.behindBase > 0) {
    actions.push(`lacks the head of ${pr.baseRefName} (${(pr.baseHead ?? pr.baseRefOid).slice(0, 8)}), so its stack can't merge in one go: rebase onto it with \`git rebase --onto origin/${pr.baseRefName} $(git merge-base --fork-point origin/${pr.baseRefName} HEAD)\` and push with ready-push.sh --force-with-lease`);
  }
  if (failed.static.length) { actions.push(`static checks failed: ${failed.static.join(', ')}`); }
  if (failed.test.length) { actions.push(`tests failed: ${failed.test.join(', ')}`); }
  if (openThreads.length) { actions.push(`${openThreads.length} unresolved thread(s): ${openThreads.map((t) => t.id).join(', ')}`); }
  if (verdict === 'changes' && !rereview) {
    const what = findings.length ? `finding(s) still to fix or disprove: ${findings.join('; ')}`
      : inline ? `${inline} inline finding(s): fix them, or reply with the evidence and request a review on this head`
        : 'requested changes';
    actions.push(`${BOT} review on ${pr.headRefOid.slice(0, 8)} lists ${what}`);
  }
  if (useBot && !verdict && !requested) { actions.push(`no ${BOT} review requested on head ${pr.headRefOid.slice(0, 8)}`); }

  const waits = [];
  if (!started) { waits.push('CI not started on head'); }
  if (pending.static.length) { waits.push(`static checks running: ${pending.static.join(', ')}`); }
  if (useBot && ((!verdict && requested) || rereview)) { waits.push(`${BOT} review running`); }

  const state = actions.length ? 'red'
    : waits.length ? 'waiting'
      : pending.test.length ? 'yellow'
        : 'green';
  return {
    repo, number: pr.number, title: pr.title, url: pr.url, branch: pr.headRefName, base: pr.baseRefName,
    head: pr.headRefOid, conflicting: pr.mergeable === 'CONFLICTING', draft: pr.isDraft, autoMerge: pr.autoMergeRequest ? { method: pr.autoMergeRequest.mergeMethod, enabledAt: pr.autoMergeRequest.enabledAt, by: pr.autoMergeRequest.enabledBy?.login } : null, additions: pr.additions, deletions: pr.deletions,
    nodeId: pr.id, headFindings: verdict === 'changes', state, actions, waits, testsRunning: pending.test, openThreads, minorFindings, reviewRounds, pushedAt: headAt,
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  const ri = args.indexOf('--repo');
  const repo = ri >= 0 ? args.splice(ri, 2)[1] : execFileSync('gh', ['repo', 'view', '--json', 'nameWithOwner', '--jq', '.nameWithOwner'], { encoding: 'utf8' }).trim();
  if (!args.length) {
    console.error('usage: pr-state.mjs [--repo owner/name] <pr-number|branch>...');
    process.exit(64);
  }
  for (const [i, pr] of fetchPrs(args, repo).entries()) {
    console.log(JSON.stringify(pr && pr.state === 'OPEN' ? classify(pr) : { ref: args[i], state: pr ? pr.state.toLowerCase() : 'none' }));
  }
}
