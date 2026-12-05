import datetime
import glob
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
TRACKER = ROOT / "tracker"
CONFIG_HOME = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude")
# Leads, personal files, saved settings and pass records stay in one place whichever CLAUDE_CONFIG_DIR a session runs
# under. A lead resumed under another config dir otherwise gets a second, empty lead dir and lost settings.
HOME = pathlib.Path(os.environ.get("TECH_LEAD_HOME") or pathlib.Path.home() / ".claude").expanduser()
DATA = HOME / "tech-lead"
STATE = DATA / "state"
LEADS = HOME / "leads"
PLUGIN = "tech-lead"
LEAD_AGENT = "tech-lead"
WORKER_AGENT = "pr-worker"

# userConfig keys from plugin.json with their defaults. Hooks get CLAUDE_PLUGIN_OPTION_<KEY>. Scripts run through the
# Bash tool don't, so SessionStart copies the values to DATA/config.json for them.
OPTIONS = {
    "owner_name": "the owner",
    "review_bot": "",
    "review_request": "",
    "tracker_publisher": "none",
    "push_gate": "lead",
    "prose_gate": "lead",
    "heavy_gate": "all",
    "repos_dir": "~/workspace",
    "memory_dir": "",
    "lab_cli": "",
    "cleanup_skill": "pstack:deslop",
    "deep_review_skill": "pstack:thermos",
}


def _saved():
    try:
        return json.loads((DATA / "config.json").read_text())
    except (OSError, ValueError):
        return {}


def _env(key):
    v = os.environ.get(f"CLAUDE_PLUGIN_OPTION_{key.upper()}")
    # An unconfigured plugin can pass the placeholder itself through.
    return None if v is None or "${user_config." in v else v


def _live(key):
    """The option as settings.json has it now. A session's environment holds the value from when it started, so a
    changed setting would otherwise wait for every session to restart."""
    path = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude") / "settings.json"
    try:
        configs = json.loads(path.read_text()).get("pluginConfigs", {})
    except (OSError, ValueError):
        return None
    v = next((c.get("options", {}).get(key) for name, c in configs.items() if name.split("@")[0] == PLUGIN), None)
    return None if v is None else str(v)


def option(key):
    live = _live(key)
    if live is not None:
        return live
    env = _env(key)
    if env is not None:
        return env
    return _saved().get(key, OPTIONS[key])


def save_options():
    """Merges this session's settings into DATA/config.json, so a session under a config dir where the plugin was never
    configured still finds them."""
    saved = _saved()
    values = {**saved, **{k: v for k in OPTIONS if (v := _env(k)) is not None}}
    if values == saved:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / "config.json.tmp"
    tmp.write_text(json.dumps(values, indent=1))
    tmp.replace(DATA / "config.json")


def owner():
    return option("owner_name") or OPTIONS["owner_name"]


def configured():
    return bool(option("owner_name").strip()) and option("owner_name") != OPTIONS["owner_name"]


def review_request():
    """The comment that asks the review bot for a review. A request that doesn't mention the bot gets the mention, since a
    bare word like "review" neither reaches the bot nor tells a request apart from any comment containing it."""
    bot, req = option("review_bot").strip(), option("review_request").strip()
    if bot and "@" not in req:
        return f"@{bot} {req or 'review'}"
    return req


def settings_text():
    bot = option("review_bot").strip()
    return (f"Owner: {owner()}. Review bot: {bot or 'none'}. Review request comment: "
            f"{('`' + review_request() + '`') if review_request() else 'none'}. Cleanup skill: {option('cleanup_skill').strip() or 'none'}. "
            f"Deep review skill: {option('deep_review_skill').strip() or 'none'}.")


def node():
    """A node binary that runs. A shell-function wrapper such as nvm's leaves a bare `node` on PATH that fails outside an
    interactive shell."""
    nvm = sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/v*/bin/node")),
                 key=lambda p: [int(x) for x in re.findall(r"\d+", p.split("/versions/node/")[1])[:3]])
    for c in [os.environ.get("TECH_LEAD_NODE"), shutil.which("node"), *reversed(nvm), "/opt/homebrew/bin/node", "/usr/local/bin/node"]:
        if not c or not os.access(c, os.X_OK):
            continue
        try:
            if subprocess.run([c, "-e", "0"], capture_output=True, timeout=10).returncode == 0:
                return c
        except (OSError, subprocess.SubprocessError):
            continue
    return "node"


HOLD = ("paused", "blocked")
DONE = ("merged", "dropped")


def closed(state):
    """A project the owner closed, or one whose open units are all paused: no gate, watcher or resume keeps its lead or
    workers going, so a paused project spends no tokens."""
    if (state or {}).get("closed"):
        return True
    live = [u for u in (state or {}).get("units", []) if u.get("status") not in DONE]
    return bool(live) and all(u.get("status") == "paused" for u in live)


def memory_dir():
    m = option("memory_dir").strip()
    return pathlib.Path(m).expanduser() if m else None


def memory_dirs():
    """Where a lead may write memories: the memory_dir setting, and Claude Code's own per-project memory dirs."""
    dirs = [str(memory_dir().resolve())] if memory_dir() else []
    for home in {CONFIG_HOME, HOME}:
        dirs += [p for p in glob.glob(str(home / "projects" / "*" / "memory"))]
    return dirs


def bare(kind):
    """Agent type without the plugin prefix: `tech-lead:pr-worker` and `pr-worker` are the same role."""
    return kind.split(":", 1)[1] if kind and kind.startswith(PLUGIN + ":") else kind


BRIEF_UNIT = re.compile(r"^UNIT:\s*(\S+)\s*$", re.M)
BRIEF_LEAD_DIR = re.compile(r"^LEAD_DIR:\s*(\S+)\s*$", re.M)


def read_input():
    import sys
    return json.load(sys.stdin)


SESSIONS = LEADS / ".sessions"


def session_project(payload):
    """The project `/lead` recorded for this main session, or None."""
    sid = (payload or {}).get("session_id")
    p = SESSIONS / sid if sid else None
    return (p.read_text().strip() or None) if p and p.is_file() else None


def spawned_type(payload):
    """The agent type a subagent was spawned as, from its meta file. A named teammate's hook payload can carry its name
    as agent_type (`nrs-connect`), which hides that it is a pr-worker."""
    aid, main = (payload or {}).get("agent_id"), (payload or {}).get("transcript_path")
    if not aid or not main:
        return None
    try:
        meta = json.loads((pathlib.Path(main).with_suffix("") / "subagents" / f"agent-{aid}.meta.json").read_text())
    except (OSError, ValueError):
        return None
    return bare(meta.get("customAgentType") or meta.get("spawnedAgentType") or meta.get("agentType"))


def stopping_agent_type(payload):
    """The type the stopping subagent was spawned as, from the meta file beside its own transcript. A subagent a teammate
    spawns can stop with the teammate's identity in agent_type, so only this tells a worker's reviewer from the worker."""
    path = (payload or {}).get("agent_transcript_path") or ""
    try:
        meta = json.loads(pathlib.Path(path).with_suffix(".meta.json").read_text())
    except (OSError, ValueError):
        return None
    return bare(meta.get("customAgentType") or meta.get("spawnedAgentType") or meta.get("agentType"))


def role(payload):
    """agent_type for --agent sessions, subagents and teammates; tech-lead for a main session switched with `/lead`."""
    kind = bare((payload or {}).get("agent_type"))
    if kind and kind not in (LEAD_AGENT, WORKER_AGENT):
        kind = spawned_type(payload) or kind
    if kind:
        return kind
    return LEAD_AGENT if session_project(payload) else None


def lead_dir(payload=None):
    env, sid = os.environ.get("LEAD_PROJECT"), (payload or {}).get("session_id")
    # `claude --resume` drops LEAD_PROJECT, so remember it for the session.
    if env and sid and session_project(payload) != env:
        SESSIONS.mkdir(parents=True, exist_ok=True)
        (SESSIONS / sid).write_text(env)
    project = env or session_project(payload) or pathlib.Path((payload or {}).get("cwd") or os.getcwd()).name
    d = LEADS / project
    d.mkdir(parents=True, exist_ok=True)
    return d


def now_local():
    return datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")


def load_state(d):
    p = pathlib.Path(d) / "state.json"
    return json.loads(p.read_text()) if p.exists() else None


def directives(d):
    p = pathlib.Path(d) / "directives.md"
    return p.read_text() if p.exists() else ""


PROD_VERB = re.compile(r"\b(deploy|deployed|apply|backfill|repair|roll ?out|ship it to prod)\w*", re.I)
TRAINER_TEXT = re.compile(r"\b(from|by) the trainer session\b", re.I)


def directive_entries(d):
    """The ledger's entries as (heading, text) pairs, oldest first."""
    parts = re.split(r"(?m)^(### .+)$", directives(d))
    return [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]


def prod_consent(d, unit_id):
    """The owner's directives that plainly order a shared-environment write for a unit: a deploy, apply, backfill or
    repair order that names the unit, its branch, or its PR by number or URL. Text the trainer typed into a lead's
    terminal reaches the ledger too, so it is skipped."""
    unit = next((u for u in (load_state(d) or {}).get("units", []) if u.get("id") == unit_id), {})
    names = [re.escape(unit_id)] + ([re.escape(unit["branch"])] if unit.get("branch") else [])
    if unit.get("pr"):
        names.append(rf"(?:pull/|#)?{unit['pr']}")
    named = re.compile(rf"(?<![\w-])(?:{'|'.join(names)})(?![\w-])")
    found = []
    for heading, text in directive_entries(d):
        if TRAINER_TEXT.search(text):
            continue
        if PROD_VERB.search(text) and named.search(text):
            found.append((heading, text))
    return found


def append_directive(d, text, source=""):
    with open(pathlib.Path(d) / "directives.md", "a") as f:
        f.write(f"\n### {now_local()}{source}\n{text}\n")


def numbered_directives(d):
    """[(n, header, text)] in ledger order, numbered D1, D2, ... for `retire D<n>`."""
    parts = re.split(r"(?m)^### (.*)$", directives(d))
    return [(i + 1, parts[k].strip(), parts[k + 1].strip()) for i, k in enumerate(range(1, len(parts) - 1, 2))]


RETIRE = re.compile(r"\bretire\s+((?:D\d+[\s,]*(?:and\s+)?)+)", re.I)


def retired(entries):
    """{n: retiring n} for each directive the owner retired with a later `retire D<n>` line."""
    out = {}
    for n, _, text in entries:
        for m in RETIRE.finditer(text):
            for r in re.findall(r"D(\d+)", m.group(1), re.I):
                out[int(r)] = n
    return out


PLAN_FEEDBACK = re.compile(r"the user said:\n([\s\S]*?)(?:\n\nNote: The user's next message|$)")


def capture_plan_feedback(d, transcript_path):
    """Appends feedback the owner gave while rejecting a tool call, such as a plan, to the ledger. UserPromptSubmit never
    sees that text: it arrives as a tool_result. Reads only the part of the transcript not read before."""
    if not transcript_path:
        return
    mark = pathlib.Path(d) / ".feedback.offset"
    try:
        size = os.path.getsize(transcript_path)
        seen = int(mark.read_text().split()[1]) if mark.exists() and mark.read_text().split()[0] == transcript_path else 0
    except (OSError, ValueError, IndexError):
        return
    seen = 0 if seen > size else seen
    with open(transcript_path, "rb") as f:
        f.seek(seen)
        chunk = f.read()
    end = chunk.rfind(b"\n") + 1
    for line in chunk[:end].splitlines():
        if b"user-rejected" not in line or b"the user said:" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        for c in (row.get("message") or {}).get("content") or []:
            body = c.get("content") if isinstance(c, dict) and c.get("type") == "tool_result" else None
            body = "\n".join(x.get("text", "") for x in body if isinstance(x, dict)) if isinstance(body, list) else body
            m = PLAN_FEEDBACK.search(body or "")
            if m and m.group(1).strip():
                append_directive(d, m.group(1).strip(), " (feedback on a rejected tool call)")
    mark.write_text(f"{transcript_path} {seen + end}")


def stack_allowed(d, branch, base=None):
    """True when the lead recorded the stack in state.json with stackOn and stackReason on another live unit."""
    return stack_problem(d, branch, base) is None


def stack_problem(d, branch, base=None):
    """Why the lead's recorded stack for `branch` doesn't count, or None when it does."""
    units = (load_state(d) or {}).get("units", [])
    unit = next((u for u in units if u.get("branch") == branch), None)
    if not unit or not unit.get("stackOn") or not (unit.get("stackReason") or "").strip():
        return f"state.json records no stack for `{branch}` (stackOn and stackReason)"
    if base is not None and base != unit["stackOn"]:
        return f"`{branch}` is recorded as stacked on `{unit['stackOn']}`, not `{base}`"
    parent = next((u for u in units if u.get("branch") == unit["stackOn"]), None)
    if not parent:
        return f"`{unit['stackOn']}` isn't the branch of a unit in state.json"
    if parent.get("status") == "dropped":
        return f"`{unit['stackOn']}` belongs to a dropped unit. Move `{branch}` onto the default branch or a live unit"
    return None


TICKET = re.compile(r"(?<![a-z])([a-z]{2,10}-\d+)(?!\d)", re.I)
LIVE = ("open", "blocked", "paused")


def duplicate_of(state, unit):
    """The live unit with an open PR that shares `unit`'s ticket and repo, when `unit` has no PR of its own and the lead
    recorded no `separateReason`. A second unit for one ticket usually means a PR was abandoned and its work redone."""
    m = TICKET.search((unit.get("branch") or "").split("/")[-1])
    if unit.get("pr") or not m or str(unit.get("separateReason") or "").strip():
        return None
    repo = unit.get("repo") or state.get("repo")
    for other in state.get("units", []):
        if other is unit or not other.get("pr") or other.get("status") not in LIVE:
            continue
        o = TICKET.search((other.get("branch") or "").split("/")[-1])
        if o and o.group(1).lower() == m.group(1).lower() and (other.get("repo") or state.get("repo")) == repo:
            return other
    return None


REBASE_ORDER = re.compile(r"\b(re-?base|restack)\w*", re.I)
MERGE_ORDER = re.compile(r"\bmerge\b", re.I)
STACK_LINK = re.compile(r"/stack/(\d+)\b")


def stack_number(repo, pr):
    """The number of the GitHub stack `pr` belongs to, or None."""
    if os.environ.get("TECH_LEAD_TEST_STACK"):
        return int(os.environ["TECH_LEAD_TEST_STACK"])
    owner, name = repo.split("/")
    out = subprocess.run(["gh", "api", "graphql", "-f", "query=query($o:String!,$n:String!,$p:Int!){repository(owner:$o,name:$n){pullRequest(number:$p){stack{number}}}}",
                          "-F", f"o={owner}", "-F", f"n={name}", "-F", f"p={pr}", "-q", ".data.repository.pullRequest.stack.number"],
                         capture_output=True, text=True, timeout=30)
    return int(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip().isdigit() else None


def rewrite_problem(d, branch, pr, base, default, children, conflicting, repo=None, restack=False):
    """Why a history-rewriting push to `branch` is refused, or None. A PR in a stack takes fixes as new commits, since a
    rewrite reruns CI and review on every PR above. It may be rewritten while it conflicts with its base, when the
    owner's own directive orders a rebase of that PR, or to restack it onto the current head of the PR below
    (`restack`): GitHub merges a stack in one go only when each branch contains the head of the one below."""
    stacked = base != default or children
    if not stacked or conflicting or restack:
        return None
    names = [re.escape(branch)] + ([rf"(?:pull/|#)?{pr}"] if pr else [])
    named = re.compile(rf"(?<![\w-])(?:{'|'.join(names)})(?![\w-])")
    entries = numbered_directives(d)
    gone = retired(entries)
    orders = [text for n, _, text in entries if n not in gone and not TRAINER_TEXT.search(text)]
    if any(REBASE_ORDER.search(t) and named.search(t) for t in orders):
        return None
    # GitHub merges a stack only when each PR's branch contains the one below, so an order to merge the stack allows the restack.
    merging = {int(m) for t in orders if MERGE_ORDER.search(t) for m in STACK_LINK.findall(t)}
    if any(MERGE_ORDER.search(t) and named.search(t) for t in orders) or (merging and pr and repo and stack_number(repo, pr) in merging):
        return None
    where = f"stacked on `{base}`" if base != default else f"the base of {', '.join(children)}"
    return (f"`{branch}` is {where}, and this push rewrites its history without moving it onto `{base}`'s head. A rewrite "
            "reruns CI and review on every PR above, so a fix goes up as a new commit on top of "
            f"origin/{branch}. Rewrite a stacked branch only to restack it onto the current head of the PR below "
            f"(`git rebase --onto origin/{base} <old head of {base}>`), or when it conflicts with its base. Never ask "
            f"{owner()} about a rebase")


def recorded_base(d, branch):
    """The branch state.json says `branch` stacks on, or None."""
    unit = next((u for u in (load_state(d) or {}).get("units", []) if u.get("branch") == branch), None)
    return (unit or {}).get("stackOn") or None


def schema_outside_base(d, branch, repo, files):
    """Schema files (checks.json `schemaPaths`) in the diff of a lead unit that isn't a base unit. Schema changes ship
    first, in base units, so the units that use them can branch from the default branch. The lead lets one unit carry
    its own by recording why as the unit's `schemaReason`."""
    units = (load_state(d) or {}).get("units", [])
    unit = next((u for u in units if u.get("branch") == branch), None)
    patterns = repo_config(repo).get("schemaPaths") or []
    if not unit or unit.get("base") or not patterns or str(unit.get("schemaReason") or "").strip():
        return []
    return [f for f in files if any(re.search(p, f) for p in patterns)]


def repo_config(repo):
    """The repo's entry in checks.json over the default entry, key by key, from the user's copy when there is one."""
    personal = DATA / "checks.json"
    try:
        cfg = json.loads((personal if personal.exists() else TRACKER / "checks.json").read_text())
    except (OSError, ValueError):
        return {}
    return {**cfg.get("default", {}), **cfg.get(repo, {})}


def base_unit_strays(d, branch, repo, files):
    """Files a base unit's diff touches outside the repo's `basePaths`. Empty when the unit isn't a base or no paths are set."""
    unit = next((u for u in (load_state(d) or {}).get("units", []) if u.get("branch") == branch), None)
    patterns = repo_config(repo).get("basePaths") or []
    if not unit or not unit.get("base") or not patterns:
        return []
    return [f for f in files if not any(re.search(p, f) for p in patterns)]


def first_user_text(transcript_path):
    try:
        with open(transcript_path) as f:
            for line in f:
                row = json.loads(line)
                if row.get("type") != "user":
                    continue
                c = row["message"]["content"]
                if isinstance(c, list):
                    c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
                return c
    except (OSError, ValueError, KeyError):
        pass
    return ""


def brief_unit(text):
    u, d = BRIEF_UNIT.search(text or ""), BRIEF_LEAD_DIR.search(text or "")
    return (u.group(1) if u else None, d.group(1) if d else None)


def unit_for_branch(d, branch):
    return next((u for u in (load_state(d) or {}).get("units", []) if u.get("branch") == branch and u.get("status") not in DONE), None)


def proof_dir(d):
    return pathlib.Path(d) / "proofs"


def proof_problem(d, unit, sha):
    """Why `sha` can't be pushed or reviewed yet: its unit has a proof command and the commit hasn't passed it. None when fine."""
    if not unit or not unit.get("proof") or not sha or (proof_dir(d) / sha).exists():
        return None
    return (f"{unit['id']} has to work in its real environment before it costs a CI run or a review round, and {sha[:10]} hasn't "
            f"been shown to. Run `{BIN / 'prove.py'} <worktree> {d}`, which runs `{unit['proof']}` on this commit, and fix the code "
            "until it passes. Then push.")


STALL_HOURS = float(os.environ.get("TECH_LEAD_STALL_HOURS", "1"))
REPLAN_FIELDS = ("Goal:", "Next result:", "Path:", "Cut:", "Directives:")


def replan_ok(d):
    p = pathlib.Path(d) / "replan.md"
    return p.exists() and all(f in p.read_text() for f in REPLAN_FIELDS)


def stall(d):
    """When open units have a proof and none has passed, and no replan was written, for STALL_HOURS: the epoch seconds
    progress was last seen. None otherwise. The clock starts the first time it's asked about a project with proofs."""
    state = load_state(d) or {}
    if closed(state) or not any(u.get("proof") and u.get("status") not in (*DONE, *HOLD) for u in state.get("units", [])):
        return None
    clock = pathlib.Path(d) / "goal-clock"
    if not clock.exists():
        clock.write_text(now_local() + "\n")
        return None
    marks = [clock, *proof_dir(d).glob("*")] + ([pathlib.Path(d) / "replan.md"] if replan_ok(d) else [])
    last = max(p.stat().st_mtime for p in marks)
    return last if time.time() - last >= STALL_HOURS * 3600 else None


def stall_text(d, last):
    since = datetime.datetime.fromtimestamp(last)
    recent = []
    for heading, text in directive_entries(d):
        m = re.match(r"### (\d{4}-\d\d-\d\d \d\d:\d\d)", heading)
        if m and datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M") >= since:
            recent.append(f"{heading}\n{text}")
    hours = (time.time() - last) / 3600
    return (
        f"STALLED: {hours:.1f} hours without a passing proof. Nothing pushed, reviewed or fixed in that time has moved the goal. "
        f"Stop starting work. Write {d}/replan.md with these lines, then carry it out:\n"
        "- Goal: the owner's goal in their words.\n"
        "- Next result: the first proof that can pass, and the fewest steps to it. Anything a run does before the behavior "
        "it scores (setup, imports, restarts, UI) is the first suspect.\n"
        "- Path: each step, its owner, and how long it takes.\n"
        "- Cut: every unit, PR, review round and side fix not on that path, dropped or paused.\n"
        "- Directives: each owner directive below, and the step that follows it. A directive the runs don't follow yet is the bug.\n"
        "New workers are refused until replan.md has all five. Tell the owner the plan in five lines and keep going.\n\n"
        + ("Directives since progress was last seen:\n" + "\n\n".join(recent) if recent else "No directives since progress was last seen.")
    )


def find_unit(state, unit_id):
    return next((u for u in (state or {}).get("units", []) if u.get("id") == unit_id), None)


def pr_state(repo, ref):
    if os.environ.get("TECH_LEAD_TEST_PR_STATE"):
        return json.loads(os.environ["TECH_LEAD_TEST_PR_STATE"])
    out = subprocess.run(
        [node(), str(TRACKER / "pr-state.mjs"), "--repo", repo, str(ref)],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(out.stderr.strip() or "pr-state.mjs printed nothing")
    return json.loads(out.stdout.strip().splitlines()[0])


PR_TEXT_QUERY = ("query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){title body lastEditedAt "
                 "timelineItems(itemTypes:[RENAMED_TITLE_EVENT],last:1){nodes{... on RenamedTitleEvent{createdAt}}}}}}")


def pr_text(repo, number):
    """The PR's title and body, and when either last changed after it was opened (None if never)."""
    if os.environ.get("TECH_LEAD_TEST_PR_TEXT"):
        return json.loads(os.environ["TECH_LEAD_TEST_PR_TEXT"])
    owner_, name = repo.split("/", 1)
    out = subprocess.run(["gh", "api", "graphql", "-f", f"query={PR_TEXT_QUERY}", "-f", f"o={owner_}", "-f", f"r={name}", "-F", f"n={number}"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "gh api graphql failed")
    pr = json.loads(out.stdout)["data"]["repository"]["pullRequest"]
    times = [t for t in [pr["lastEditedAt"], *(n.get("createdAt") for n in pr["timelineItems"]["nodes"])] if t]
    return {"title": pr["title"], "body": pr["body"], "edited": max(times) if times else None}


SESSION_EDIT_WINDOW = 300


def session_made_edit(d, repo, number, edited):
    """True when the lead or one of its workers ran `gh pr edit <number>` on this repo in the minutes before the PR's text
    last changed, so the change was theirs (made before this gate recorded edits), not the owner's. Searches the lead's
    project transcripts, which hold its earlier sessions and its workers."""
    if not isinstance(edited, str):
        return False
    at = datetime.datetime.fromisoformat(edited.replace("Z", "+00:00")).timestamp()
    try:
        project = pathlib.Path(json.loads((pathlib.Path(d) / "session.json").read_text())["transcript_path"]).parent
    except (OSError, ValueError, KeyError, TypeError):
        return False
    needle = f"pr edit {number}"
    files = [f for f in glob.glob(str(project / "**" / "*.jsonl"), recursive=True) if os.path.getmtime(f) >= at - SESSION_EDIT_WINDOW]
    if not files:
        return False
    files = subprocess.run(["grep", "-lF", needle, *files], capture_output=True, text=True, timeout=60).stdout.split("\n")
    name = repo.split("/")[-1]
    for f in filter(None, files):
        try:
            lines = [l for l in open(f, errors="replace") if needle in l]
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
                when = datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            for c in (entry.get("message") or {}).get("content") or []:
                cmd = ((c.get("input") or {}).get("command") or "") if isinstance(c, dict) and c.get("type") == "tool_use" else ""
                if not re.search(rf"\bgh\s+pr\s+edit\s+{number}\b", cmd):
                    continue
                other_repo = re.search(r"(?:-R|--repo)[=\s]+(\S+)", cmd)
                if other_repo and other_repo.group(1).split("/")[-1] != name:
                    continue
                if at - SESSION_EDIT_WINDOW <= when <= at + 60:
                    return True
    return False


def owner_ordered_edit(d, number, since):
    """True when one of the owner's directives names the PR after its text last changed, so they ordered this edit."""
    edited = datetime.datetime.fromisoformat(since.replace("Z", "+00:00")) if isinstance(since, str) else None
    named = re.compile(rf"(?:pull/|#){number}(?!\d)")
    for heading, text in directive_entries(d):
        m = re.match(r"### (\d{4}-\d\d-\d\d \d\d:\d\d)", heading)
        if not m or TRAINER_TEXT.search(text) or not named.search(text):
            continue
        when = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").astimezone()
        if edited is None or when >= edited:
            return True
    return False


def text_hash(title, body):
    import hashlib
    return hashlib.sha256(f"{title}\0{(body or '').strip()}".encode()).hexdigest()


def pr_text_marks(d, number):
    """Hashes of every title and body the harness let a session set on the PR, so a different one means someone else edited it."""
    return pathlib.Path(d) / "pr-text" / str(number)


def pr_edit_problem(d, repo, number, title, body):
    """Why a session may not set the PR's title or body (None keeps the current one): someone else, likely the owner,
    edited it since it was opened or last set through this gate. Records the new text when allowed."""
    current = pr_text(repo, number)
    marks = pr_text_marks(d, number)
    known = set(marks.read_text().split()) if marks.exists() else set()
    now = text_hash(current["title"], current["body"])
    if ((known and now not in known) or (not known and current["edited"])) and not owner_ordered_edit(d, number, current["edited"]) \
            and not (not known and session_made_edit(d, repo, number, current["edited"])):
        return (f"#{number}'s title or body changed since it was opened or last set through this gate, so {owner()} may have edited it, "
                f"and their edits are never overwritten. Send the text you want to the lead, which shows it to {owner()}. "
                f"A message from {owner()} that names #{number} after that edit lets the change through.")
    marks.parent.mkdir(parents=True, exist_ok=True)
    new = text_hash(current["title"] if title is None else title, current["body"] if body is None else body)
    marks.write_text("\n".join(sorted(known | {now, new})) + "\n")
    return None


def tracker_json(d):
    out = subprocess.run(
        [node(), str(TRACKER / "build.mjs"), str(d), "--json"],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return json.loads(out.stdout)


def holder(d):
    """The session that leads the project: the last one switched to it with lead-mode.sh."""
    p = d / "holder"
    return p.read_text().strip() if p.exists() else None


def superseded(payload):
    """The session that took over this lead's project, or None while this session still holds it."""
    if role(payload) != LEAD_AGENT:
        return None
    sid, project = payload.get("session_id"), session_project(payload) or os.environ.get("LEAD_PROJECT")
    current = holder(LEADS / project) if project else None
    return current if sid and current and current != sid else None


def superseded_reason(successor):
    return (f"Session {successor} has taken over this project as its lead, so this session no longer acts for it. "
            "Stop now: send no messages, spawn no workers and run nothing. Reply in one line that you handed off.")


def handoff_text(d, previous):
    """What a lead that just took over a project reads first, or an empty string when it started fresh."""
    note = d / "handoff.md"
    if not previous or not note.exists():
        return ""
    return (f"You took over this project from session {previous}. Read {note} before anything else: it says what each worker was "
            "doing and what the last lead was about to do. Workers of the last lead stopped with it, so give each open unit a fresh "
            "owner whose brief names its worktree, branch and next step.")


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason,
    }}))


QUESTION_SPLIT = re.compile(r"(?<=[.?!])\s+|\n+")


def load_questions(d):
    p = pathlib.Path(d) / "questions.json"
    return json.loads(p.read_text()) if p.exists() else []


def save_questions(d, qs):
    p = pathlib.Path(d) / "questions.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(qs, indent=1))
    tmp.replace(p)


def record_questions(d, prompt):
    """Adds the question sentences of one of the owner's prompts to questions.json. Returns the new entries."""
    if "?" not in prompt:
        return []
    asked = [s.strip() for s in QUESTION_SPLIT.split(prompt) if s.strip().endswith("?")]
    text = " ".join(asked) if asked else prompt.strip()
    if len(text) > 600:
        text = text[:600] + "..."
    qs = load_questions(d)
    q = {"id": f"q{len(qs) + 1}", "asked": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
         "text": text, "status": "open"}
    qs.append(q)
    save_questions(d, qs)
    return [q]


def load_asks(d):
    p = pathlib.Path(d) / "asks.json"
    return json.loads(p.read_text()) if p.exists() else []


def save_asks(d, asks):
    p = pathlib.Path(d) / "asks.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asks, indent=1))
    tmp.replace(p)


def record_ask(d, text, kind=None):
    """Adds a question the lead asked its owner to asks.json, unless an open one has the same text. Returns the entry."""
    asks = load_asks(d)
    same = next((a for a in asks if a["status"] == "open" and _plain(a["text"]) == _plain(text)), None)
    if same:
        return same
    a = {"id": f"a{len(asks) + 1}", "asked": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
         "text": " ".join(text.split()), "status": "open", **({"kind": kind} if kind else {})}
    asks.append(a)
    save_asks(d, asks)
    return a


def _plain(text):
    return " ".join(re.sub(r"[*_`#>]", "", text).lower().split())


def question_sentences(text):
    """Sentences of a reply that end in a question mark, outside code blocks and block quotes."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    found = []
    for s in QUESTION_SPLIT.split("\n".join(lines)):
        s = re.sub(r"^[\s*_\-\d.)]+", "", s).strip()
        if re.sub(r"[*_`]+$", "", s).endswith("?"):
            found.append(s)
    return found


def unrecorded_questions(d, text):
    """Question sentences in text that no recorded ask contains."""
    recorded = [r for r in (_plain(a["text"]) for a in load_asks(d)) if r]
    return [s for s in question_sentences(text) if not any(_plain(s) in r or r in _plain(s) for r in recorded)]


def default_branch(cwd):
    """The repo's default branch at cwd."""
    try:
        out = subprocess.run([str(BIN / "default-branch.sh"), cwd or "."],
                             capture_output=True, text=True, timeout=20).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        out = ""
    return out or "master"


TEST_RUNNER = re.compile(r"(?:\b(?:pnpm|npx|yarn)\s+(?:exec\s+)?|node_modules/\.bin/)(jest|vitest)\b(?:\s+run\b)?((?:\s+(?![|;&>]|\d?>)\S+)*)")
SPEC_FILE = re.compile(r"\.(spec|test|e2e-spec)\.[cm]?[jt]sx?$")
VALUE_FLAGS = {"-t", "--testNamePattern", "-c", "--config", "--maxWorkers", "-w", "--testTimeout", "--reporters", "--shard", "--outputFile", "--project", "--selectProjects"}
PARALLEL_FLAGS = re.compile(r"(^|\s)(--maxWorkers[=\s]\S+|-w\s*\S+|-i|--runInBand)(\s|$)")
MAX_SPECS = 12


WHOLE_REPO_CHECK = re.compile(
    r"(?:\b(?:pnpm|yarn|npm\s+run)\s+(?:run\s+)?(?:typecheck|lint|check-format|check|format)(?=\s*(?:$|[;&|)>]|2>))"
    r"|\b(?:npx|pnpm|pnpm\s+exec)\s+(?:tsc|vue-tsc)\b|(?:^|[;&|(]\s*)tsc\b"
    r"|\beslint\s+\.(?:\s|$)|\bprettier\b[^;&|]*\*\*/)", re.M)


def whole_repo_check_problem(cmd):
    """Why a worker's typecheck, lint or format run over the whole repo is refused, or None. Each takes every core, and
    a dozen workers running them at once stall the machine. check-head.sh runs them with a machine-wide slot limit."""
    if not WHOLE_REPO_CHECK.search(cmd):
        return None
    return (f"Whole-repo typecheck, lint and format runs take every core, and other workers share this machine. Run "
            f"`{BIN}/check-head.sh <repo>` after you commit: it runs the repo's checks with at most a few running on the machine "
            "at once. To format files, name them: `pnpm format <files>`. ready-push runs the checks before each push anyway.")


def changed_files(repo):
    """Files the branch changed against the default branch, plus uncommitted and untracked ones, relative to the repo root."""
    def git(*a):
        r = subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=20)
        return r.stdout.split("\n") if r.returncode == 0 else []
    base = (git("merge-base", f"origin/{default_branch(repo)}", "HEAD") or [""])[0].strip()
    files = git("diff", "--name-only", base) if base else []
    files += git("ls-files", "--others", "--exclude-standard")
    return {f for f in files if f}


IMPORT_SPEC = re.compile(r"""(?:\bfrom\s+|\bimport\s*\(?\s*|\brequire\s*\(\s*)['"]([^'"]+)['"]""")
SOURCE_EXT = re.compile(r"\.[cm]?[jt]sx?$")


def imports_changed(root, spec, stems):
    """True when the spec, or the source file it's named after, imports one of the changed modules (stems: paths without
    extension, relative to root). One hop only: a subclass's spec covers its changed base class."""
    subject = re.sub(r"\.(spec|test)(?=\.[cm]?[jt]sx?$)", "", spec)
    for f in {spec, subject}:
        try:
            text = (pathlib.Path(root) / f).read_text(errors="replace")
        except OSError:
            continue
        for target in IMPORT_SPEC.findall(text):
            target = SOURCE_EXT.sub("", target)
            if target.startswith("."):
                resolved = os.path.normpath(os.path.join(os.path.dirname(f), target))
                if resolved in stems or f"{resolved}/index" in stems:
                    return True
            else:
                tail = target.split("/", 1)[1] if target.startswith(("@", "~")) and "/" in target else target
                if any(st == tail or st.endswith("/" + tail) for st in stems):
                    return True
    return False


def test_run_problem(cmd, cwd):
    """Why a worker's jest or vitest run is refused, or None. A worker runs only the spec files its change affects, named
    one by one: a spec it changed, or one named after a source file it changed, or one whose subject imports a changed file. A directory, a name prefix or a bare
    `-t` filter runs whole suites, and several workers doing that at once take every core on the machine."""
    m = TEST_RUNNER.search(cmd)
    if not m:
        return None
    cds = re.findall(r"\bcd\s+(\S+)", cmd[:m.start()])
    repo = os.path.expanduser(cds[-1]) if cds else (cwd or ".")
    if not os.path.isabs(repo):
        repo = os.path.join(cwd or ".", repo)
    try:
        tokens = shlex.split(m.group(2))
    except ValueError:
        tokens = m.group(2).split()
    paths, skip = [], False
    for t in tokens:
        if skip:
            skip = False
        elif t.startswith("-"):
            skip = t in VALUE_FLAGS
        else:
            paths.append(t)
    root = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip() or repo
    rel = lambda p: os.path.relpath(os.path.realpath(os.path.join(repo, p)), os.path.realpath(root))
    if not paths:
        return f"`{m.group(1)}` with no spec files runs the whole suite. Name each spec file your change affects."
    bad = [p for p in paths if "$" in p or not SPEC_FILE.search(p) or not os.path.isfile(os.path.join(repo, p))]
    if bad:
        return (f"These aren't spec files: {', '.join(bad)}. A directory, a name prefix or a variable runs every spec that "
                "matches it. Name each spec file by its full path.")
    changed = changed_files(root)
    stems = {re.sub(r"\.[cm]?[jt]sx?$", "", f) for f in changed}
    needed = lambda f: f in changed or ".lab." in f or any(f.startswith(s + ".") for s in stems)
    unneeded = [p for p in paths if not needed(rel(p)) and not imports_changed(root, rel(p), stems)]
    if unneeded:
        return (f"These specs test nothing your branch changed: {', '.join(unneeded)}. Run the specs you changed, the ones "
                "named after the source files you changed, and the ones whose source file imports a file you changed. CI runs the rest.")
    if len(paths) > MAX_SPECS:
        return f"That's {len(paths)} spec files in one run. Run at most {MAX_SPECS}: the ones that cover what you just changed."
    if len(paths) > 1 and not PARALLEL_FLAGS.search(m.group(2)):
        return "Add `--maxWorkers=2` to a run of several spec files, so parallel workers don't take every core."
    return None


def ensure_events():
    """Starts the machine's one event monitor (tracker/events.mjs) unless its status file shows it running."""
    status = DATA / "events" / "status.json"
    try:
        if time.time() - status.stat().st_mtime < 75:
            return False
    except OSError:
        pass
    if subprocess.run(["pgrep", "-f", "tracker/events.mjs"], capture_output=True, text=True).stdout.strip():
        return False
    (DATA / "events").mkdir(parents=True, exist_ok=True)
    log = open(DATA / "events" / "daemon.log", "a")
    subprocess.Popen([node(), str(TRACKER / "events.mjs")], stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    return True


def ensure_watcher(d):
    """Starts the tracker watcher for lead dir d unless one is running. It rebuilds the tracker every minute and publishes it when a publisher is set."""
    if os.environ.get("TECH_LEAD_NO_WATCHER"):
        return False
    d = str(d).rstrip("/")
    if closed(load_state(d)):
        return False
    ensure_events()
    running = subprocess.run(["pgrep", "-f", f"build.mjs {d} --watch"], capture_output=True, text=True).stdout.strip()
    if running:
        return False
    log = open(f"{d}/watcher.log", "a")
    subprocess.Popen([node(), str(TRACKER / "build.mjs"), d, "--watch", "--publish"], stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    return True


def ensure_resumer():
    """Starts the machine's one resume-leads.py watcher unless it's running. It wakes leads that stopped on the usage limit."""
    if os.environ.get("TECH_LEAD_NO_WATCHER"):
        return False
    if subprocess.run(["pgrep", "-f", "resume-leads.py --watch"], capture_output=True, text=True).stdout.strip():
        return False
    STATE.mkdir(parents=True, exist_ok=True)
    log = open(STATE / "resume-leads.log", "a")
    subprocess.Popen([sys.executable, str(BIN / "resume-leads.py"), "--watch"], stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    return True


def declared_checks(repo):
    """True when check-head.sh can find the repo's static checks."""
    r = pathlib.Path(repo)
    if (r / "package.json").is_file():
        try:
            scripts = json.loads((r / "package.json").read_text()).get("scripts") or {}
        except ValueError:
            scripts = {}
        if "lint:strict:changed" in scripts or "check" in scripts:
            return True
    return any(os.access(r / "scripts" / n, os.X_OK) for n in ("check", "lint"))


def skills_run(transcript_path, skill):
    """How many times the transcript invoked `skill` with the Skill tool. A bare name matches any plugin's skill of that name."""
    want = skill.split(":")[-1]
    n = 0
    try:
        with open(transcript_path) as f:
            for line in f:
                if '"Skill"' not in line:
                    continue
                row = json.loads(line)
                for c in (row.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Skill":
                        name = str((c.get("input") or {}).get("skill", ""))
                        if name == skill or name.split(":")[-1] == want:
                            n += 1
    except (OSError, ValueError):
        pass
    return n


# Budgets on top of what a session carries after it has read itself in (its context at its BASELINE_CALL-th call).
# A fresh lead reads in to about 135k tokens and a fresh worker to 65k-110k, so a flat limit either fires at once or
# never. A lead's rotation also restarts its workers, which run inside its process, so leads get the larger budget.
LEAD_CONTEXT_BUDGET = int(os.environ.get("TECH_LEAD_LEAD_CONTEXT_BUDGET", "200000"))
WORKER_CONTEXT_BUDGET = int(os.environ.get("TECH_LEAD_WORKER_CONTEXT_BUDGET", "100000"))
BASELINE_CALL = 10
CONTEXT_TAIL_BYTES = 400_000


def _context(usage):
    return usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)


def context_tokens(transcript):
    """Tokens of context the session's last API call carried, which every later call re-reads. 0 when unknown."""
    try:
        with open(transcript, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - CONTEXT_TAIL_BYTES))
            lines = f.read().decode("utf8", "replace").splitlines()
    except (OSError, TypeError):
        return 0
    for line in reversed(lines):
        if '"usage"' not in line:
            continue
        try:
            total = _context((json.loads(line).get("message") or {}).get("usage") or {})
        except ValueError:
            continue
        if total:
            return total
    return 0


def context_baseline(transcript):
    """The session's context at its BASELINE_CALL-th API call, once it has read its brief or handoff. None before then."""
    seen, n = set(), 0
    try:
        with open(transcript, errors="replace") as f:
            for line in f:
                if '"usage"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                msg = entry.get("message") or {}
                key = msg.get("id") or entry.get("uuid")
                if key in seen or not _context(msg.get("usage") or {}):
                    continue
                seen.add(key)
                n += 1
                if n == BASELINE_CALL:
                    return _context(msg["usage"])
    except (OSError, TypeError):
        return None
    return None


def over_context(transcript, budget):
    """(size, limit) when the session carries more than its baseline plus budget, else None."""
    base = context_baseline(transcript)
    if base is None:
        return None
    size = context_tokens(transcript)
    return (size, base + budget) if size > base + budget else None


def worker_handoff_note(d, unit_id):
    return pathlib.Path(d) / "handoffs" / f"{unit_id}.md"


def own_transcript(payload):
    """The calling subagent's transcript, which starts with its brief. Empty for a main session."""
    if payload.get("agent_transcript_path"):
        return payload["agent_transcript_path"]
    aid, main = payload.get("agent_id"), payload.get("transcript_path")
    if not aid or not main:
        return ""
    return str(pathlib.Path(main).with_suffix("") / "subagents" / f"agent-{aid}.jsonl")


def unstarted_problems(d):
    """Units the lead is sitting on: open with no PR and no owner and not held, or held on a PR or unit that has merged."""
    state = load_state(d) or {}
    units = state.get("units", [])
    out = []
    for u in units:
        if u.get("pr") or u.get("status") in ("merged", "dropped"):
            continue
        if u.get("status") not in HOLD:
            if not u.get("owner"):
                out.append(f"- {u.get('id')}: no owner, no PR and not held")
            continue
        on = str(u.get("blockedOn") or "").strip()
        # The owner ordered this hold, quoted in holdReason, so it isn't the lead sitting on the unit.
        if on and u.get("holdReason"):
            continue
        if not on:
            out.append(f"- {u.get('id')}: {u.get('status')} without blockedOn")
            continue
        m = re.fullmatch(r"#?(\d+)", on)
        held_unit = next((x for x in units if x.get("id") == on), None)
        if m:
            try:
                pr = pr_state(u.get("repo") or state.get("repo"), m.group(1))
            except Exception:
                continue
            if pr.get("state") == "merged":
                out.append(f"- {u.get('id')}: held on #{m.group(1)}, which has merged")
            elif pr.get("state") in ("red", "yellow", "green", "open"):
                out.append(f"- {u.get('id')}: held on #{m.group(1)}, which is open and pushed. Record its branch as `stackOn` (with `stackReason`) and start the unit on it now. It restacks as #{m.group(1)} moves. If the owner ordered the hold, quote their words as the unit's `holdReason`")
        elif held_unit:
            if held_unit.get("status") == "merged":
                out.append(f"- {u.get('id')}: held on unit {on}, which has merged")
            elif held_unit.get("pr"):
                out.append(f"- {u.get('id')}: held on unit {on}, whose PR #{held_unit['pr']} is open. Stack on its branch and start the unit now")
        else:
            out.append(f"- {u.get('id')}: held on `{on}`, which is neither a PR nor a unit. A unit waits only for code that doesn't exist yet. "
                       f"It never waits on {owner()} or on a permission: a rebase or force push of a branch you wrote needs nobody's approval")
    return out


DEFAULT_GENERATED = [r"(^|/)(pnpm-lock\.yaml|package-lock\.json|yarn\.lock|Cargo\.lock|go\.sum|poetry\.lock)$", r"\.snap$"]
DEFAULT_MAX_ADDED = 1000


def size_limit(repo):
    """(max added lines, generated-path patterns) for the repo. A max of 0 turns the size gate off."""
    cfg = repo_config(repo)
    return int(cfg.get("maxAddedLines", DEFAULT_MAX_ADDED)), DEFAULT_GENERATED + (cfg.get("generated") or [])


def counted_additions(repo, files):
    """Added lines over [(path, added)], leaving out generated files."""
    _, generated = size_limit(repo)
    return sum(n for path, n in files if not any(re.search(p, path) for p in generated))


def local_additions(cwd, base):
    out = subprocess.run(["git", "-C", cwd, "diff", "--numstat", f"origin/{base}...HEAD"], capture_output=True, text=True, timeout=30).stdout
    files = []
    for line in out.splitlines():
        added, _, path = line.split("\t", 2)
        if added.isdigit():
            files.append((path, int(added)))
    return files


def pr_additions(repo, pr):
    out = subprocess.run(["gh", "pr", "view", str(pr), "--repo", repo, "--json", "files,headRefName"], capture_output=True, text=True, timeout=60)
    data = json.loads(out.stdout or "{}")
    return data.get("headRefName") or "", [(f["path"], f.get("additions", 0)) for f in data.get("files", [])]


def size_problem(d, repo, branch, files):
    """Why this PR is too big to open or mark ready, or None. The lead lets one through by recording the unit's `sizeReason` in
    state.json."""
    limit, _ = size_limit(repo)
    added = counted_additions(repo, files)
    if not limit or added <= limit:
        return None
    unit = next((u for u in (load_state(d) or {}).get("units", []) if branch and u.get("branch") == branch), None)
    if unit and str(unit.get("sizeReason") or "").strip():
        return None
    return (f"it adds {added} lines (generated files excluded), over the {limit}-line limit. Either split it by layer into smaller PRs, branched "
            f"from the default branch wherever you can, or, when a split would leave pieces nobody can review on their own (new work that only "
            f"makes sense whole), have the lead record why as the unit's `sizeReason` in state.json. Never ask {owner()} to approve a size")


OFFLINE = re.compile(r"\b(going|go|be|i'?m|am)\s+offline\b|\bgoing to (bed|sleep)\b|\bsigning off\b|\b(heading|logging) (out|off)\b|\bback (in the morning|tomorrow)\b|\bgood ?night\b", re.I)


UNATTENDED = DATA / "unattended.json"
UNATTENDED_CMD = re.compile(r"^\s*unattended(?:\s+mode)?\s+(on|off)\s*[.!]?\s*$", re.I)


def unattended():
    """When unattended mode was switched on, as an ISO time, or None. One switch covers every lead."""
    try:
        return json.loads(UNATTENDED.read_text()).get("since")
    except (OSError, ValueError):
        return None


def set_unattended(on):
    DATA.mkdir(parents=True, exist_ok=True)
    if on:
        UNATTENDED.write_text(json.dumps({"since": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}))
    elif UNATTENDED.exists():
        UNATTENDED.unlink()


def load_decisions(d):
    p = pathlib.Path(d) / "decisions.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return []


def save_decisions(d, decisions):
    p = pathlib.Path(d) / "decisions.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(decisions, indent=1))
    tmp.replace(p)


def offline_since(d):
    """Unattended mode, or the header of the owner's last directive when it says they are offline, else None."""
    since = unattended()
    if since:
        return f"unattended mode (on since {since})"
    entries = numbered_directives(d)
    if not entries:
        return None
    n, header, text = entries[-1]
    return f"D{n} ({header})" if OFFLINE.search(text) else None


LEAD_STATE_PATH = re.compile(r"/leads/([^/\s'\"]+)/state\.json")
STATE_REDIRECT = re.compile(r"(?:>|\btee\s+(?:-a\s+)?)\s*['\"]?[^\s'\"]*/leads/([^/\s'\"]+)/state\.json")
STATE_SCRIPT_WRITE = re.compile(r"json\.dump|write_text|writeFileSync")


def register_lead(payload):
    """A main session that writes a lead's state.json is that project's lead, so it gets the ledger and the gates without `/lead`.
    Returns the project name when this call registered it."""
    sid = payload.get("session_id")
    if not sid or bare(payload.get("agent_type")) or session_project(payload):
        return None
    tool, ti = payload.get("tool_name"), payload.get("tool_input") or {}
    if tool in ("Write", "Edit", "MultiEdit"):
        m = LEAD_STATE_PATH.search(str(pathlib.Path(ti.get("file_path", "")).expanduser()))
    elif tool == "Bash":
        cmd = ti.get("command", "")
        m = STATE_REDIRECT.search(cmd) or (LEAD_STATE_PATH.search(cmd) if STATE_SCRIPT_WRITE.search(cmd) else None)
    else:
        m = None
    if not m or m.group(1).startswith(".") or not re.fullmatch(r"[\w.-]+", m.group(1)):
        return None
    # A command can name a lead path it never writes (a test fixture, a temp TECH_LEAD_HOME), so Bash registers only a
    # project that already exists here.
    if tool == "Bash" and not (LEADS / m.group(1)).is_dir():
        return None
    SESSIONS.mkdir(parents=True, exist_ok=True)
    (SESSIONS / sid).write_text(m.group(1))
    return m.group(1)


def repo_slug(cwd):
    """owner/name of the checkout's origin remote, or ''."""
    url = subprocess.run(["git", "-C", cwd or ".", "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def current_branch(cwd):
    return subprocess.run(["git", "-C", cwd or ".", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip()


ASKS_OWNER = re.compile(r"\b(I need your (call|decision|ok|okay|answer)|your call\b|needs? your (call|decision|ok|okay|answer|confirmation)|"
                        r"when you'?re back,? I need|waiting on (you|your)\b|which (do you want|should I)|do you want me to|should I\b[^.?!]*\?|"
                        r"(please )?confirm\b[^.?!]*\?)", re.I)


def last_assistant_text(payload):
    if payload.get("last_assistant_message"):
        return payload["last_assistant_message"]
    try:
        lines = pathlib.Path(payload.get("transcript_path") or "").read_text().splitlines()[-200:]
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        content = (row.get("message") or {}).get("content") if row.get("type") == "assistant" else None
        if isinstance(content, list):
            text = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            if text.strip():
                return text
    return ""
