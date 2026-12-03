#!/usr/bin/env python3
"""PreToolUse gate, in every session: keeps test runs, typechecks, installs and image builds from exhausting the memory
of a machine that many sessions share.

A test runner left at its default starts one process per core, each holding a full copy of the code under test. Two
such runs, or one beside a whole-repo typecheck and a docker build, can need more memory than the machine has, and
then the machine stops responding instead of killing a process.
"""
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lead_lib  # noqa: E402

MAX_WORKERS = 4
NODE_TEST = re.compile(r"\bnode\b(?:\s+(?![;&|])\S+)*?\s--test\b")
NODE_TEST_CAP = re.compile(r"--test-concurrency[=\s]+(\d+)")
LAUNCH = r"(?:(?:^|[;&|(`]\s*|\s)(?:(?:pnpm|npx|yarn|bunx)\s+(?:exec\s+)?|\S*node_modules/\.bin/)|(?:^|[;&|(`]\s*)(?:(?:timeout\s+\d+|env|\w+=\S*)\s+)*)"
RUNNER = re.compile(LAUNCH + r"(jest|vitest)\b(?![.\w-])(?:\s+run\b)?((?:\s+(?![|;&>)]|\d?>)\S+)*)", re.M)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?\n\2(?=\n|$)", re.S)
RUNNER_CAP = re.compile(r"(?:^|\s)(?:--maxWorkers[=\s]+(\S+)|-w\s*(\S+)|-i|--runInBand|--no-file-parallelism|--pool[=\s]+forks\s+--poolOptions\.forks\.singleFork)(?=\s|$)")
PKG_TEST = re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(test(?::[\w:-]+)?)(?=\s|$|[;&|)])")
HEAVY = re.compile(
    r"\bnode\b[^;&|]*\s--test\b|" + LAUNCH + r"(?:jest|vitest|playwright\s+test|tsc|vue-tsc)\b"
    r"|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:test|typecheck|build|lint)\b|\b(?:npm\s+ci|npm\s+install|pnpm\s+(?:i|install))\b"
    r"|\bdocker\s+(?:buildx\s+)?build\b", re.M)
CD = re.compile(r"(?:^|[;&|(]\s*)cd\s+(\S+)")


def pressure():
    """macOS memory pressure: 1 normal, 2 warning, 4 critical. 1 where it can't be read."""
    if os.environ.get("TECH_LEAD_TEST_PRESSURE"):
        return int(os.environ["TECH_LEAD_TEST_PRESSURE"])
    try:
        return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True, timeout=5).stdout.strip() or 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1


def segments(cmd):
    """The command split at `;`, `&&`, `||` and `|`, keeping a lone `&` as its own marker so backgrounded jobs are visible."""
    return [s for s in re.split(r"(&&|\|\||;|\||(?<![&>])&(?![&>]))", cmd) if s and s.strip()]


def cwd_for(cmd, upto, base):
    d = pathlib.Path(base or ".")
    for target in CD.findall(cmd[:upto]):
        try:
            target = shlex.split(target)[0]
        except ValueError:
            pass
        d = d / pathlib.Path(os.path.expanduser(target))
    return d


def package_script(directory, name):
    try:
        return json.loads((pathlib.Path(directory) / "package.json").read_text()).get("scripts", {}).get(name, "")
    except (OSError, ValueError):
        return ""


def uncapped_runner(text):
    m = RUNNER.search(text)
    if not m:
        return None
    caps = RUNNER_CAP.findall(m.group(2))
    if not RUNNER_CAP.search(m.group(2)):
        try:
            tokens = shlex.split(m.group(2))
        except ValueError:
            tokens = m.group(2).split()
        args, skip = [], False
        for t in tokens:
            if skip:
                skip = False
            elif t.startswith("-"):
                skip = t in lead_lib.VALUE_FLAGS
            else:
                args.append(t)
        # A lone `$f` is one spec file in a loop.
        paths = [t for t in args if lead_lib.SPEC_FILE.search(t) or (len(args) == 1 and re.fullmatch(r"\$\{?\w+\}?", t))]
        others = [t for t in args if t not in paths]
        # One spec file runs in one worker anyway.
        return None if len(paths) == 1 and not others else m.group(1)
    for cap in caps:
        n = next((c for c in cap if c), "")
        if n.isdigit() and int(n) > MAX_WORKERS:
            return m.group(1)
    return None


def uncapped_node_test(text):
    if not NODE_TEST.search(text):
        return False
    cap = NODE_TEST_CAP.search(text)
    return not cap or int(cap.group(1)) == 0 or int(cap.group(1)) > MAX_WORKERS


def problem(cmd, cwd):
    cmd = HEREDOC.sub("", cmd)
    if not HEAVY.search(cmd):
        return None
    level = pressure()
    if level >= 4:
        return ("The machine is under critical memory pressure, and other sessions share it. Wait for their runs to finish "
                "and retry, or let CI run this.")
    parts = segments(cmd)
    backgrounded = sum(1 for i, s in enumerate(parts) if HEAVY.search(s) and i + 1 < len(parts) and parts[i + 1] == "&")
    if backgrounded >= 1 and sum(1 for s in parts if HEAVY.search(s)) >= 2:
        return ("This starts several test, typecheck, install or build jobs at once with `&`. Each can take most of the "
                "machine's memory, and other sessions share it. Run them one after another.")
    if uncapped_node_test(cmd):
        return (f"`node --test` starts one process per core, each a full copy of the code under test. Add "
                f"`--test-concurrency={MAX_WORKERS}` (or lower).")
    runner = uncapped_runner(cmd)
    if runner:
        return (f"`{runner}` starts one worker per core by default. Add `--maxWorkers=2` (at most {MAX_WORKERS}), or "
                "`--runInBand` for a single spec file.")
    for m in PKG_TEST.finditer(cmd):
        script = package_script(cwd_for(cmd, m.start(), cwd), m.group(1))
        if uncapped_node_test(script) or uncapped_runner(script):
            return (f"`{m.group(1)}` runs `{script[:160]}`, which starts one process per core. Run that command "
                    f"directly with `--test-concurrency={MAX_WORKERS}` for `node --test` or `--maxWorkers=2` for jest "
                    "and vitest.")
    return None


def main():
    payload = lead_lib.read_input()
    if payload.get("tool_name") != "Bash" or lead_lib.option("heavy_gate") == "off":
        return
    reason = problem(payload.get("tool_input", {}).get("command", ""), payload.get("cwd"))
    if reason:
        lead_lib.deny(reason)


if __name__ == "__main__":
    main()
