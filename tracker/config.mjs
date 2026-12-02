// Settings shared with the Python hooks (hooks/lead_lib.py). The watcher inherits CLAUDE_PLUGIN_OPTION_* from the hook
// that started it. A command run through the Bash tool doesn't, so fall back to the copy SessionStart writes.
import { existsSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// Same place as lead_lib.HOME, whichever CLAUDE_CONFIG_DIR the session runs under.
export const HOME = (process.env.TECH_LEAD_HOME ?? join(homedir(), '.claude')).replace(/^~(?=\/|$)/, homedir());
export const DATA = join(HOME, 'tech-lead');

const DEFAULTS = {
  owner_name: 'the owner',
  review_bot: '',
  review_request: '',
  tracker_publisher: 'none',
  repos_dir: '~/workspace',
};

const readJson = (p) => {
  try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return {}; }
};
const saved = readJson(join(DATA, 'config.json'));

export function option(key) {
  let env = process.env[`CLAUDE_PLUGIN_OPTION_${key.toUpperCase()}`];
  if (env?.includes('${user_config.')) { env = undefined; }
  return env ?? saved[key] ?? DEFAULTS[key];
}

// Keep equal to lead_lib.review_request: a request that doesn't mention the bot gets the mention.
export function reviewRequest() {
  const bot = option('review_bot').trim();
  const req = option('review_request').trim();
  return bot && !req.includes('@') ? `@${bot} ${req || 'review'}` : req;
}

export const ownerName = () => option('owner_name') || DEFAULTS.owner_name;
export const expandHome = (p) => p.replace(/^~(?=\/|$)/, homedir());

// CI check names belong to the user's repos, so their copy replaces the plugin's empty default outright.
const personal = join(DATA, 'checks.json');
const CHECKS = readJson(existsSync(personal) ? personal : join(dirname(fileURLToPath(import.meta.url)), 'checks.json'));
// A repo's entry overrides the default entry key by key, so it names only what differs.
export const checksFor = (repo) => ({ ignore: [], test: [], ...CHECKS.default, ...CHECKS[repo] });
