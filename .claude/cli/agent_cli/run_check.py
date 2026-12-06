"""`agent-cli run check`: compare a paid run's command with the commands its work item plans, before it runs.

Planned = every code span (`...`) in the item's description and acceptance. Required flags = the flags of one
planned span that runs the same script as the actual command (the closest one, when the item plans several
commands for that script, such as an ask run and a grade-only run), plus every bare flag span (only `--flag`).
All the spans' flags together still pass. A span with no flags, with no spend cap when another span
for the script has one, whose flags are a strict subset of another span's for the script, or whose command word is a
bare file name (`lane_items.py add`, prose), is a mention and never a command of its own. A line whose subcommand
(`lane_items.py add ...`) no planned command for the script has is not that command and is not compared. Each line
that runs a planned script is compared on its own, so one script's flags never stand in for another's and two lines
running one script never pool their flags.
Actual = the command split the way the shell does (quoted text and heredoc bodies stay inside their line and never
count as a launch), with any shell script file it runs expanded up to three levels, its $1.. and simple VAR=value
assignments filled in; only the lines that run a planned script are compared (a lock or wait line around it is not). Differences: a required flag missing, a flag in
the actual command that no planned span has, a required flag not found anywhere in merged code (git grep on
origin/main). run_plan_guard.py (PreToolUse Bash) calls check() for every command that runs a planned script.
"""
import datetime
import json
import math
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
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_]\w*)\2")
VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
# a spend cap: --max-usd, --max-cost, --cap-usd, --usd-cap, --budget-usd ...; never a time cap (--cap 30m)
CAP = re.compile(r"--(?:(?:max[-_]budget|max|cap|budget)[-_]?(?:usd|cost|spend|dollars)|(?:usd|cost|spend)[-_](?:cap|max))\b")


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
    """The simple commands of a shell text: split on ; & | && || ( ) and newlines outside quotes; quoted text stays
    whole inside its command, heredoc bodies and # comments are dropped."""
    out, cur, q, docs, i, n = [], [], None, [], 0, len(text)

    def end():
        if "".join(cur).strip():
            out.append("".join(cur).strip())
        cur.clear()
    while i < n:
        c = text[i]
        if q:
            cur.append(c)
            if c == "\\" and q == '"' and i + 1 < n:
                cur.append(text[i + 1])
                i += 1
            elif c == q:
                q = None
        elif c == "\\" and i + 1 < n:
            cur.append(text[i:i + 2] if text[i + 1] != "\n" else " ")
            i += 1
        elif c in "'\"":
            q = c
            cur.append(c)
        elif c == "#" and (not cur or cur[-1].isspace()):
            while i + 1 < n and text[i + 1] != "\n":
                i += 1
        elif text.startswith("<<", i) and not text.startswith("<<<", i) and HEREDOC.match(text, i):
            m = HEREDOC.match(text, i)
            docs.append((m[3], m[1]))
            i = m.end() - 1
        elif c == "\n":
            end()
            for word, dash in docs:  # skip each heredoc body up to its closing word
                while i < n:
                    j = text.find("\n", i + 1)
                    j = n if j < 0 else j
                    line = text[i + 1:j]
                    i = j
                    if (line.strip() if dash else line.rstrip()) == word:
                        break
            docs = []
        elif c in ";&|()":
            end()
        else:
            cur.append(c)
        i += 1
    end()
    return out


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
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "export"}
SUBCOMMANDS = {"exec", "run", "watch", "x", "dlx"}  # a runner's own subcommand before the script
TAKES_VALUE = {"--tsconfig", "--import", "--require", "-r", "--loader", "--env-file", "--prefix"}  # a script-like value, not the run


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
        if ASSIGN.match(t[i]) or t[i] in KEYWORDS:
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
    # wrapper and runner flags, their values and subcommands (npx -y, npm --prefix w exec, tsx watch) come first;
    # another program's name (npx vitest run a.test.ts, npx tsc) means no script is launched
    rest = t[i + 1:]
    for k, x in enumerate(rest):
        if k and rest[k - 1] in TAKES_VALUE:
            continue
        if SCRIPT.match(x):
            return x
        if re.fullmatch(r"[a-z][\w.-]*", x) and not launcher(x) and x not in SUBCOMMANDS:
            return None
    return None


def script(seg):
    """Basename of the script file a segment launches, or None."""
    p = launched(seg)
    return p and os.path.basename(p)


def fill(seg, env):
    return VAR.sub(lambda m: env.get(m[1] or m[2], m[0]), seg)


def num(v):
    """A finite cap of 0 or more, else None (nan, inf, negative and text are charged as unknown)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x >= 0 else None


class Line(str):
    """A command line from expand(); loop: it runs inside a for/while/until loop; wrapper: it launches a script file
    whose lines carry their own spend cap (so its cap is not counted twice)."""
    loop = wrapper = False


def bare_words(seg):
    t = tokens(seg)
    while t and t[0] in KEYWORDS | {"local", "readonly", "declare", "typeset"}:
        t = t[1:]
    return t


def settle(text, env):
    """The value each NAME=value in the text resolves to, wherever it is (an if or case branch included): numbers
    take the largest, so a cap read from the variable is never under any branch's; a mix of a number and text is
    unknown (left as $NAME, charged as unknown); text only keeps the shell's own order (None)."""
    seen, cur = {}, dict(env)
    for seg in segments(text):
        t = bare_words(fill(seg, cur))
        if t and all(ASSIGN.match(w) for w in t):
            for w in t:
                k, v = w.split("=", 1)
                cur[k] = v
                seen.setdefault(k, []).append(v)
    out = {}
    for k, vs in seen.items():
        nums = [v for v in vs if num(v) is not None]
        out[k] = max(nums, key=num) if len(nums) == len(vs) else "$" + k if nums else None
    return out


def expand(cmd, cwd=".", depth=3, env=None, loop=False):
    """The command's lines, with each shell script file it runs expanded after its launching line (up to depth
    levels), the run's $1.. and the text's NAME=value assignments filled in (settle), and each line inside a loop
    marked."""
    out, env, fixed, inloop = [], dict(env or {}), settle(cmd, env or {}), 0
    for seg in segments(cmd):
        seg = Line(fill(seg, env))
        t = tokens(seg)
        inloop += (t[:1] in (["for"], ["while"], ["until"])) - (t[:1] == ["done"])
        seg.loop = loop or inloop > 0
        w = bare_words(seg)
        if w and all(ASSIGN.match(x) for x in w):
            for x in w:
                k, v = x.split("=", 1)
                env[k] = v if fixed.get(k) is None else fixed[k]
        out.append(seg)
        path = launched(seg)
        path = path if path and path.endswith(".sh") and depth else None
        full = path and os.path.join(cwd, os.path.expanduser(path))
        if full and os.path.isfile(full):
            args = t[t.index(path) + 1:] if path in t else []
            with open(full, encoding="utf-8", errors="replace") as f:
                sub = expand(f.read(), cwd, depth - 1, {str(k + 1): a for k, a in enumerate(args)}, seg.loop)
            seg.wrapper = any(cap_of(x) is not None for x in sub)
            out += sub
    return out


def cap_of(seg):
    """The spend cap (text) a launching line carries, else None; a flag only named (grep, echo "...") is not one.
    A line in a loop runs many times: its cap is unknown."""
    if not script(seg) or getattr(seg, "wrapper", False):
        return None
    t = tokens(seg)
    for k, w in enumerate(t):
        if CAP.match(w):
            return "loop" if getattr(seg, "loop", False) else (
                w.split("=", 1)[1] if "=" in w else (t[k + 1] if k + 1 < len(t) else ""))
    return None


def capped(cmd, cwd="."):
    """A line that runs a script with a spend cap (a grep or commit message naming the flag is not one)."""
    return any(cap_of(s) is not None for s in expand(cmd, cwd))


def spend(cmd, cwd=".", unknown=50.0):
    """USD the command may spend: the sum of the caps on its launching lines; a cap that is not a number after
    filling in variables (set in a loop, read from a file) counts as `unknown`, so it needs approval."""
    caps = [cap_of(s) for s in expand(cmd, cwd)]
    return round(sum(unknown if num(c) is None else num(c) for c in caps if c is not None), 2)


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
    # a bare file name as the command word (`lane_items.py add`) is prose naming the script, not a runnable command
    cmds = [seg for s in spans for seg in segments(s) if script(seg) and not bare_name(seg)]
    return cmds, bare


def bare_name(seg):
    t = [w for w in tokens(seg) if not ASSIGN.match(w)]
    return bool(t) and t[0] == launched(seg) and "/" not in t[0]


def subcommand(seg):
    """The plain word right after the launched script (`lane_items.py add ...` -> add), else None."""
    t, p = tokens(seg), launched(seg)
    k = t.index(p) + 1 if p in t else len(t)
    return t[k] if k < len(t) and re.fullmatch(r"[a-z][a-z-]*", t[k]) else None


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
    alone = [(bare | flags(c), c) for c in mine if flags(c) and (CAP.search(c) or not any_cap)
             and not any(flags(c) < flags(o) for o in mine)]  # a short form of a longer planned command is a mention
    return min([*alone, (set().union(bare, *map(flags, mine)), "all of them joined")], key=lambda r: len(r[0] ^ have))


def check(item, cmd, as_of=None, repo=".", cwd="."):
    """{item, planned, actual, matched, differences}; matched is False when no line runs a planned script."""
    cmds, bare = planned(load_item(item, as_of, cwd))
    repo = git_root(repo)
    actual = expand(cmd, cwd)
    subs = {}
    for c in cmds:
        subs.setdefault(script(c), set()).add(subcommand(c))
    # a line with a subcommand no planned command for its script has (lane_items.py add vs planned waits) is another use
    hit = [s for s in actual if script(s) in subs and (not subcommand(s) or subcommand(s) in subs[script(s)]
                                                       or subs[script(s)] == {None})]
    mine = [c for c in cmds if script(c) in {script(s) for s in hit}]
    have = set().union(*map(flags, hit))
    whole = set().union(bare, *map(flags, mine))
    required, diffs = set(), []
    for line in hit:  # each line against the closest command planned for its script (and subcommand)
        name = script(line)
        plans = [c for c in mine if script(c) == name]
        plans = [c for c in plans if subcommand(c) == subcommand(line)] or plans
        got = flags(line)
        # a bare flag counts for the script whose lines carry it; one found on no line is missing from each
        need, source = closest(plans, bare & got | bare - have, got)
        full = os.path.realpath(os.path.join(cwd, os.path.expanduser(launched(line))))
        if full.startswith(os.path.realpath(repo) + os.sep):  # an outside script's or program's flags are not ours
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
