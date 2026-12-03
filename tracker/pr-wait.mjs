#!/usr/bin/env node
// Usage: pr-wait.mjs <owner/repo> <pr> [--kind review|comment|check|thread|any] [--author <login>] [--head <sha>]
//                    [--since <iso>] [--timeout <seconds>]
// Waits for a GitHub event on one PR by reading the local event log that events.mjs writes, so it costs no API calls.
// Prints the event as JSON and exits 0, or exits 3 on timeout. While the event monitor isn't receiving the repo, it asks
// GitHub every POLL_MS instead, so a dropped webhook connection never sends the caller back to polling by hand.
import { execFileSync } from 'node:child_process';
import { closeSync, openSync, readSync, statSync } from 'node:fs';
import { EVENTS, forwardedRepos } from './events.mjs';

const args = process.argv.slice(2);
const flag = (name, fallback) => { const i = args.indexOf(`--${name}`); return i >= 0 ? args.splice(i, 2)[1] : fallback; };
const kind = flag('kind', 'any');
const author = flag('author', '');
const head = flag('head', '');
const since = Date.parse(flag('since', new Date().toISOString()));
const timeoutMs = Number(flag('timeout', '3600')) * 1000;
const [repo, prArg] = args;
if (!repo || !prArg) { console.error('usage: pr-wait.mjs <owner/repo> <pr> [--kind ...] [--author ...] [--head ...] [--since ...] [--timeout ...]'); process.exit(2); }
const pr = Number(prArg);

const KIND = {
  review: (e) => e.kind === 'pull_request_review' && e.action === 'submitted',
  comment: (e) => (e.kind === 'issue_comment' || e.kind === 'pull_request_review_comment') && e.action === 'created',
  check: (e) => (e.kind === 'check_suite' && e.action === 'completed') || (e.kind === 'status' && e.state !== 'pending'),
  thread: (e) => e.kind === 'pull_request_review_thread',
  any: () => true,
};
if (!KIND[kind]) { console.error(`unknown --kind ${kind}`); process.exit(2); }
const matches = (e) => e.repo === repo && (e.pr === pr || (e.pr == null && head && e.head?.startsWith(head)))
  && KIND[kind](e) && (!author || (e.actor ?? '').startsWith(author)) && (!head || (e.head ?? '').startsWith(head))
  && Date.parse(e.at) >= since;

const POLL_MS = Number(process.env.PR_WAIT_POLL_MS ?? 120e3);
const api = (path) => JSON.parse(execFileSync('gh', ['api', path], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }));
const after = (iso) => Date.parse(iso) >= since;
const byAuthor = (login) => !author || (login ?? '').startsWith(author);
const POLL = {
  review: () => api(`repos/${repo}/pulls/${pr}/reviews?per_page=100`).filter((r) => r.submitted_at && after(r.submitted_at) && byAuthor(r.user?.login) && (!head || r.commit_id.startsWith(head)))
    .map((r) => ({ kind: 'pull_request_review', action: 'submitted', state: r.state, head: r.commit_id, actor: r.user?.login, at: r.submitted_at, body: (r.body ?? '').slice(0, 300) })),
  comment: () => [...api(`repos/${repo}/issues/${pr}/comments?per_page=100`), ...api(`repos/${repo}/pulls/${pr}/comments?per_page=100`)]
    .filter((c) => after(c.created_at) && byAuthor(c.user?.login))
    .map((c) => ({ kind: c.pull_request_review_id ? 'pull_request_review_comment' : 'issue_comment', action: 'created', actor: c.user?.login, at: c.created_at, body: (c.body ?? '').slice(0, 300), commentId: c.id })),
  check: () => {
    const sha = head || api(`repos/${repo}/pulls/${pr}`).head.sha;
    return api(`repos/${repo}/commits/${sha}/check-suites?per_page=100`).check_suites.filter((c) => c.status === 'completed' && after(c.updated_at))
      .map((c) => ({ kind: 'check_suite', action: 'completed', head: c.head_sha, conclusion: c.conclusion, app: c.app?.slug, at: c.updated_at }));
  },
  any: () => { const p = api(`repos/${repo}/pulls/${pr}`); return after(p.updated_at) && (!head || !p.head.sha.startsWith(head)) ? [{ kind: 'pull_request', action: 'updated', head: p.head.sha, at: p.updated_at }] : []; },
};
POLL.thread = POLL.any;
let lastPoll = 0;
let warned = false;
const poll = () => {
  if (forwardedRepos()?.has(repo) || Date.now() - lastPoll < POLL_MS) { return null; }
  if (!warned) { console.error(`The event monitor isn't receiving ${repo} right now, so this waits on GitHub every ${POLL_MS / 1000}s until it is.`); warned = true; }
  lastPoll = Date.now();
  try { const hit = POLL[kind]()[0]; return hit ? { repo, pr, polled: true, ...hit } : null; } catch { return null; }
};

let offset = 0;
let rest = '';
const scan = () => {
  let size;
  try { size = statSync(EVENTS).size; } catch { return null; }
  if (size < offset) { offset = 0; rest = ''; }
  if (size === offset) { return null; }
  const fd = openSync(EVENTS, 'r');
  const buf = Buffer.alloc(size - offset);
  readSync(fd, buf, 0, buf.length, offset);
  closeSync(fd);
  offset = size;
  const lines = (rest + buf.toString('utf8')).split('\n');
  rest = lines.pop();
  for (const line of lines) {
    try { const e = JSON.parse(line); if (matches(e)) { return e; } } catch { /* partial or foreign line */ }
  }
  return null;
};

const deadline = Date.now() + timeoutMs;
const loop = () => {
  const hit = scan() ?? poll();
  if (hit) { console.log(JSON.stringify(hit)); process.exit(0); }
  if (Date.now() >= deadline) { console.error(`no matching event on ${repo}#${pr} within ${timeoutMs / 1000}s`); process.exit(3); }
  setTimeout(loop, 2000);
};
loop();
