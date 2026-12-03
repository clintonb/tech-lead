#!/usr/bin/env node
// Usage: node events.mjs
// One per machine. Receives GitHub webhook events for every repo an open lead works in, through `gh webhook forward`
// (the cli/gh-webhook extension, which relays through GitHub and deletes its hook on exit), and appends one compact line
// per pull request event to events.jsonl. Trackers and workers read that file instead of polling GitHub.
import { execFileSync, spawn } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { DATA, HOME } from './config.mjs';

export const EVENTS_DIR = join(DATA, 'events');
export const EVENTS = join(EVENTS_DIR, 'events.jsonl');
export const STATUS = join(EVENTS_DIR, 'status.json');
const PID = join(EVENTS_DIR, 'daemon.pid');
// The relay hook each forwarder created, by repo. A forwarder killed without its exit cleanup (a crash, a hard reset)
// leaves its hook behind, and GitHub then refuses every new forwarder for that repo with "Hook already exists".
const HOOKS = join(EVENTS_DIR, 'hooks.json');
const RELAY = /webhook-forwarder\.github\.com/;
const GH = process.env.TECH_LEAD_EVENTS_GH || 'gh';

const relayHooks = (repo) => JSON.parse(execFileSync(GH, ['api', `repos/${repo}/hooks`], { encoding: 'utf8', timeout: 30e3 }))
  .filter((h) => RELAY.test(h.config?.url ?? ''));

// Records the relay hook a just-connected forwarder created, so it can be removed if the forwarder dies uncleanly.
export function rememberHook(repo) {
  const newest = relayHooks(repo).sort((a, b) => b.id - a.id)[0];
  if (!newest) { return null; }
  const all = readJson(HOOKS, {});
  all[repo] = [...new Set([...(all[repo] ?? []), newest.id])];
  writeFileSync(HOOKS, JSON.stringify(all));
  return newest.id;
}

// Deletes the relay hooks this machine's forwarders created for the repo and no live forwarder holds. Returns how many.
export function clearOrphanHooks(repo) {
  const all = readJson(HOOKS, {});
  const mine = new Set(all[repo] ?? []);
  let n = 0;
  for (const h of relayHooks(repo)) {
    if (!mine.has(h.id)) { continue; }
    execFileSync(GH, ['api', '-X', 'DELETE', `repos/${repo}/hooks/${h.id}`], { stdio: 'ignore', timeout: 30e3 });
    n++;
  }
  delete all[repo];
  writeFileSync(HOOKS, JSON.stringify(all));
  return n;
}
const PORT = Number(process.env.TECH_LEAD_EVENTS_PORT || 47311);
const KINDS = ['pull_request', 'pull_request_review', 'pull_request_review_comment', 'pull_request_review_thread', 'issue_comment', 'check_suite', 'status'];
const ROTATE_BYTES = 20 << 20;
const REPOS_EVERY_MS = 5 * 60 * 1000;
const HEARTBEAT_MS = 30 * 1000;
// A forwarder that dies again within this long waits longer before its next start.
const RESTART_MS = [5e3, 30e3, 120e3, 600e3];

// A status file older than this means the daemon is gone, so readers fall back to polling.
export const STALE_STATUS_MS = 2 * HEARTBEAT_MS + 15e3;

const readJson = (p, fallback) => { try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return fallback; } };

// The repos whose events are being received, or null when the daemon isn't running.
export function forwardedRepos() {
  try {
    if (Date.now() - statSync(STATUS).mtimeMs > STALE_STATUS_MS) { return null; }
  } catch { return null; }
  const s = readJson(STATUS, {});
  return new Set(Object.entries(s.repos ?? {}).filter(([, r]) => r.connected).map(([repo]) => repo));
}

// The compact line for one webhook delivery, or null for one that isn't about a pull request.
export function compact(kind, body) {
  const repo = body.repository?.full_name;
  const pr = body.pull_request?.number ?? (body.issue?.pull_request ? body.issue.number : null) ?? body.check_suite?.pull_requests?.[0]?.number ?? null;
  if (!repo || (!pr && kind !== 'status' && kind !== 'check_suite')) { return null; }
  const e = { at: new Date().toISOString(), repo, kind, action: body.action ?? null, pr, actor: body.sender?.login ?? null };
  if (body.review) { Object.assign(e, { state: body.review.state, head: body.review.commit_id, body: (body.review.body ?? '').slice(0, 300) }); }
  if (body.comment) { Object.assign(e, { body: (body.comment.body ?? '').slice(0, 300), commentId: body.comment.id }); }
  if (body.pull_request && !body.review) { Object.assign(e, { head: body.pull_request.head?.sha, merged: body.pull_request.merged ?? null }); }
  if (body.check_suite) { Object.assign(e, { head: body.check_suite.head_sha, conclusion: body.check_suite.conclusion, app: body.check_suite.app?.slug }); }
  if (kind === 'status') { Object.assign(e, { head: body.sha, state: body.state, context: body.context }); }
  if (body.thread) { e.resolved = body.action === 'resolved'; }
  return e;
}

export function record(e) {
  mkdirSync(EVENTS_DIR, { recursive: true });
  try { if (statSync(EVENTS).size > ROTATE_BYTES) { renameSync(EVENTS, `${EVENTS}.1`); } } catch { /* no file yet */ }
  appendFileSync(EVENTS, `${JSON.stringify(e)}\n`);
}

// A lead whose state.json hasn't changed for this long is left out, so old projects nobody closed add no webhooks.
const ACTIVE_MS = 3 * 86400e3;

// Repos of every lead that isn't closed and changed its state recently.
function leadRepos() {
  const leads = join(HOME, 'leads');
  const repos = new Set();
  for (const name of existsSync(leads) ? readdirSync(leads) : []) {
    const path = join(leads, name, 'state.json');
    try { if (Date.now() - statSync(path).mtimeMs > ACTIVE_MS) { continue; } } catch { continue; }
    const s = readJson(path, null);
    if (!s || s.closed) { continue; }
    [s.repo, ...(s.units ?? []).map((u) => u.repo)].filter((r) => typeof r === 'string' && r.includes('/')).forEach((r) => repos.add(r));
  }
  return repos;
}

function alive(pid) { try { process.kill(pid, 0); return true; } catch { return false; } }

function main() {
  mkdirSync(EVENTS_DIR, { recursive: true });
  const other = Number(readJson(PID, 0));
  if (other && other !== process.pid && alive(other)) { console.error(`events: already running as ${other}`); process.exit(0); }
  writeFileSync(PID, String(process.pid));
  const log = (msg) => console.error(`${new Date().toISOString()} ${msg}`);
  const forwarders = new Map();

  createServer((req, res) => {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      res.end('ok');
      try {
        const e = compact(req.headers['x-github-event'], JSON.parse(raw));
        if (e) { record(e); }
      } catch (err) { log(`bad delivery: ${err.message}`); }
    });
  }).listen(PORT, '127.0.0.1', () => log(`listening on 127.0.0.1:${PORT}`));

  const status = () => {
    const repos = Object.fromEntries([...forwarders].map(([repo, f]) => [repo, { connected: f.connected, since: f.since }]));
    writeFileSync(STATUS, JSON.stringify({ pid: process.pid, port: PORT, repos }, null, 1));
  };

  const start = (repo) => {
    const f = forwarders.get(repo) ?? { failures: 0 };
    forwarders.set(repo, f);
    f.connected = false;
    f.startedAt = Date.now();
    f.child = spawn('gh', ['webhook', 'forward', `--repo=${repo}`, `--events=${KINDS.join(',')}`, `--url=http://127.0.0.1:${PORT}/`], { stdio: ['ignore', 'pipe', 'pipe'] });
    const seen = (chunk) => {
      const text = String(chunk);
      if (/Forwarding Webhook events/i.test(text)) {
        f.connected = true; f.since = new Date().toISOString(); f.failures = 0; status(); log(`forwarding ${repo}`);
        try { rememberHook(repo); } catch (err) { log(`${repo}: couldn't record its hook: ${err.message}`); }
      }
      if (/already exists/i.test(text)) { f.orphan = true; }
      if (/error|already exists|forbidden/i.test(text)) { log(`${repo}: ${text.trim().slice(0, 300)}`); }
    };
    f.child.stdout.on('data', seen);
    f.child.stderr.on('data', seen);
    f.child.on('exit', (code) => {
      f.connected = false;
      status();
      if (f.stopped) { return; }
      if (f.orphan) {
        f.orphan = false;
        try {
          const n = clearOrphanHooks(repo);
          if (n) { log(`${repo}: removed ${n} hook(s) a dead forwarder left behind, restarting now`); setTimeout(() => start(repo), RESTART_MS[0]); return; }
          log(`${repo}: the existing relay hook isn't one this machine created, so it stays`);
        } catch (err) { log(`${repo}: couldn't clear the leftover hook: ${err.message}`); }
      }
      if (Date.now() - f.startedAt < 60e3) { f.failures++; }
      const wait = RESTART_MS[Math.min(f.failures, RESTART_MS.length - 1)];
      log(`${repo} forwarder exited (${code}), restarting in ${wait / 1000}s`);
      setTimeout(() => start(repo), wait);
    });
  };

  const sync = () => {
    const want = leadRepos();
    for (const repo of want) { if (!forwarders.has(repo)) { start(repo); } }
    for (const [repo, f] of forwarders) {
      if (!want.has(repo)) { f.stopped = true; f.child?.kill(); forwarders.delete(repo); log(`stopped ${repo}: no open lead uses it`); }
    }
    status();
  };

  try { execFileSync('gh', ['webhook', '--help'], { stdio: 'ignore' }); } catch {
    log('the gh webhook extension is missing: gh extension install cli/gh-webhook');
    process.exit(1);
  }
  sync();
  setInterval(sync, REPOS_EVERY_MS);
  setInterval(status, HEARTBEAT_MS);
  const stop = () => { for (const f of forwarders.values()) { f.stopped = true; f.child?.kill(); } process.exit(0); };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
}

if (import.meta.url === `file://${process.argv[1]}`) { main(); }
