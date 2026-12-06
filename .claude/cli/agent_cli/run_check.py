"""`agent-cli run check`: compare a paid run's command with the commands its work item plans, before it runs.

Planned = every code span (`...`) in the item's description and acceptance. Required flags = the flags of one
planned span that runs the same script as the actual command (the closest one, when the item plans several
commands for that script, such as an ask run and a grade-only run), plus every bare flag span (only `--flag`).
All the spans' flags together still pass. A span with no flags, or with no spend cap when another span for the
script has one, is a mention and never a command of its own. A command that runs several planned scripts is
compared script by script, so one script's flags never stand in for another's. Known limits: any capped planned span is a full command, so a short capped form in the
plan allows a run without the long form's flags; lines that run the same script are compared with their flags joined.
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
            "agent-cli run check proj-12 --as-of '2026-12-05 12:03:00' --json -- bash run.sh a 5"]
SPAN = re.compile(r"`([^`\n]+)`")
FLAG = re.compile(r"^--[A-Za-z][\w-]*")
SCRIPT = re.compile(r"[\w./~$-]+\.(?:ts|mts|js|mjs|cjs|py|sh|rb)$")
SEGMENT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
# a spend cap: --max-usd, --max-cost, --cap-usd, --usd-cap, --budget-usd ...; never a time cap (--cap 30m)
CAP = re.compile(r"--(?:(?:max|cap|budget)[-_]?(?:usd|cost|spend|dollars)|(?:usd|cost|spend)[-_](?:cap|max))\b")


class Fault(Exception):
    """The check itself could not run (bd down, item not found); callers refuse with it."""


def register(sub):
    _, g = core.group(sub, "run", "checks on paid runs before they start", EXAMPLES)
    p = core.subcommand(g, "check", "compare a command with the commands its work item plans; exit 1 on any "
                        "difference (missing, extra, or a planned flag absent from merged code)", EXAMPLES)
    p.add_argument("item", help="work item id")
    p.add_argument("--as-of", metavar="T", help="read the item as it stood at T (UTC unless T has an offset)")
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


RUNNERS = {"tsx", "ts-node", "node", "python", "python3", "bash", "sh", "zsh", "bun", "deno", "ruby", "source", "."}
WRAPPERS = {"env", "nice", "nohup", "time", "timeout", "npx", "exec", "sudo", "command", "npm", "yarn", "bunx", "uv",
            "poetry", "xargs"}
ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
TAKES_VALUE = {"--tsconfig", "--import", "--require", "-r", "--loader", "--env-file"}  # a script-like value, not the run


def launcher(w):
    """A runner or wrapper word; package runners match by suffix (npx, npm and their p-/b- variants)."""
    w = os.path.basename(w)
    return w in RUNNERS | WRAPPERS or bool(re.fullmatch(r"[pb]?np[mx]", w))


def launched(seg):
    """Path of the script file a segment launches, else None: the command word (after VAR=x and the
    `<tool> ... -- <runner>` prefixes such as `agent-cli box run --cap 5m --`) is the script, or is a runner or wrapper
    (tsx, python3, bash, npx, timeout ...) and the script is the first script-like word after it. A file only
    named or read (grep x.ts, sed -n 1p x.sh, bd show y x.ts) is not launched."""
    t = tokens(seg)
    i = 0
    while i < len(t):
        j = t.index("--", i) + 1 if "--" in t[i:] else len(t)
        if ASSIGN.match(t[i]):
            i += 1
        elif not launcher(t[i]) and not SCRIPT.match(t[i]) and j < len(t) and launcher(t[j]):
            i = j
        else:
            break
    if i >= len(t):
        return None
    if SCRIPT.match(t[i]):
        return t[i]
    if not launcher(t[i]):
        return None
    # wrapper and runner flags, their values and subcommands (npx -y, npm --prefix w exec, tsx watch) come first
    rest = t[i + 1:]
    return next((x for k, x in enumerate(rest) if SCRIPT.match(x) and (k == 0 or rest[k - 1] not in TAKES_VALUE)),
                None)


def script(seg):
    """Basename of the script file a segment launches, or None."""
    p = launched(seg)
    return p and os.path.basename(p)


def expand(cmd, cwd="."):
    """The command's segments, each shell script file it runs replaced by that file's lines (one level)."""
    out = []
    for seg in segments(cmd):
        path = launched(seg)
        path = path if path and path.endswith(".sh") else None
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


def closest(mine, bare, have):
    """(required flags, where they come from) nearest to the run's flags: one planned command's, or all joined.
    A planned command stands alone only when it has flags and, if any planned command caps spend, a cap too,
    so naming the script in the plan never lets an uncapped run through."""
    any_cap = any(CAP.search(c) for c in mine)
    alone = [(bare | flags(c), c) for c in mine if flags(c) and (CAP.search(c) or not any_cap)]
    return min([*alone, (set().union(bare, *map(flags, mine)), "all of them joined")], key=lambda r: len(r[0] ^ have))


def check(item, cmd, as_of=None, repo=".", cwd="."):
    """{item, planned, actual, matched, differences}; matched is False when no line runs a planned script."""
    cmds, bare = planned(load_item(item, as_of, cwd))
    repo = git_root(repo)
    actual = expand(cmd, cwd)
    pscripts = {script(c) for c in cmds}
    hit = [s for s in actual if script(s) in pscripts]
    mine = [c for c in cmds if script(c) in {script(s) for s in hit}]
    have = set().union(*map(flags, hit))
    whole = set().union(bare, *map(flags, mine))
    required, diffs = set(), []
    for name in sorted({script(s) for s in hit}):  # each script's lines against the closest command planned for it
        plans = [c for c in mine if script(c) == name]
        got = set().union(*(flags(s) for s in hit if script(s) == name))
        # a bare flag counts for the script whose lines carry it; one found on no line is missing from each
        need, source = closest(plans, bare & got | bare - have, got)
        required |= need
        d = [f"{f} missing from the command" for f in sorted(need - got)]
        d += [f"{f} extra (in no planned command)" if f not in whole else
              f"{f} extra (not in the closest planned command)" for f in sorted(got - need)]
        diffs += [f"closest planned command for {name}: {source}"] * bool(d and len(plans) > 1) + d
    diffs = list(dict.fromkeys(diffs))
    diffs += [f"{f} absent from merged code" for f in sorted(required) if not in_code(f, repo)]
    return {"item": item, "planned": mine or cmds, "bare_flags": sorted(bare), "actual": hit or actual,
            "matched": bool(hit), "differences": diffs}


def run(a):
    cmd = " ".join(shlex.quote(c) for c in a.cmd) if len(a.cmd) > 1 else a.cmd[0]
    try:
        r = check(a.item, cmd, a.as_of, a.repo)
        if not r["matched"]:
            r["differences"] = [f"no line of the command runs a script {a.item} plans"]
    except Fault as e:
        core.die(Exit.BLOCKED, str(e), EXAMPLES[0])
    code = Exit.OK if not r["differences"] else Exit.FAIL
    r["exit"] = int(code)
    if a.json:
        core.emit(r, True)
    else:
        print("\n".join(r["differences"]) or f"{a.item}: command matches its plan")
    return code
