#!/usr/bin/env node
// Usage: node build.mjs <lead-dir> [--json] [--publish] [--watch]
//   --watch    every minute: rebase conflicting PRs, republish, and write new blockers to inbox/<owner>.log
//   --json     print {awaiting, inProgress, orphans} for the lead instead of rendering
//   --publish  publish when the content changed and the tracker_publisher setting names a publisher. For superset: a new
//              version of state.pageId, or a new org page whose id is saved there
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync, closeSync, existsSync, mkdirSync, openSync, readFileSync, readSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';
import { classify, fetchPrs, isRateLimited, labelOfKey, prKey, prLabel, unitRepo } from './pr-state.mjs';
import { liveOwners } from './owners.mjs';
import { rebaseConflicting } from './rebase.mjs';
import { cleanupUnit } from './cleanup.mjs';
import { DATA, option, ownerName } from './config.mjs';
import { EVENTS, forwardedRepos } from './events.mjs';

// Every watcher shares one GitHub GraphQL budget, so a board that isn't changing polls less often.
const FAST_MS = 60 * 1000;
const SLOW_MS = 5 * 60 * 1000;
const QUIET_TICKS = 5;
const WAKE_CHECK_MS = 15 * 1000;
// An event wakes the watcher at most this often, so a burst of CI events costs one rebuild.
const EVENT_MIN_GAP_MS = 60 * 1000;
// Kinds that can change a PR's state. Commit status events carry no PR and arrive by the hundred per push; the
// check_suite completion covers them.
const WAKE_KINDS = new Set(['pull_request', 'pull_request_review', 'pull_request_review_comment', 'pull_request_review_thread', 'issue_comment', 'check_suite']);
// With the event monitor receiving every repo of the lead, a tick runs on their events, and this often regardless.
const EVENT_SAFETY_MS = 15 * 60 * 1000;
// With nothing to watch for, a watcher exits rather than spend the shared budget. The lead's hooks start it again.
const LEAD_IDLE_MS = 15 * 60 * 1000;
const IDLE_TICKS = 2;
// A conflict needs only a rebase; other blockers can need real work before the next push.
const STALE_CONFLICT_MS = 10 * 60 * 1000;
const STALE_MS = 30 * 60 * 1000;
// A head that stays red after this many STALE lines needs something only the lead or owner can clear. More lines are noise.
const STALE_MAX = 2;
const MERGED_DAYS = 3;
const HOLD = ['paused', 'blocked'];
// From this many review rounds with findings, another request needs a written analysis first (role-gate.py).
export const ROUNDS_LIMIT = 3;

const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const pt = (iso) => (iso ? new Date(iso).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }) : '');
const readJson = (p, fallback) => (existsSync(p) ? JSON.parse(readFileSync(p, 'utf8')) : fallback);

function discover(state, repo) {
  if (!state.branchPrefixes?.length) { return []; }
  const out = execFileSync('gh', ['pr', 'list', '--repo', repo, '--state', 'open', '--author', '@me', '--limit', '200', '--json', 'number,headRefName'], { encoding: 'utf8' });
  // A prefix ends at a separator, so `me/vor-2187` doesn't also claim `me/vor-21870-...`.
  const claims = (b, ref) => ref.startsWith(b) && (/[-/_]$/.test(b) || ref.length === b.length || /[-/_]/.test(ref[b.length]));
  return JSON.parse(out).filter((p) => state.branchPrefixes.some((b) => claims(b, p.headRefName))).map((p) => p.number);
}

// GitHub stacks that contain at least one of the given PRs, bottom first.
function fetchStacks(repo, numbers) {
  let stacks = [];
  try {
    const out = execFileSync('gh', ['api', '--paginate', `repos/${repo}/stacks?state=open&per_page=100`], { encoding: 'utf8' });
    stacks = JSON.parse(`[${out.trim().replace(/\]\s*\[/g, '],[')}]`).flat();
  } catch { return []; }
  return stacks
    .filter((st) => st.pull_requests.some((p) => numbers.has(p.number)))
    .map((st) => ({ repo, number: st.number, url: `https://github.com/${repo}/stack/${st.number}`, base: st.base.ref, prs: st.pull_requests.map((p) => ({ number: p.number, title: p.title, state: p.merged_at ? 'merged' : p.state })) }));
}

export function collect(dir) {
  const state = readJson(join(dir, 'state.json'), null);
  if (!state) { throw new Error(`${dir}/state.json is missing`); }
  state.units ??= [];

  const repos = [...new Set([state.repo, ...state.units.map((u) => unitRepo(state, u))])];
  const fetched = repos.flatMap((repo) => {
    const units = state.units.filter((u) => unitRepo(state, u) === repo);
    const refs = [...new Set([...units.map((u) => u.pr ?? u.branch).filter(Boolean).map(String), ...(repo === state.repo ? discover(state, repo) : []).map(String)])];
    return refs.length ? fetchPrs(refs, repo) : [];
  });
  const live = liveOwners(dir);
  const rebaseLog = readJson(join(dir, 'rebase-log.json'), {});
  const prs = [];
  for (const pr of fetched) {
    if (!pr || pr.state !== 'OPEN') { continue; }
    const c = classify(pr);
    c.key = prKey(state, c.repo, c.number);
    c.label = prLabel(state, c.repo, c.number);
    const unit = state.units.find((u) => unitRepo(state, u) === c.repo && (String(u.pr) === String(c.number) || u.branch === c.branch));
    c.unit = unit?.id ?? null;
    c.owner = unit?.owner ?? null;
    c.paused = HOLD.includes(unit?.status);
    c.status = unit?.status ?? null;
    c.ownerLive = Boolean(c.owner && live.has(c.owner));
    const rb = rebaseLog[c.key];
    const conflict = `conflicts with ${c.base}`;
    if (rb?.result === 'conflict' && rb.head === c.head && rb.files.length) {
      c.actions = c.actions.map((a) => (a === conflict ? `${conflict}, auto-rebase failed in ${rb.files.join(', ')}` : a));
    } else if (rb?.result === 'no-checkout' && rb.head === c.head) {
      c.actions = c.actions.map((a) => (a === conflict ? `${conflict}, no local checkout of ${c.repo} to auto-rebase: rebase it by hand` : a));
    }
    if (unit?.labBlocksReview && !unit.lab && (c.state === 'yellow' || c.state === 'green')) {
      c.state = 'waiting';
      c.waits.push(`lab run ${ownerName()} made a blocker is not recorded`);
    }
    prs.push(c);
  }

  for (const p of prs) {
    const parent = prs.find((q) => q.repo === p.repo && q.branch === p.base);
    p.parentLabel = parent ? `${parent.label} ${parent.title}` : null;
    p.childLabels = prs.filter((q) => q.repo === p.repo && q.base === p.branch).map((q) => q.label);
    if (!parent && !['master', 'main'].includes(p.base)) {
      p.state = 'red';
      p.actions.push(`based on ${p.base}, which has no open PR: move this PR's own commits onto the default branch or a live parent and retarget`);
    }
  }
  const openKeys = new Set(prs.map((p) => p.key));
  const stacks = repos.flatMap((repo) => fetchStacks(repo, new Set(prs.filter((p) => p.repo === repo).map((p) => p.number))));
  const byKey = new Map(prs.map((p) => [p.key, p]));
  for (const st of stacks) {
    st.prs.forEach((sp) => { sp.key = prKey(state, st.repo, sp.number); sp.label = prLabel(state, st.repo, sp.number); });
    st.prs.forEach((sp, i) => {
      const p = byKey.get(sp.key);
      if (!p) { return; }
      const below = st.prs.slice(0, i).filter((b) => b.state !== 'merged');
      p.stack = { number: st.number, url: st.url, position: i + 1, size: st.prs.length, mergesAfter: below.map((b) => b.number), mergesAfterLabels: below.map((b) => b.label) };
    });
    st.prs.forEach((sp) => { const p = byKey.get(sp.key); sp.trackerState = p?.state ?? sp.state; sp.title = sp.title || p?.title || ''; });
  }
  return {
    state,
    stacks,
    autoMerging: prs.filter((p) => p.autoMerge && p.state !== 'red'),
    awaiting: prs.filter((p) => !p.autoMerge && (p.state === 'yellow' || p.state === 'green')),
    inProgress: prs.filter((p) => p.state === 'red' || (!p.autoMerge && p.state === 'waiting')),
    orphans: prs.filter((p) => p.state === 'red' && !p.ownerLive && !p.paused),
    notStarted: state.units.filter((u) => !u.pr && !prs.some((p) => p.repo === unitRepo(state, u) && p.branch === u.branch) && u.status !== 'merged' && u.status !== 'dropped'),
    merged: state.units.filter((u) => u.status === 'merged' || (u.pr && !openKeys.has(prKey(state, unitRepo(state, u), u.pr)) && u.status !== 'dropped')),
  };
}

const stackNote = (p) => (p.stack
  ? `<br><small><a href="${esc(p.stack.url)}">stack #${p.stack.number}</a>, ${p.stack.position} of ${p.stack.size}${p.stack.mergesAfter.length ? `, merges after ${p.stack.mergesAfterLabels.join(', ')}` : ', merges first'}</small>`
  : ['master', 'main'].includes(p.base) ? ''
    : p.parentLabel ? `<br><small>builds on ${esc(p.parentLabel)}</small>`
      : `<br><small class="warn">based on ${esc(p.base)}, which has no open PR</small>`);
const childNote = (p) => (p.childLabels?.length ? `<br><small>${esc(p.childLabels.join(', '))} ${p.childLabels.length === 1 ? 'builds' : 'build'} on this</small>` : '');
const prCell = (p) => `<a href="${esc(p.url)}">${esc(p.label)}</a> ${esc(p.title)}${stackNote(p)}${childNote(p)}`;
const size = (p) => `+${p.additions.toLocaleString('en-US')}/&minus;${p.deletions.toLocaleString('en-US')}`;

const ANSWERED_DAYS = 3;

function renderQuestions(questions) {
  const waiting = questions.filter((q) => q.status === 'open' || q.status === 'pending');
  const cutoff = Date.now() - ANSWERED_DAYS * 86400e3;
  const answered = questions.filter((q) => q.status === 'answered' && Date.parse(q.answeredAt) >= cutoff).reverse();
  if (!waiting.length && !answered.length) { return ''; }
  const waitRows = waiting.map((q) => `<tr class="${q.status === 'open' ? 'orphan' : ''}"><td>${pt(q.asked)}</td><td>${esc(q.text)}</td><td>${q.status === 'open' ? '<strong>No answer yet</strong>' : `Finding out: ${esc(q.pending)}`}</td></tr>`);
  const ansRows = answered.map((q) => `<tr><td>${pt(q.asked)}</td><td>${esc(q.text)}</td><td>${esc(q.answer)}<br><small>${pt(q.answeredAt)}</small></td></tr>`);
  return `<h2>Your questions (${waiting.length} waiting)</h2>
${waitRows.length ? `<div class="wide"><table><tr><th>Asked</th><th>Question</th><th>Status</th></tr>${waitRows.join('')}</table></div>` : '<p class="lede">Every question has an answer.</p>'}
${ansRows.length ? `<details open><summary>Answered in the last ${ANSWERED_DAYS} days (${ansRows.length})</summary><div class="wide"><table><tr><th>Asked</th><th>Question</th><th>Answer</th></tr>${ansRows.join('')}</table></div></details>` : ''}`;
}

function renderAsks(asks) {
  const open = asks.filter((a) => a.status === 'open');
  if (!open.length) { return ''; }
  const rows = open.map((a) => `<tr class="orphan"><td>${pt(a.asked)}</td><td>${esc(a.text)}</td></tr>`);
  return `<h2>Waiting on you (${open.length})</h2>
<div class="wide"><table><tr><th>Asked</th><th>Question from the lead</th></tr>${rows.join('')}</table></div>`;
}

// Decisions the lead made without the owner (bin/decide.py), listed until the owner has reviewed them.
function renderDecisions(decisions) {
  const since = readJson(join(DATA, 'unattended.json'), {}).since;
  const open = decisions.filter((x) => !x.reviewedAt);
  const banner = since ? `<p class="warn"><strong>Unattended mode is on</strong> (since ${pt(since)}). The lead decides open questions itself and lists them here. Type <code>unattended off</code> in a lead session to end it.</p>` : '';
  if (!open.length) { return banner; }
  const rows = open.map((x) => `<tr><td>${pt(x.at)}</td><td>${esc(x.question)}</td><td><strong>${esc(x.decision)}</strong><br><small>${esc(x.why)}</small></td><td>${x.pr ? `<a href="${esc(x.pr)}">PR</a>` : ''}</td></tr>`);
  return `${banner}<h2>Decided while you were away (${open.length})</h2>
<div class="wide"><table><tr><th>When</th><th>Question</th><th>Decision</th><th>PR</th></tr>${rows.join('')}</table></div>`;
}

function render(view, questions = [], note = '', asks = [], decisions = []) {
  const { state, awaiting, autoMerging, inProgress, notStarted, stacks, merged } = view;
  const STATE_LABEL = { red: 'blocked', waiting: 'checks running', yellow: 'tests running', green: 'green', merged: 'merged', open: 'open', closed: 'closed' };
  const stackItems = stacks.map((st) => `<li><a href="${esc(st.url)}">Stack #${st.number}</a> onto ${esc(st.base)}, merge bottom first: ${st.prs.map((sp) => `<a href="https://github.com/${esc(st.repo)}/pull/${sp.number}">${esc(sp.label)}</a> ${esc(sp.title)} <small>(${esc(STATE_LABEL[sp.trackerState] ?? sp.trackerState)})</small>`).join(' &rarr; ')}</li>`);
  const lab = (p) => esc(state.units.find((u) => u.id === p.unit)?.lab ?? 'not run');
  const awaitRows = awaiting.map((p) => `<tr><td>${prCell(p)}</td><td>${p.state === 'green' ? 'All checks green' : `Tests running (${p.testsRunning.length})`}</td><td class="num">${size(p)}</td><td>${lab(p)}</td><td>${pt(p.pushedAt)}</td></tr>`);
  const progRows = inProgress
    .map((p) => `<tr class="${p.state === 'red' && !p.ownerLive ? 'orphan' : ''}"><td>${prCell(p)}</td><td>${esc(p.owner ?? 'no owner')}${p.owner && !p.ownerLive ? ' <strong>(not running)</strong>' : ''}</td><td>${p.paused ? '<strong>Paused.</strong> ' : ''}${p.autoMerge ? '<strong>Auto-merge on.</strong> ' : ''}${esc([...p.actions, ...p.waits].join('; '))}</td><td class="num">${size(p)}</td></tr>`);
  const autoRows = autoMerging.map((p) => `<tr><td>${prCell(p)}</td><td>${p.state === 'green' ? 'All checks green' : p.state === 'yellow' ? `Tests running (${p.testsRunning.length})` : esc(p.waits.join('; '))}</td><td>${esc(p.autoMerge.method.toLowerCase())}${p.autoMerge.by ? ` by ${esc(p.autoMerge.by)}` : ''}<br><small>${pt(p.autoMerge.enabledAt)}</small></td><td class="num">${size(p)}</td></tr>`);
  const todo = notStarted.map((u) => `<li>${esc(u.title ?? u.id)}${u.owner ? ` (${esc(u.owner)})` : HOLD.includes(u.status) ? '' : ' <strong>(no owner, not held)</strong>'}${HOLD.includes(u.status) ? ` <small>${esc(u.status)}${u.blockedOn ? ` on ${esc(u.blockedOn)}` : ''}</small>` : ''}</li>`);
  const cutoff = Date.now() - MERGED_DAYS * 86400e3;
  const mergedItems = merged
    .filter((u) => u.pr && u.status !== 'dropped' && (!u.mergedAt || Date.parse(u.mergedAt) >= cutoff))
    .map((u) => `<li><a href="https://github.com/${esc(u.repo ?? state.repo)}/pull/${u.pr}">${esc(prLabel(state, u.repo ?? state.repo, u.pr))}</a> ${esc(u.title ?? u.id)}</li>`);
  return `
<h1>${esc(state.title)}</h1>
${note ? `<p class="warn"><strong>${esc(note)}</strong></p>` : ''}
${renderDecisions(decisions)}
${renderAsks(asks)}
${renderQuestions(questions)}
<h2>Awaiting ${esc(ownerName())} (${awaiting.length})</h2>
${awaitRows.length ? `<div class="wide"><table><tr><th>PR</th><th>CI</th><th>Size</th><th>Lab</th><th>Last push</th></tr>${awaitRows.join('')}</table></div>` : '<p class="lede">Nothing is ready for review.</p>'}
${todo.length ? `<h2>Not started (${todo.length})</h2><ul>${todo.join('')}</ul>` : ''}
<h2>Auto-merging (${autoMerging.length})</h2>
${autoRows.length ? `<div class="wide"><table><tr><th>PR</th><th>CI</th><th>Auto-merge</th><th>Size</th></tr>${autoRows.join('')}</table></div>` : '<p class="lede">None.</p>'}
<h2>In progress (${inProgress.length})</h2>
${progRows.length ? `<div class="wide"><table><tr><th>PR</th><th>Owner</th><th>Blockers</th><th>Size</th></tr>${progRows.join('')}</table></div>` : '<p class="lede">None.</p>'}
${stackItems.length ? `<h2>Stacks (${stackItems.length})</h2><ul>${stackItems.join('')}</ul>` : ''}
${mergedItems.length ? `<h2>Merged (${mergedItems.length})</h2><ul>${mergedItems.join('')}</ul>` : ''}`;
}

const STYLE = `<style>
  main { max-width: 80rem; margin: 0 auto; padding: 2rem 1rem 4rem; }
  .wide { overflow-x: auto; }
  table { border-collapse: collapse; width: 100%; font-size: 0.9rem; }
  th, td { text-align: left; padding: 0.35rem 0.6rem; border-bottom: 1px solid var(--sp-border, #ddd); vertical-align: top; }
  th { color: var(--sp-muted, #666); font-weight: 600; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  small, .lede { color: var(--sp-muted, #666); }
  .warn { color: #b4531f; }
  summary { cursor: pointer; color: var(--sp-muted, #666); margin: 0.5rem 0; }
  tr.orphan td { background: rgba(220, 60, 40, 0.08); }
  .shots { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 24rem), 1fr)); gap: 1rem; }
  .shots figure { margin: 0; }
  .shots img { width: 100%; height: auto; border: 1px solid var(--sp-border, #ddd); border-radius: 4px; }
  .shots figcaption { font-size: 0.85rem; color: var(--sp-muted, #666); margin-top: 0.25rem; }
</style>`;

// Appends one line per new blocker to <dir>/inbox/<owner>.log, or inbox/lead.log when the owner is not running.
// Owners and the lead tail their file with a background Monitor, so a line wakes them.
// Runs one tick, then sleeps FAST_MS while the board changes, SLOW_MS after QUIET_TICKS unchanged ticks, and until the
// GraphQL reset after a rate-limit error. An edit to state.json ends any sleep early.
function watch(dir) {
  let lastSig = null;
  let quiet = 0;
  let limited = 0;
  let idleTicks = 0;
  const log = (msg) => console.error(`${new Date().toISOString()} ${msg}`);
  const stateMtime = () => { try { return statSync(join(dir, 'state.json')).mtimeMs; } catch { return 0; } };
  let staleDue = Infinity;
  const tick = () => {
    let delay = FAST_MS;
    try {
      const { view } = build(dir, { publish: true });
      staleDue = notify(dir, view);
      const prs = [...view.inProgress, ...view.awaiting, ...view.autoMerging];
      try { rebaseConflicting(dir, { prs }); } catch (e) { log(`rebase failed: ${e.message.split('\n')[0]}`); }
      const sig = JSON.stringify(prs.map((p) => [p.key, p.state, p.head, p.actions, p.waits, p.ownerLive]).sort());
      quiet = sig === lastSig ? quiet + 1 : 0;
      lastSig = sig;
      delay = quiet >= QUIET_TICKS ? SLOW_MS : FAST_MS;
      limited = 0;
      idleTicks = noWork(dir, view) ? idleTicks + 1 : 0;
      const live = view.state.units.filter((u) => !['merged', 'dropped'].includes(u.status));
      if (view.state.closed || (live.length && live.every((u) => u.status === 'paused'))) {
        log('stopped: the project is closed or every open unit is paused');
        process.exit(0);
      }
      if (idleTicks >= IDLE_TICKS) {
        const note = `Paused ${pt(new Date().toISOString())}: no worker is running, no PR needs action or has checks running, and the lead is idle. The tracker resumes when the lead is next active.`;
        try { build(dir, { publish: true, note }); } catch (e) { log(`pause publish failed: ${e.message.split('\n')[0]}`); }
        log('paused: no work in progress');
        process.exit(0);
      }
    } catch (e) {
      if (isRateLimited(e)) {
        limited++;
        delay = rateLimitWait(limited);
        log(`GitHub rate limit hit, sleeping ${Math.round(delay / 60000)} min`);
      } else {
        log(`build failed: ${e.message.split('\n')[0]}`);
      }
    }
    const repos = leadRepos(dir);
    const own = leadPrs(dir);
    const tickedAt = Date.now();
    let pending = false;
    const forwarded = forwardedRepos();
    const evented = limited === 0 && repos.size && forwarded && [...repos].every((r) => forwarded.has(r));
    // Wake when a red PR's STALE deadline passes, so the warning doesn't wait for the next event or safety rebuild.
    const due = Math.min(Date.now() + (evented ? EVENT_SAFETY_MS : delay), Math.max(staleDue + 5000, Date.now() + FAST_MS));
    const since = stateMtime();
    let offset = eventsSize();
    const wait = () => {
      const size = eventsSize();
      const events = size !== offset ? readEvents(offset, size) : [];
      offset = size;
      try { routeEvents(dir, events); } catch (e) { log(`event routing failed: ${e.message.split('\n')[0]}`); }
      pending ||= events === null || events.some((e) => WAKE_KINDS.has(e.kind) && own.has(`${e.repo}#${e.pr}`));
      const event = evented && pending && Date.now() - tickedAt >= EVENT_MIN_GAP_MS;
      if (Date.now() >= due || stateMtime() !== since || event) { tick(); } else { setTimeout(wait, Math.min(WAKE_CHECK_MS, due - Date.now())); }
    };
    setTimeout(wait, Math.min(WAKE_CHECK_MS, delay));
  };
  tick();
}

function leadRepos(dir) {
  const s = readJson(join(dir, 'state.json'), {});
  return new Set([s.repo, ...(s.units ?? []).map((u) => u.repo)].filter((r) => typeof r === 'string' && r.includes('/')));
}

function leadPrs(dir) {
  const s = readJson(join(dir, 'state.json'), {});
  return new Set((s.units ?? []).filter((u) => u.pr && !['merged', 'dropped'].includes(u.status)).map((u) => `${unitRepo(s, u)}#${u.pr}`));
}

const eventsSize = () => { try { return statSync(EVENTS).size; } catch { return 0; } };

// The events appended between from and to, or null when the log rotated.
function readEvents(from, to) {
  if (to < from) { return null; }
  const buf = Buffer.alloc(to - from);
  const fd = openSync(EVENTS, 'r');
  try { readSync(fd, buf, 0, buf.length, from); } finally { closeSync(fd); }
  return buf.toString('utf8').split('\n').flatMap((line) => { try { return [JSON.parse(line)]; } catch { return []; } });
}

let me;
const selfLogin = () => {
  if (me === undefined) { try { me = execFileSync('gh', ['api', 'user', '--jq', '.login'], { encoding: 'utf8' }).trim(); } catch { me = null; } }
  return me;
};

// Sends each review and failed check on a unit's PR to its owner, or to the lead when the owner isn't running, straight
// from the event log. It needs no GitHub call, so feedback still reaches someone while PR state is rate-limited.
// Reviews by this account are skipped: workers post their thread replies with it.
export function routeEvents(dir, events) {
  if (!events?.length) { return; }
  const state = readJson(join(dir, 'state.json'), {});
  const units = new Map((state.units ?? []).filter((u) => u.pr && !['merged', 'dropped'].includes(u.status))
    .map((u) => [`${unitRepo(state, u)}#${u.pr}`, u]));
  const lines = [];
  for (const e of events) {
    const unit = units.get(`${e.repo}#${e.pr}`);
    if (!unit) { continue; }
    const label = prLabel(state, e.repo, e.pr);
    const url = `https://github.com/${e.repo}/pull/${e.pr}`;
    if (e.kind === 'pull_request_review' && e.action === 'submitted' && e.actor !== selfLogin()) {
      const said = (e.body ?? '').replace(/<!--[\s\S]*?-->/g, '').replace(/\s+/g, ' ').trim().slice(0, 200);
      lines.push([unit, `REVIEW ${label} ${url} ${e.actor} reviewed ${(e.head ?? '').slice(0, 8)} (${e.state}): ${said || 'inline comments only'}. Fix or disprove every finding, inline ones included, even under an APPROVE.`]);
    } else if (e.kind === 'check_suite' && e.action === 'completed' && ['failure', 'timed_out'].includes(e.conclusion)) {
      lines.push([unit, `CHECK ${label} ${url} ${e.app ?? 'a check suite'} ${e.conclusion} on ${(e.head ?? '').slice(0, 8)}. Read the failed run and fix it.`]);
    }
  }
  if (!lines.length) { return; }
  const live = liveOwners(dir);
  const inbox = join(dir, 'inbox');
  mkdirSync(inbox, { recursive: true });
  const at = new Date().toISOString();
  for (const [unit, line] of lines) {
    const owned = unit.owner && live.has(unit.owner);
    appendFileSync(join(inbox, 'lead.log'), `${at} ${owned ? forOwner(unit.owner, line) : `${line} (owner ${unit.owner ?? 'none'} is not running)`}\n`);
  }
}

// No work: nothing a worker or a pending check could change, and a lead that hasn't acted for LEAD_IDLE_MS. A red PR
// without an owner keeps the watcher going, since its ORPHAN and STALE lines are what get it fixed.
export function noWork(dir, view) {
  if (view.inProgress.some((p) => !p.paused) || view.autoMerging.length || view.awaiting.some((p) => p.state !== 'green')) { return false; }
  if (liveOwners(dir).size) { return false; }
  const { transcript_path: path } = readJson(join(dir, 'session.json'), {});
  try { return Date.now() - statSync(path).mtimeMs >= LEAD_IDLE_MS; } catch { return true; }
}

// The REST rate_limit endpoint doesn't count against any budget. It reports only this token's GraphQL points, while
// GitHub can refuse on a budget shared by every token of the user. When this token still has points, the reset it
// reports says nothing about the shared one, so back off in steps instead.
function rateLimitWait(attempt) {
  const backoff = Math.min(SLOW_MS * 2 ** (attempt - 1), 30 * 60 * 1000);
  try {
    const { remaining, reset } = JSON.parse(execFileSync('gh', ['api', 'rate_limit', '--jq', '.resources.graphql'], { encoding: 'utf8' }));
    return remaining > 0 ? backoff : Math.min(Math.max(reset * 1000 - Date.now() + 30 * 1000, FAST_MS), 60 * 60 * 1000);
  } catch {
    return backoff;
  }
}

// Every line goes to the lead's inbox, which is the only one watched. A line for a PR's owner names it, and the lead
// forwards it to that owner with SendMessage, which wakes an idle worker.
const forOwner = (owner, line) => `FOR ${owner}: ${line}`;

export function notify(dir, view) {
  let staleDue = Infinity;
  const statePath = join(dir, 'notify-state.json');
  const prev = readJson(statePath, {});
  const next = {};
  const inbox = join(dir, 'inbox');
  mkdirSync(inbox, { recursive: true });
  const at = new Date().toISOString();
  const send = (who, line) => appendFileSync(join(inbox, 'lead.log'), `${at} ${who === 'lead' ? line : forOwner(who, line)}\n`);
  for (const p of [...view.inProgress, ...view.awaiting, ...view.autoMerging]) {
    if (p.paused) { continue; }
    const sig = p.state === 'red' ? `${p.head} ${[...p.actions].sort().join(' | ')}` : p.state;
    next[p.key] = sig;
    if (p.state === 'red') {
      // One line per new blocker is not enough: a routed blocker can still sit unworked, so a red head that
      // hasn't moved escalates to the lead until it does.
      const limit = p.actions.some((a) => a.startsWith('conflicts with')) ? STALE_CONFLICT_MS : STALE_MS;
      const [head, since, warned, count] = (prev[`red:${p.key}`] ?? '').split(' ');
      // A failed check has been sitting since the head was pushed, which can be long before this watcher first saw it.
      const failed = p.actions.some((a) => /^(tests|static checks) failed/.test(a));
      const seen = head === p.head ? Number(since) : Date.parse(at);
      const start = failed && p.pushedAt ? Math.min(seen, Date.parse(p.pushedAt)) : seen;
      const lastWarn = head === p.head ? Number(warned || 0) : 0;
      let warnings = head === p.head ? Number(count || 0) : 0;
      const now = Date.parse(at);
      let warnedAt = lastWarn;
      if (warnings < STALE_MAX && now - start >= limit && now - (lastWarn || start) >= limit) {
        warnings++;
        const mins = Math.round((now - start) / 60000);
        const last = warnings === STALE_MAX ? ' This is the last STALE line for this head: if a worker is on it and still not pushing, find what it is blocked on (a signer, a permission, a decision) and clear that.' : '';
        send('lead', `STALE ${p.label} ${p.url} has been red for ${mins} min with no new push (owner ${p.owner ?? 'none'}): ${p.actions.join('; ')}. Messages are not reaching a fix. Spawn a dedicated pr-worker for this PR alone now, and stop the old owner from touching its branch.${last}`);
        warnedAt = now;
      }
      if (warnings < STALE_MAX) { staleDue = Math.min(staleDue, Math.max(start, warnedAt || start) + limit); }
      next[`red:${p.key}`] = `${p.head} ${start} ${warnedAt} ${warnings}`;
    }
    if ((p.reviewRounds ?? 0) >= ROUNDS_LIMIT) {
      next[`rounds:${p.key}`] = String(p.reviewRounds);
      if (prev[`rounds:${p.key}`] !== next[`rounds:${p.key}`]) {
        const line = `ROUNDS ${p.label} ${p.url} has had ${p.reviewRounds} review rounds with findings. Stop fixing findings one at a time. Prove each one real or decline it with evidence, find what they have in common, and change the design so that cause is gone. Write the analysis to ${join(dir, 'rounds', `${p.number}-${p.reviewRounds}.md`)} before requesting another review. A hook refuses the request until it exists.`;
        const lead = 'Lead: read the analysis when it lands. If the cause is the unit\'s design, re-brief the owner rather than routing more findings.';
        send(p.owner && p.ownerLive ? p.owner : 'lead', `${line} (owner ${p.owner ?? 'none'}) ${lead}`);
      }
    }
    if (prev[p.key] === sig) { continue; }
    if (p.state === 'red') {
      const line = `${p.label} ${p.url} is red: ${p.actions.join('; ')}`;
      if (p.owner && p.ownerLive) { send(p.owner, line); } else { send('lead', `ORPHAN ${line} (owner ${p.owner ?? 'none'} is not running)`); }
    } else if ((p.state === 'yellow' || p.state === 'green') && prev[p.key] !== undefined && prev[`ready:${p.key}`] !== p.head) {
      // Once per head: a review or check re-running flips a ready PR to waiting and back without anything new to review.
      send('lead', `READY ${p.label} ${p.url} is ${p.state}`);
    }
    if (p.state === 'yellow' || p.state === 'green' || prev[`ready:${p.key}`] === p.head) { next[`ready:${p.key}`] = p.head; }
  }
  const redByOwner = {};
  for (const p of view.inProgress) {
    if (p.state === 'red' && p.owner && !p.paused) { (redByOwner[p.owner] ??= []).push(p.key); }
  }
  for (const [owner, keys] of Object.entries(redByOwner)) {
    const key = `overloaded:${owner}`;
    next[key] = keys.sort().join(',');
    if (keys.length > 1 && prev[key] !== next[key]) {
      send('lead', `OVERLOADED ${owner} owns ${keys.length} red PRs (${keys.map(labelOfKey).join(', ')}) and works them one at a time. Spawn a separate pr-worker for each extra PR now.`);
    }
  }
  const { state } = view;
  for (const key of Object.keys(prev)) {
    if (/^(overloaded|red|rounds|ready):/.test(key) || next[key] !== undefined) { continue; }
    const unit = state.units.find((u) => u.pr && prKey(state, unitRepo(state, u), u.pr) === key);
    if (HOLD.includes(unit?.status)) { continue; }
    const line = `CLOSED ${labelOfKey(key)} is merged or closed. Stop all work on it, and never report it as ready.`;
    send(unit?.owner ?? 'lead', line);
    if (unit && !['merged', 'dropped', 'closed'].includes(unit.status)) {
      send('lead', `REOPEN ${unit.id}: ${labelOfKey(key)} merged or closed while the unit is still ${unit.status ?? 'open'}. If it merged, set the unit merged. If nobody meant to close it (GitHub closes a PR whose head equals its base), restore its branch and reopen it with gh pr reopen. Otherwise set the unit dropped.`);
    }
    try { const cleaned = cleanupUnit(view.state, unit); if (cleaned) { send('lead', cleaned); } } catch { /* cleanup never stops the watcher */ }
    if (unit?.owner) {
      const stillOwns = view.state.units.some((u) => u.owner === unit.owner && u !== unit && !['merged', 'dropped', ...HOLD].includes(u.status));
      if (!stillOwns) { send('lead', `SHUTDOWN ${unit.owner} has no open PRs left. Stop it with TaskStop, or send SendMessage with message {"type": "shutdown_request", "reason": "<why>"}.`); }
    }
  }
  writeFileSync(statePath, JSON.stringify(next));
  return staleDue;
}

// The lead edits state.json too, so re-read it right before adding the new page's id.
function recordPage(dir, res) {
  const page = res.page ?? res;
  const id = page.id ?? page.pageId;
  if (!id) { throw new Error(`superset pages publish returned no page id: ${JSON.stringify(res).slice(0, 200)}`); }
  const path = join(dir, 'state.json');
  const state = JSON.parse(readFileSync(path, 'utf8'));
  state.pageId = id;
  state.pageUrl = page.url ?? res.url ?? state.pageUrl;
  writeFileSync(`${path}.tmp`, JSON.stringify(state, null, 2));
  renameSync(`${path}.tmp`, path);
}

// Embeds each open unit's `screenshots` ([{path, caption}], paths relative to the lead dir) as data URIs.
function renderScreenshots(dir, state) {
  const units = state.units.filter((u) => u.screenshots?.length && u.status !== 'merged' && u.status !== 'dropped');
  if (!units.length) { return ''; }
  const figs = (u) => u.screenshots.map((s) => {
    const file = resolve(dir, s.path);
    if (!existsSync(file)) { return `<p class="warn">Missing screenshot: ${esc(s.path)}</p>`; }
    const type = /\.jpe?g$/i.test(file) ? 'jpeg' : /\.gif$/i.test(file) ? 'gif' : /\.webp$/i.test(file) ? 'webp' : 'png';
    return `<figure><img src="data:image/${type};base64,${readFileSync(file).toString('base64')}" alt="${esc(s.caption ?? '')}"><figcaption>${esc(s.caption ?? '')}</figcaption></figure>`;
  }).join('');
  return `<h2>Screenshots</h2>${units.map((u) => `<h3>${u.pr ? `<a href="https://github.com/${esc(unitRepo(state, u))}/pull/${u.pr}">${esc(prLabel(state, unitRepo(state, u), u.pr))}</a> ` : ''}${esc(u.title ?? u.id)}</h3><div class="shots">${figs(u)}</div>`).join('')}`;
}

function build(dir, { publish, note = '' }) {
  const view = collect(dir);
  const body = render(view, readJson(join(dir, 'questions.json'), []), note, readJson(join(dir, 'asks.json'), []), readJson(join(dir, 'decisions.json'), [])) + renderScreenshots(dir, view.state);
  const hash = createHash('sha256').update(body).digest('hex');
  const outDir = join(dir, 'tracker');
  mkdirSync(outDir, { recursive: true });
  const statePath = join(outDir, 'published.json');
  const prev = readJson(statePath, {});
  const out = join(outDir, 'index.html');
  writeFileSync(out, `<!doctype html><html lang="en"><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width, initial-scale=1" /><title>${esc(view.state.title)}</title>${STYLE}</head><body class="auto"><main><p class="lede"><small>Built ${pt(new Date().toISOString())} from live GitHub state.</small></p>${body}</main></body></html>`);
  // A failed publish leaves the local page current and retries at most every PUBLISH_RETRY_MS, so a missing CLI or an
  // expired login neither stops the watcher nor fills its log. The lead hears about the first failure in a row, since
  // the page the owner opens goes stale until someone publishes it another way.
  const PUBLISH_RETRY_MS = 5 * 60 * 1000;
  if (publish && option('tracker_publisher') === 'superset' && prev.hash !== hash && !(prev.failedAt && Date.now() - prev.failedAt < PUBLISH_RETRY_MS)) {
    const label = `${view.awaiting.length} awaiting, ${view.inProgress.length} in progress`;
    const target = view.state.pageId ? ['--page', view.state.pageId] : ['--visibility', 'org', '--no-watch'];
    try {
      const res = JSON.parse(execFileSync('superset', ['pages', 'publish', out, ...target, '--label', label, '--title', view.state.title ?? basename(dir), '--json'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }));
      if (!view.state.pageId) { recordPage(dir, res); }
      writeFileSync(statePath, JSON.stringify({ hash }));
    } catch (e) {
      const why = e.code === 'ENOENT' ? 'the superset CLI is not on PATH' : (e.stderr?.toString() || e.message).split('\n')[0];
      console.error(`${new Date().toISOString()} publish failed (${why}); the page stays at ${out}. Retrying in 30 min.`);
      writeFileSync(statePath, JSON.stringify({ ...prev, failedAt: Date.now(), error: why }));
      if (!prev.failedAt) {
        mkdirSync(join(dir, 'inbox'), { recursive: true });
        const page = view.state.pageId ? ` to page ${view.state.pageId}` : '';
        appendFileSync(join(dir, 'inbox', 'lead.log'), `${new Date().toISOString()} PUBLISH the tracker page failed to publish (${why}), so the page the owner opens is stale. Publish ${out}${page} with the superset MCP pages_publish tool now. The watcher retries every 5 minutes.\n`);
      }
    }
  }
  return { view, out };
}

const args = process.argv.slice(2);
const dir = resolve(args.find((a) => !a.startsWith('--')) ?? '.');
if (import.meta.url !== `file://${process.argv[1]}`) {
  // Imported as a module: run nothing.
} else if (args.includes('--json')) {
  const v = collect(dir);
  const brief = (p) => ({ repo: p.repo, number: p.number, label: p.label, url: p.url, state: p.state, draft: p.draft, paused: p.paused, autoMerge: Boolean(p.autoMerge), owner: p.owner, ownerLive: p.ownerLive, actions: p.actions, waits: p.waits, stack: p.stack ?? null, base: p.base, buildsOn: p.parentLabel ?? null, builtOnBy: p.childLabels ?? [] });
  console.log(JSON.stringify({ awaiting: v.awaiting.map(brief), autoMerging: v.autoMerging.map(brief), inProgress: v.inProgress.map(brief), orphans: v.orphans.map(brief), stacks: v.stacks, notStarted: v.notStarted.map((u) => u.id), questions: readJson(join(dir, 'questions.json'), []).filter((q) => q.status === 'open' || q.status === 'pending'), asks: readJson(join(dir, 'asks.json'), []).filter((a) => a.status === 'open') }, null, 2));
} else if (args.includes('--watch')) {
  watch(dir);
} else {
  console.log(build(dir, { publish: args.includes('--publish') }).out);
}
