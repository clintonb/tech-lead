#!/usr/bin/env python3
"""Runs the tech-lead:ruling-judge agent on a question the lead wants to ask its owner, and records the NEW verdict lead-question-gate.py requires.

Usage: ruling-check.py <lead-dir> "<question>"
Exit 0 on NEW (the question may be asked), 1 on COVERED (apply the quoted ruling instead), 2 when the judge did not run.
"""
import hashlib
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "hooks"))
import lead_lib  # noqa: E402

MARKS = lead_lib.STATE / "rulings"


def digest(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    d, question = pathlib.Path(sys.argv[1]).expanduser(), sys.argv[2]
    sources = [f"- directives ledger: {d / 'directives.md'}"]
    sources += [f"- decision notes: {p}" for p in sorted(d.glob("directives-*.md"))]
    if lead_lib.memory_dir():
        sources.append(f"- memory directory: {lead_lib.memory_dir()}")
    prompt = f"QUESTION the lead wants to ask {lead_lib.owner()}:\n{question}\n\nRulings to check:\n" + "\n".join(sources)
    out = subprocess.run(["claude", "-p", "--agent", f"{lead_lib.PLUGIN}:ruling-judge", "--model", "sonnet", prompt],
                         capture_output=True, text=True, timeout=600)
    verdict = out.stdout.strip()
    if out.returncode != 0 or not verdict:
        print(f"ruling-check: the judge did not run ({out.stderr.strip()[:300]})", file=sys.stderr)
        return 2
    print(verdict)
    if verdict.splitlines()[0].strip() == "NEW":
        MARKS.mkdir(parents=True, exist_ok=True)
        (MARKS / digest(question)).touch()
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
