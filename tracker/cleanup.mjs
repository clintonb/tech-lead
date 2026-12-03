#!/usr/bin/env node
// Usage: node cleanup.mjs <lead-dir>
// Removes the local worktree and branch of every unit whose PR merged or closed, or that was dropped. The watcher calls
// cleanupUnit for each PR as it closes. A worktree with uncommitted changes stays, and so does a Paradev workspace,
// which only Paradev can delete without leaving a broken workspace behind.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { checkoutFor } from './rebase.mjs';
import { unitRepo } from './pr-state.mjs';

// Paths of this machine's Paradev workspaces, or null when the CLI can't say. Only these need Paradev to delete them:
// workers also make plain worktrees under ~/.paradev/worktrees.
let workspaces;
function paradevWorkspaces() {
  if (workspaces === undefined) {
    try {
      const list = JSON.parse(execFileSync('paradev', ['workspaces', 'list', '--local', '--json'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 30000 }));
      workspaces = new Set(list.map((w) => w.worktreePath).filter(Boolean));
    } catch { workspaces = null; }
  }
  return workspaces;
}

const git = (dir, ...args) => execFileSync('git', ['-C', dir, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();

// One line for the lead about what happened to the unit's worktree, or null when it has none.
export function cleanupUnit(state, unit) {
  if (!unit?.branch) { return null; }
  const repo = checkoutFor(state, unitRepo(state, unit));
  if (!repo) { return null; }
  let list;
  try { list = git(repo, 'worktree', 'list', '--porcelain'); } catch { return null; }
  const entry = list.split('\n\n').map((b) => Object.fromEntries(b.split('\n').map((l) => [l.split(' ')[0], l.slice(l.indexOf(' ') + 1)])))
    .find((w) => w.branch === `refs/heads/${unit.branch}`);
  if (!entry || entry.worktree === repo) { return null; }
  const path = entry.worktree;
  const known = paradevWorkspaces();
  if (known ? known.has(path) : path.includes('/.paradev/worktrees/')) {
    return `CLEANUP ${unit.id}: ${path} is a Paradev workspace. Delete it with the superset workspaces_delete tool.`;
  }
  try {
    if (git(path, 'status', '--porcelain')) { return `CLEANUP ${unit.id}: ${path} has uncommitted changes, so it stays. Commit or discard them, then remove it.`; }
    git(repo, 'worktree', 'remove', path);
    try { git(repo, 'branch', '-D', unit.branch); } catch { /* the branch can be checked out elsewhere */ }
    return `CLEANED ${unit.id}: removed ${path} and its local branch.`;
  } catch (e) {
    return `CLEANUP ${unit.id}: couldn't remove ${path} (${String(e.stderr || e.message).split('\n')[0]}).`;
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const dir = process.argv[2];
  const state = JSON.parse(readFileSync(join(dir, 'state.json'), 'utf8'));
  for (const unit of state.units.filter((u) => ['merged', 'dropped', 'closed'].includes(u.status))) {
    const line = cleanupUnit(state, unit);
    if (line) { console.log(line); }
  }
}
