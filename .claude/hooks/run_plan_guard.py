#!/usr/bin/env python3
"""PreToolUse Bash: refuse a run of a script that an in-progress work item plans (directly, or inside a script
file the command runs, one level deep) when the command differs from that plan. A run carrying a spend cap that
matches no item is refused too; any other command is left alone. Exit 2 refuses; the reason goes to stderr.

The item: RUN_CHECK_ITEM=<id> in the command or the environment, else every in-progress item whose planned
commands run the same script; the run goes ahead when one of them shows no differences.
RUN_CHECK_ACCEPT='<reason>' lets it run anyway and appends `run-check accepted: <differences> | reason: <reason>`
to the item's notes; it needs an item (named or matched). A fault in the check refuses with the same override.
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.path.abspath(__file__)).parents[1] / "cli"))
from agent_cli import run_check as rc  # noqa: E402

OVERRIDE = "name the item: RUN_CHECK_ITEM=<id>, or RUN_CHECK_ACCEPT='<reason>'"


def var(cmd, name):
    m = re.search(rf"\b{name}=(?:'([^']*)'|\"([^\"]*)\"|(\S+))", cmd)
    return next(g for g in m.groups() if g is not None) if m else os.environ.get(name)


def candidates(cmd, cwd):
    """In-progress item ids whose planned commands run a script the command runs."""
    mine = {rc.script(s) for s in rc.expand(cmd, cwd)} - {None}
    items = json.loads(rc.bd(["list", "--status", "in_progress", "--json", "--limit", "0"], cwd) or "[]")
    return [i["id"] for i in items if mine & {rc.script(c) for c in rc.planned(i)[0]}]


def decide(cmd, cwd):
    """(allow, message)."""
    if re.search(r"\bagent-cli run check\b", cmd):  # the check itself only reads
        return True, ""
    if not any(rc.script(s) for s in rc.expand(cmd, cwd)):
        return True, ""
    cap = rc.capped(cmd, cwd)
    named, reason = var(cmd, "RUN_CHECK_ITEM"), var(cmd, "RUN_CHECK_ACCEPT")
    try:
        ids = [named] if named else candidates(cmd, cwd)
        if not ids and not cap:
            return True, ""  # an ordinary script no item plans
        results = [rc.check(i, cmd, repo=cwd, cwd=cwd) for i in ids]
    except (rc.Fault, OSError, ValueError) as e:
        if not cap and not named:
            return True, ""  # shortcut: an uncapped run is let through when bd is down, so a bd fault never stops all scripts
        return False, f"run check could not run ({e}); {OVERRIDE}"
    results = [r for r in results if r["matched"] or named]
    for r in results:
        if not r["matched"]:
            r["differences"] = [f"no line of the command runs a script {r['item']} plans"]
    if any(not r["differences"] for r in results):
        return True, ""
    if not results:
        if reason:
            return False, "RUN_CHECK_ACCEPT needs an item for its note: add RUN_CHECK_ITEM=<id>"
        return False, f"capped run matches no in-progress item's planned command; {OVERRIDE}"
    if reason:
        try:
            note = rc.accept(results[0]["item"], results[0]["differences"], reason, cwd)
        except rc.Fault as e:
            return False, f"could not write the accept note ({e})"
        return True, f"{results[0]['item']}: {note}"
    lines = "\n".join(f"{r['item']}:\n  " + "\n  ".join(r["differences"]) for r in results)
    return False, f"command differs from its work item's plan:\n{lines}\nfix the command, or {OVERRIDE}"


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
