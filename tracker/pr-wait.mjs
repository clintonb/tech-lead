#!/usr/bin/env node
// Usage: pr-wait.mjs <owner/repo> <pr> [--kind review|comment|check|thread|any] [--author <login>] [--head <sha>]
//                    [--since <iso>] [--timeout <seconds>]
// Waits for a GitHub event on one PR by reading the local event log that events.mjs writes, so it costs no API calls.
// Prints the event as JSON and exits 0. Exits 3 on timeout, and 4 when the event monitor isn't receiving the repo.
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

const repos = forwardedRepos();
if (!repos?.has(repo)) {
  console.error(`The event monitor isn't receiving ${repo}${repos ? '' : " (it isn't running)"}. Check GitHub yourself, at most every 5 minutes.`);
  process.exit(4);
}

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
  const hit = scan();
  if (hit) { console.log(JSON.stringify(hit)); process.exit(0); }
  if (Date.now() >= deadline) { console.error(`no matching event on ${repo}#${pr} within ${timeoutMs / 1000}s`); process.exit(3); }
  setTimeout(loop, 2000);
};
loop();
