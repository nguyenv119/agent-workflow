#!/usr/bin/env python3
"""PreToolUse Bash: refuse a run of a script that an in-progress work item plans (directly, or inside a script
file the command runs, one level deep) when the command differs from that plan. A run carrying a spend cap that
matches no item is refused too; any other command is left alone. Exit 2 refuses; the reason goes to stderr.

The item: RUN_CHECK_ITEM=<id> in the command or the environment, else every in-progress item whose planned
commands run the same script; the run goes ahead when one of them shows no differences.
There is no run-anyway switch: a differing run waits for a plan change, which the refusal says to suggest to
whoever owns the plan ($RUN_CHECK_ROUTE replaces that wording, so a project can name its plan owner).
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.path.abspath(__file__)).parents[1] / "cli"))
from agent_cli import run_check as rc  # noqa: E402

NAME = "name the item with RUN_CHECK_ITEM=<id>"


def route():
    return os.environ.get("RUN_CHECK_ROUTE") or "suggest the plan change to whoever owns the plan"


def var(cmd, name):
    m = re.search(rf"\b{name}=(?:'([^']*)'|\"([^\"]*)\"|(\S+))", cmd)
    return next(g for g in m.groups() if g is not None) if m else os.environ.get(name)


def candidates(cmd, cwd):
    """In-progress item ids whose planned commands run a script the command runs."""
    mine = {rc.script(s) for s in rc.expand(cmd, cwd)} - {None}
    items = json.loads(rc.bd(["list", "--status", "in_progress", "--json", "--limit", "0"], cwd) or "[]")
    return [i["id"] for i in items if mine & {rc.script(c) for c in rc.planned(i)[0]}]


def folder(cmd, cwd):
    """Where bd and git run: the last `cd <dir>` before the segment that launches a script, else cwd; outside any
    git checkout, $RUN_CHECK_DIR (a project points it at its product clone; a relative value is under that folder)."""
    d = cwd
    for seg in rc.segments(cmd):
        t = rc.tokens(seg)
        if len(t) > 1 and t[0] == "cd":
            d = os.path.join(d, os.path.expanduser(t[1]))
        elif rc.script(seg):
            break
    d = d if os.path.isdir(d) else cwd
    alt = os.environ.get("RUN_CHECK_DIR") and os.path.join(d, os.path.expanduser(os.environ["RUN_CHECK_DIR"]))
    if alt and os.path.isdir(alt) and subprocess.run(["git", "-C", d, "rev-parse"], capture_output=True).returncode:
        return alt
    return d


def decide(cmd, cwd):
    """(allow, message)."""
    cwd = folder(cmd, cwd)
    if re.search(r"\bagent-cli run check\b", cmd):  # the check itself only reads
        return True, ""
    if not any(rc.script(s) for s in rc.expand(cmd, cwd)):
        return True, ""
    cap = rc.capped(cmd, cwd)
    named = var(cmd, "RUN_CHECK_ITEM")
    try:
        ids = [named] if named else candidates(cmd, cwd)
        if not ids and not cap:
            return True, ""  # an ordinary script no item plans
        results = [rc.check(i, cmd, repo=cwd, cwd=cwd) for i in ids]
    except (rc.Fault, OSError, ValueError) as e:
        if not cap and not named:
            return True, ""  # shortcut: an uncapped run is let through when bd is down, so a bd fault never stops all scripts
        return False, f"run check could not run ({e}); fix the fault or {NAME}"
    results = [r for r in results if r["matched"] or named]
    for r in results:
        if not r["matched"]:
            r["differences"] = [f"no line of the command runs a script {r['item']} plans"]
    if any(not r["differences"] for r in results):
        return True, ""
    if not results:
        return False, f"capped run matches no in-progress item's planned command; {NAME}, or {route()}"
    lines = "\n".join(f"{r['item']}:\n  " + "\n  ".join(r["differences"]) for r in results)
    return False, (f"command differs from its work item's plan:\n{lines}\nfix the command to match the plan; "
                   f"no override runs it anyway. To change the plan, {route()} (item, change, why)")


def main():
    try:
        p = json.load(sys.stdin)
    except ValueError:
        return 0
    if p.get("tool_name") != "Bash":
        return 0
    allow, msg = decide((p.get("tool_input") or {}).get("command") or "", p.get("cwd") or os.getcwd())
    if msg:
        sys.stderr.write(f"run_plan_guard: {msg}\n")
    return 0 if allow else 2


if __name__ == "__main__":
    sys.exit(main())
