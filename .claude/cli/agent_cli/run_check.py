"""`agent-cli run check`: compare a paid run's command with the commands its work item plans, before it runs.

Planned = every code span (`...`) in the item's description and acceptance. Required flags = every flag of the
planned spans that run the same script as the actual command, plus every bare flag span (only `--flag`).
Actual = the command, with any shell script file it runs expanded one level; only the lines that run a planned
script are compared (a lock or wait line around it is not). Differences: a required flag missing, a flag in
the actual command that no planned span has, a required flag not found anywhere in merged code (git grep on
origin/main). run_plan_guard.py (PreToolUse Bash) calls check() for every command that runs a planned script.
"""
import datetime
import json
import os
import re
import shlex
import subprocess

from . import core
from .core import Exit

EXAMPLES = ["agent-cli run check proj-12 -- npx tsx scripts/score.ts --set a --max-usd 5",
            "agent-cli run check proj-12 --as-of '2026-12-05 12:03:00' --json -- bash run.sh a 5",
            "agent-cli run check proj-12 --accept 'flag dropped on purpose' -- python3 eval.py --max-usd 2"]
SPAN = re.compile(r"`([^`\n]+)`")
FLAG = re.compile(r"^--[A-Za-z][\w-]*")
SCRIPT = re.compile(r"[\w./~$-]+\.(?:ts|mts|js|mjs|cjs|py|sh|rb)$")
SEGMENT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
# a spend cap: --max-usd, --max-cost, --cap-usd, --usd-cap, --budget-usd ...; never a time cap (--cap 30m)
CAP = re.compile(r"--(?:(?:max|cap|budget)[-_]?(?:usd|cost|spend|dollars)|(?:usd|cost|spend)[-_](?:cap|max))\b")
NOTE_PREFIX = "run-check accepted:"  # the result-note gate reads this exact prefix


class Fault(Exception):
    """The check itself could not run (bd down, item not found); callers refuse with it."""


def register(sub):
    _, g = core.group(sub, "run", "checks on paid runs before they start", EXAMPLES)
    p = core.subcommand(g, "check", "compare a command with the commands its work item plans; exit 1 on any "
                        "difference (missing, extra, or a planned flag absent from merged code)", EXAMPLES)
    p.add_argument("item", help="work item id")
    p.add_argument("--as-of", metavar="T", help="read the item as it stood at T (UTC unless T has an offset)")
    p.add_argument("--accept", metavar="REASON", help="run anyway: append 'run-check accepted: <differences> | "
                   "reason: <REASON>' to the item's notes and exit 0")
    p.add_argument("--repo", default=".", help="git checkout whose origin/main is merged code (default: cwd)")
    p.add_argument("--json", action="store_true", help="one JSON object")
    p.add_argument("cmd", nargs="+", help="the command, after --")
    p.set_defaults(func=run)


def bd(args, cwd="."):
    try:
        r = subprocess.run(["bd", *args], capture_output=True, text=True, cwd=cwd, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise Fault(f"bd {args[0]}: {e}")
    if r.returncode:
        raise Fault(f"bd {args[0]} exit {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout


def as_utc(t):
    d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
    return d.replace(tzinfo=d.tzinfo or datetime.timezone.utc).astimezone(datetime.timezone.utc)


def load_item(item, as_of=None, cwd="."):
    """The item's fields dict, now or as of the last bd history snapshot at or before as_of."""
    if not as_of:
        d = json.loads(bd(["show", item, "--json"], cwd))
        return d[0] if isinstance(d, list) else d
    t = as_utc(as_of)
    for e in json.loads(bd(["history", item, "--json"], cwd)):  # newest first
        if as_utc(e["CommitDate"]) <= t:
            return e["Issue"]
    raise Fault(f"{item} has no history at or before {as_of}")


def segments(text):
    return [s for s in SEGMENT.split(text) if s.strip()]


def tokens(seg):
    try:
        return shlex.split(seg, comments=True)
    except ValueError:
        return seg.split()


def flags(seg):
    return {FLAG.match(t).group() for t in tokens(seg) if FLAG.match(t)}


def script(seg):
    """Basename of the script file a segment runs, or None."""
    for t in tokens(seg):
        if SCRIPT.match(t):
            return os.path.basename(t)
    return None


def expand(cmd, cwd="."):
    """The command's segments, each shell script file it runs replaced by that file's lines (one level)."""
    out = []
    for seg in segments(cmd):
        path = next((t for t in tokens(seg) if t.endswith(".sh")), None)
        full = path and os.path.join(cwd, os.path.expanduser(path))
        if full and os.path.isfile(full):
            with open(full, encoding="utf-8", errors="replace") as f:
                out += [s for line in f for s in segments(line.split("#!")[0])]
        else:
            out.append(seg)
    return out


def capped(cmd, cwd="."):
    """A line that runs a script with a spend cap (a grep or commit message naming the flag is not one)."""
    return any(CAP.search(s) and script(s) for s in expand(cmd, cwd))


def git_root(cwd):
    """The checkout holding merged code: cwd's own repo, else the one git checkout directly under cwd."""
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode == 0:
        return r.stdout.strip()
    subs = [os.path.join(cwd, d) for d in sorted(os.listdir(cwd)) if os.path.isdir(os.path.join(cwd, d, ".git"))]
    if len(subs) == 1:
        return subs[0]
    raise Fault(f"no git checkout at {cwd}; pass --repo")


def planned(fields):
    spans = [s for k in ("description", "acceptance_criteria") for s in SPAN.findall(fields.get(k) or "")]
    bare = {s.strip() for s in spans if FLAG.fullmatch(s.strip())}
    cmds = [seg for s in spans for seg in segments(s) if script(seg)]
    return cmds, bare


def in_code(flag, repo):
    r = subprocess.run(["git", "-C", repo, "grep", "-q", "-F", "-e", flag, "origin/main", "--"],
                       capture_output=True, text=True)
    if r.returncode > 1:
        raise Fault(f"git grep in {repo}: {r.stderr.strip()[:200]}")
    return r.returncode == 0


def check(item, cmd, as_of=None, repo=".", cwd="."):
    """{item, planned, actual, matched, differences}; matched is False when no line runs a planned script."""
    cmds, bare = planned(load_item(item, as_of, cwd))
    repo = git_root(repo)
    actual = expand(cmd, cwd)
    pscripts = {script(c) for c in cmds}
    hit = [s for s in actual if script(s) in pscripts]
    mine = [c for c in cmds if script(c) in {script(s) for s in hit}]
    required = set().union(bare, *map(flags, mine))
    have = set().union(*map(flags, hit))
    diffs = []
    if hit:
        diffs += [f"{f} missing from the command" for f in sorted(required - have)]
        diffs += [f"{f} extra (in no planned command)" for f in sorted(have - required)]
        diffs += [f"{f} absent from merged code" for f in sorted(required) if not in_code(f, repo)]
    return {"item": item, "planned": mine or cmds, "bare_flags": sorted(bare), "actual": hit or actual,
            "matched": bool(hit), "differences": diffs}


def accept(item, diffs, reason, cwd="."):
    note = f"{NOTE_PREFIX} {'; '.join(diffs) or 'none'} | reason: {reason}"
    bd(["update", item, "--append-notes", note], cwd)
    return note


def run(a):
    cmd = " ".join(shlex.quote(c) for c in a.cmd) if len(a.cmd) > 1 else a.cmd[0]
    try:
        r = check(a.item, cmd, a.as_of, a.repo)
        if not r["matched"]:
            r["differences"] = [f"no line of the command runs a script {a.item} plans"]
        if a.accept:
            r["note"] = accept(a.item, r["differences"], a.accept)
    except Fault as e:
        core.die(Exit.BLOCKED, str(e), EXAMPLES[0])
    code = Exit.OK if a.accept or not r["differences"] else Exit.FAIL
    r["exit"] = int(code)
    if a.json:
        core.emit(r, True)
    else:
        print("\n".join(r["differences"]) or f"{a.item}: command matches its plan")
    return code
