#!/usr/bin/env python3
"""PreToolUse Bash: refuse a run of a script that an in-progress work item plans (directly, or inside a script
file the command runs, up to three levels deep) when the command differs from that plan. A run carrying a spend cap that
matches no item is refused too; any other command is left alone. Exit 2 refuses; the reason goes to stderr.

The item: RUN_CHECK_ITEM=<id> in the command or the environment, else every in-progress item whose planned
commands run the same script; the run goes ahead when one of them shows no differences.
There is no run-anyway switch: a differing run waits for a plan change, which the refusal says to suggest to
whoever owns the plan ($RUN_CHECK_ROUTE replaces that wording, so a project can name its plan owner).
RUN_CHECK_ITEM counts only as a real assignment (prefix or export), never as text in a quote or heredoc. A capped
run whose item lookup faults (bd down) goes ahead with a warning; a named item bd does not know is refused
("no work item <id>; file it or fix the id").

Spend: the caps on a run's launching lines (rc.spend) add up per work item in a ledger, one JSON file per item:
$RUN_CHECK_STATE/spend/<item>.json (default ~/.claude/run-check/spend/). Under $50 in total a run starts; a run that
would take the item to $50 or more is refused until Long says yes in chat (Long, 8 Dec: no special line to type);
the agent asks him, then runs again with SPEND_YES='<his words>' in front of the command, and the words go in the
ledger. An older `approve spend <item> <usd>` line in ~/.claude/approvals/spend.log (recorded by the long-only
spend_approve.py hook) still counts when it is at least the new total.
$RUN_CHECK_SPEND_LIMIT replaces the $50 limit; "inf" turns spend refusals off (the ledger still records every run).
RUN_CHECK_WARN=1 turns every refusal into a warning: the run goes ahead (and is still recorded in the ledger).
"""
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.path.abspath(__file__)).parents[1] / "cli"))
from agent_cli import run_check as rc  # noqa: E402

NAME = "name the item with RUN_CHECK_ITEM=<id>"
LIMIT = float(os.environ.get("RUN_CHECK_SPEND_LIMIT") or 50)  # "inf": never refuse on spend, still ledger
APPROVALS = "~/.claude/approvals/spend.log"
WARN = os.environ.get("RUN_CHECK_WARN") == "1"


def route():
    return os.environ.get("RUN_CHECK_ROUTE") or "suggest the plan change to whoever owns the plan"


def var(cmd, name):
    """The value of a real `name=` assignment in the command (prefix or export), else the environment's."""
    for seg in rc.segments(cmd):
        for w in rc.tokens(seg):
            if w == "export":
                continue
            if not rc.ASSIGN.match(w):
                break
            if w.startswith(name + "="):
                return w.split("=", 1)[1]
    return os.environ.get(name)


def usd(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


def approved(item):
    """The largest total Long approved for the item (read only; a missing log is no approval)."""
    try:
        with open(os.path.expanduser(APPROVALS), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return 0.0
    return max((float(v) for v in re.findall(rf"approve spend {re.escape(item)} (\d+(?:\.\d+)?)(?!\S)", text, re.I)),
               default=0.0)


def ledger(item):
    d = os.path.join(os.path.expanduser(os.environ.get("RUN_CHECK_STATE") or "~/.claude/run-check"), "spend")
    return os.path.join(d, re.sub(r"[^\w.-]", "_", item) + ".json")


def charge(item, cost, cmd):
    """(allow, message): add the run's caps to the item's ledger, or refuse the launch that reaches LIMIT."""
    p = ledger(item)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(p, encoding="utf-8") as f:
                led = json.load(f)
        except (OSError, ValueError):
            led = {"item": item, "total_usd": 0.0, "launches": []}
        total = round(led["total_usd"] + cost, 2)
        yes = var(cmd, "SPEND_YES")
        msg = ""
        if total >= LIMIT and total > approved(item) and not yes:
            msg = (f"spend limit: this run's caps (${usd(cost)}) take {item} to ${usd(total)} "
                           f"(${usd(led['total_usd'])} already started; limit ${usd(LIMIT)}). Ask Long in chat whether "
                           f"{item} may spend up to ${usd(total)}; after his yes, run again with "
                           f"SPEND_YES='<his words>' in front of the command.")
            if not WARN:
                return False, msg
            msg = f"WARNING (not refused): spend limit: this run takes {item} to ${usd(total)} (limit ${usd(LIMIT)}); it runs anyway."
        led["total_usd"] = total
        launch = {"usd": cost, "total_usd": total, "command": cmd[:300]}
        if yes:
            launch["yes"] = yes
        led["launches"].append(launch)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(led, f, indent=1)
        os.replace(p + ".tmp", p)
    return True, msg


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
    if any(rc.tokens(s)[:3] == ["agent-cli", "run", "check"] for s in rc.segments(cmd)):  # the check only reads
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
        if named and re.search(rf"\bIssue {re.escape(named)} not found\b", str(e)):  # bd show's wording
            return False, f"no work item {named}; file it or fix the id"
        if not cap:
            return True, ""  # shortcut: with bd down an uncapped run of a planned script goes unchecked, refuse it once bd faults are rare
        warn = f"warning: run check could not run ({e}); the capped run goes ahead unchecked"
        if named:  # the ledger needs no bd
            ok, msg = charge(named, rc.spend(cmd, cwd), cmd)
            return ok, msg or warn
        return True, warn
    results = [r for r in results if r["matched"] or named]
    for r in results:
        if not r["matched"]:
            r["differences"] = [f"no line of the command runs a script {r['item']} plans"]
    ok = [r["item"] for r in results if not r["differences"]]
    if ok:
        return charge(ok[0], rc.spend(cmd, cwd), cmd) if cap else (True, "")
    if not results and not cap:
        return True, ""  # no line is the planned command (another subcommand, a mention) and nothing is capped
    if not results:
        if WARN:
            return False, "this capped run matches no work item's plan; it runs anyway."
        return False, f"capped run matches no in-progress item's planned command; {NAME}, or {route()}"
    if WARN:  # warn mode: one sentence, nothing to act on
        return False, f"this command differs from the plan of {', '.join(r['item'] for r in results)}; it runs anyway."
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
    if WARN and not allow:
        allow, msg = True, f"WARNING (not refused): {msg}"
    if msg and allow:  # a warning on a run that goes ahead: stdout JSON reaches the model, stderr on exit 0 does not
        print(json.dumps({"systemMessage": f"run_plan_guard: {msg}", "hookSpecificOutput": {
            "hookEventName": "PreToolUse", "additionalContext": f"run_plan_guard: {msg}"}}))
    elif msg:
        sys.stderr.write(f"run_plan_guard: {msg}\n")
    return 0 if allow else 2


if __name__ == "__main__":
    sys.exit(main())
