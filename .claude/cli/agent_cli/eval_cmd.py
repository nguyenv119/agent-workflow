"""`agent-cli eval`: scaffold, run and control-test loop evals, plus the verdict library they use.

A run is WIN only when the entry exits 0 AND its last non-empty stdout line is the sentinel (the
win-condition skill's dual condition); every run leaves evidence/<UTC ts>.log and .json in the eval dir.
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import core, lock, wait
from .core import Exit
from .hook_rules import SENTINEL

EVAL_LIB = Path(os.path.abspath(__file__)).parent / "eval_lib"  # unresolved, like core.CLAUDE_DIR
DIR = ".claude/loop-evals/<epic-id>"
ENTRIES = ("win.sh", "win.py")
# script exit -> verdict; exit 0 is WIN or NO_SENTINEL, anything unlisted (a script's own 4 included) is FAIL.
# TIMEOUT is only the cap firing; ERROR is an entry that could not start.
VERDICTS = {2: "REFUSED", 3: "BLOCKED", 5: "PARTIAL"}
EXITS = {"WIN": Exit.OK, "NO_SENTINEL": Exit.FAIL, "FAIL": Exit.FAIL, "ERROR": Exit.FAIL, "REFUSED": Exit.REFUSED,
         "BLOCKED": Exit.BLOCKED, "TIMEOUT": Exit.TIMEOUT, "PARTIAL": Exit.PARTIAL}
MISSES = ("FAIL", "NO_SENTINEL", "TIMEOUT")  # the verdicts the goal reminder counts
NO_FAIL_CONTROL = "An eval with no fail control has not been tested."
TAIL = 65536  # bytes of stdout read back to find the last line

WIN_SH = """#!/usr/bin/env bash
# Loop eval. Run it with: agent-cli eval run <this dir>   (exit 0 = WIN)
# Only the verdict library prints the WIN sentinel: ok records a check, fail exits 1, win ends a passing run.
# With `agent-cli eval run --only <check>`, EVAL_ONLY names the one check to run and win exits 5 (partial).
source "$(agent-cli eval lib --sh)"

# TODO: replace with a positive assertion on the real outcome (R1: rows landed, a file has content),
# read from the live system. Until edited, count stays 0 and this calls fail, so the scaffold never WINs.
count=0
if [ "$count" -ge 1 ]; then ok "rows landed: $count"; else fail "TODO: no positive assertion yet (count=$count)"; fi

win
"""
WIN_PY = """#!/usr/bin/env python3
# Loop eval. Run it with: agent-cli eval run <this dir>   (exit 0 = WIN)
# Only the verdict library prints the WIN sentinel: ok records a check, fail exits 1, win ends a passing run.
# With `agent-cli eval run --only <check>`, EVAL_ONLY names the one check to run and win exits 5 (partial).
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(subprocess.check_output(["agent-cli", "eval", "lib", "--py"], text=True).strip()))
from verdict import fail, ok, win  # noqa: E402

# TODO: replace with a positive assertion on the real outcome (R1: rows landed, a file has content),
# read from the live system. Until edited, count stays 0 and this calls fail, so the scaffold never WINs.
count = 0
if count >= 1:
    ok(f"rows landed: {count}")
else:
    fail(f"TODO: no positive assertion yet (count={count})")

win()
"""
CONTROLS_README = """# Controls

A control proves the eval discriminates: it runs the eval on a case whose answer is known.

- `fail-<name>`: a case the eval must reject (empty input, a broken assertion). It must NOT print WIN.
- `pass-<name>`: a known-good case. It must print WIN.

Each control is either
- `<name>.env`: KEY=VALUE lines; the eval's entry runs with these variables and CONTROL=<name>, or
- an executable `<name>`: it runs itself, with CONTROL=<name> and EVAL_ENTRY=<path of the entry>.

Both run with the eval dir as cwd. Run them all with `agent-cli eval controls <eval dir>`; it exits 1 naming
any control that behaved wrongly, and 3 when there is no fail control: an eval with no fail control has not
been tested.
"""


def eval_lib(a):
    path = str(EVAL_LIB / ("verdict.sh" if a.sh else "verdict.py"))
    core.out(a, {"path": path}, path)


def register(sub):
    _, es = core.group(sub, "eval", "scaffold, run and control-test loop evals; the verdict library",
                       [f"agent-cli eval run {DIR}", f"agent-cli eval controls {DIR}",
                        'source "$(agent-cli eval lib --sh)"'])
    p = core.subcommand(es, "lib", "print the verdict library path (ok, fail, refuse, blocked, win)",
                        ["agent-cli eval lib --sh", "agent-cli eval lib --py", "agent-cli eval lib --sh --json"])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sh", action="store_true", help="bash library, to source")
    g.add_argument("--py", action="store_true", help="python module, to import")
    p.add_argument("--json", action="store_true", help="one JSON object")
    p.set_defaults(func=eval_lib)

    p = core.subcommand(es, "init", "scaffold win.sh (or win.py) and controls/README.md; never overwrites",
                        [f"agent-cli eval init {DIR}", f"agent-cli eval init {DIR} --lang py --dry-run"])
    p.add_argument("dir")
    p.add_argument("--lang", choices=("sh", "py"), default="sh", help="entry language (default sh)")
    p.add_argument("--dry-run", action="store_true", help="say what would be created, write nothing")
    p.set_defaults(func=init)

    p = core.subcommand(es, "run", "run the fail/pass controls, then the eval; exit 0 only for WIN (exit 0 AND the "
                        "sentinel last), 3 BLOCKED with no fail control or a control that behaved wrongly, 1 fail, no sentinel or entry could not start, 2/3 passed through, 4 cap, 5 partial (--only)",
                        [f"agent-cli eval run {DIR}", f"agent-cli eval run {DIR} --only rows --json",
                         f"agent-cli eval run {DIR} --entry check.py --cap 20m"])
    p.description = ("Runs the entry with the eval dir as cwd and writes evidence/<UTC ts>.log (stdout, then "
                     "stderr) and .json\n{exit, last_line, verdict, duration_s, entry_sha256, git_head} "
                     "(git_head: HEAD of the repo at your cwd, or null; exit is null when the cap fired or the "
                     "entry could not start), plus first_run, entry_changed, bar_changed and bar_changes (plan "
                     "changes to the epic since the first run, from the plan change log). Controls run first; "
                     "--only skips them.\nFrom the second miss in a row after the first run, the epic's goal and "
                     "method print last (--json: field reminder).")
    p.add_argument("dir")
    p.add_argument("--entry", help=f"script in the dir to run (default: the first of {', '.join(ENTRIES)})")
    p.add_argument("--only", metavar="CHECK", help="export EVAL_ONLY=CHECK; the run can then never WIN (exit 5)")
    p.add_argument("--cap", default="60m", help="kill the eval after this long and exit 4 (default 60m)")
    p.add_argument("--json", action="store_true", help="one JSON object")
    lock_args(p)
    p.set_defaults(func=run)

    p = core.subcommand(es, "controls", "run controls/fail-* (must not WIN) and controls/pass-* (must WIN); "
                        "exit 1 naming a mismatch, 3 if there is no fail control",
                        [f"agent-cli eval controls {DIR}", f"agent-cli eval controls {DIR} --json"])
    p.description = CONTROLS_README.split("\n", 2)[2].strip()
    p.add_argument("dir")
    p.add_argument("--entry", help=f"script in the dir to run (default: the first of {', '.join(ENTRIES)})")
    p.add_argument("--cap", default="60m", help="cap per control run, exit 4 at the first one past it (default 60m)")
    p.add_argument("--json", action="store_true", help="one JSON object per control, then a summary")
    lock_args(p)
    p.set_defaults(func=controls)


def lock_args(p):
    p.add_argument("--lock", metavar="NAME", help="hold `agent-cli lock` NAME for the whole run (exit 3 if busy)")
    p.add_argument("--lock-wait", default="0", help="with --lock, wait this long for a busy lock (default 0)")


@contextlib.contextmanager
def held(a, cap, example):
    """Hold lock a.lock (owner: this process) around the block; no --lock, no lock. The lock's cap is
    cap; SIGTERM becomes exit 143 so the eval's process group is killed and the lock released."""
    if not a.lock:
        yield
        return
    lock.check_name(a.lock, example)
    wait_s = core.duration(a.lock_wait, example)
    old = signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        lock.take_waiting(a.lock, os.getpid(), cap, wait_s, f"{example} --lock {a.lock} --lock-wait 30m")
        yield
    finally:
        signal.signal(signal.SIGTERM, old)
        lock.remove_if_owner(a.lock, os.getpid())


def init(a):
    d = Path(a.dir)
    files = [(d / f"win.{a.lang}", WIN_SH if a.lang == "sh" else WIN_PY, 0o755),
             (d / "controls/README.md", CONTROLS_README, 0o644)]
    for path, text, mode in files:
        if path.exists():
            print(f"exists: {path}")
        elif a.dry_run:
            print(f"would create: {path}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
            print(f"created: {path}")
    return Exit.OK


def resolve(a, example):
    """(eval dir, entry path, argv to run it); dies with exit 2 when either is missing."""
    d = Path(a.dir)
    if not d.is_dir():
        core.die(Exit.REFUSED, f"no eval dir {d}", example)
    names = [a.entry] if a.entry else ENTRIES
    entry = next((d / n for n in names if (d / n).is_file()), None)
    if entry is None:
        core.die(Exit.REFUSED, f"no entry {' or '.join(names)} in {d}", f"agent-cli eval init {d}")
    entry = entry.resolve()
    runner = [sys.executable] if entry.suffix == ".py" else ["bash"] if entry.suffix == ".sh" else []
    if not runner and not os.access(entry, os.X_OK):
        core.die(Exit.REFUSED, f"entry {entry} is not executable and is not .sh or .py", f"chmod +x {entry}")
    return d, entry, runner + [str(entry)]


def verdict(code, last, only):
    """The verdict for exit code (None = the cap fired) and last non-empty stdout line; see VERDICTS."""
    if code is None:
        return "TIMEOUT"
    if code == 0 and last == SENTINEL:
        return "PARTIAL" if only else "WIN"  # a partial run can never WIN, even with a hand-printed sentinel
    return "NO_SENTINEL" if code == 0 else VERDICTS.get(code, "FAIL")


def evidence_paths(d, suffix=""):
    """(log, json) at evidence/<UTC ts><suffix>, numbered -2, -3... so a run never overwrites another's."""
    ev = d / "evidence"
    ev.mkdir(exist_ok=True)
    base = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + suffix
    n = 1
    while True:
        stem = str(ev / (base if n == 1 else f"{base}-{n}"))
        try:
            with open(stem + ".log", "x"):
                return Path(stem + ".log"), Path(stem + ".json")
        except FileExistsError:
            n += 1


def execute(d, entry, argv, cap, extra_env, only=None, control=None, control_file=None):
    """Run one eval (or control) with evidence; returns the evidence record plus its path.

    An argv that cannot start (OSError: no shebang, not executable) is verdict ERROR, exit null, still with evidence.
    control_file: an executable control's path, hashed into control_sha256.
    """
    env = core.child_env(drop=("EVAL_ONLY", "CONTROL", "EVAL_ENTRY"))
    env.update(extra_env)
    if only:
        env["EVAL_ONLY"] = only
    log_path, json_path = evidence_paths(d, f"-{control}" if control else "")
    start = time.monotonic()
    error = None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        for f in (out, err):  # append only: a check's `tee /dev/stderr` opens the file again, and later output must follow it
            fcntl.fcntl(f, fcntl.F_SETFL, fcntl.fcntl(f, fcntl.F_GETFL) | os.O_APPEND)
        try:
            code = wait.run_capped(argv, cap, stdout=out, stderr=err, cwd=str(d), env=env)
        except OSError as e:
            code, error = None, f"could not start {argv[0]}: {e}"
        duration = round(time.monotonic() - start, 1)
        out.seek(0, os.SEEK_END)
        out.seek(max(0, out.tell() - TAIL))
        lines = [ln for ln in out.read().decode(errors="replace").splitlines() if ln.strip()]
        with open(log_path, "wb") as log:
            for f, head in ((out, b""), (err, b"--- stderr ---\n")):
                if not f.seek(0, os.SEEK_END):
                    continue
                f.seek(-1, os.SEEK_END)
                newline = f.read(1) == b"\n"
                f.seek(0)
                log.write(head)
                shutil.copyfileobj(f, log)
                if not newline:
                    log.write(b"\n")
            if error:
                log.write(f"--- error ---\n{error}\n".encode())
    last = lines[-1].rstrip("\r\n") if lines else ""
    rec = {"exit": code, "last_line": last, "verdict": "ERROR" if error else verdict(code, last, only),
           "duration_s": float(duration), "entry_sha256": hashlib.sha256(entry.read_bytes()).hexdigest(),
           "git_head": core.git("rev-parse", "HEAD", check=False, timeout=10)}
    if error:
        rec["error"] = error
    if control:
        rec["control"] = control
    if control_file:
        rec["control_sha256"] = hashlib.sha256(Path(control_file).read_bytes()).hexdigest()
    if only:
        rec["only"] = only
    json_path.write_text(json.dumps(rec, indent=2) + "\n")
    return rec, json_path


def run(a):
    example = f"agent-cli eval run {DIR}"
    cap = core.duration(a.cap, example)
    if a.only is not None and not a.only.strip():
        core.die(Exit.REFUSED, "--only needs a check name", f"agent-cli eval run {DIR} --only rows")
    d, entry, argv = resolve(a, example)
    found = [] if a.only else fail_pass_controls(d)  # a partial run can never WIN, so it needs no controls
    if not a.only and not any(name.startswith("fail-") for name, _, _ in found):
        core.emit({"dir": str(d), "verdict": "BLOCKED", "reason": f"no fail-* control in {d / 'controls'}. "
                   f"{NO_FAIL_CONTROL}", "example": f"printf 'INPUT=empty\\n' > {d / 'controls/fail-empty.env'}"},
                  a.json)
        return Exit.BLOCKED
    first = first_run(d)
    with held(a, (cap + 60) * (len(found) + 1), example):
        if found:
            rc = run_controls(a, d, entry, argv, cap, found)
            if rc != Exit.OK:
                core.emit({"dir": str(d), "verdict": "TIMEOUT" if rc == Exit.TIMEOUT else "BLOCKED",
                           "reason": "a control behaved wrongly, so a WIN here would prove nothing"}, a.json)
                return rc if rc == Exit.TIMEOUT else Exit.BLOCKED
        rec, path = execute(d, entry, argv, cap, {}, only=a.only)
    text = None
    if not a.only:
        rec.update(bar_record(d, first, rec["entry_sha256"]))
        path.write_text(json.dumps(rec, indent=2) + "\n")
        text = reminder(d) if rec["verdict"] in MISSES else None
    core.emit({"dir": str(d), "verdict": rec["verdict"], "exit": rec["exit"], "duration_s": rec["duration_s"],
               "entry_sha256": rec["entry_sha256"], "bar_changed": rec.get("bar_changed"),
               "evidence": str(path), **({"reminder": text} if text and a.json else {})}, a.json)
    if text and not a.json:
        with contextlib.suppress(UnicodeError):  # a stdout that cannot show the epic's words
            print(text)
    return EXITS[rec["verdict"]]


def fail_pass_controls(d):
    return [c for c in find_controls(d) if c[0].startswith(("fail-", "pass-"))]


def full_runs(d):
    """[(UTC datetime, record)] of the eval's stored full runs (no control, no --only), oldest first; a file that
    is not a readable run record is skipped."""
    runs = []
    for f in (d / "evidence").glob("*.json"):
        name = re.fullmatch(r"(\d{8}T\d{6}Z)(?:-(\d+))?\.json", f.name)  # evidence_paths' names
        try:
            ts = datetime.datetime.strptime(name[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
            rec = json.loads(f.read_text())
        except (TypeError, OSError, ValueError, RecursionError):  # TypeError: another name, so no match
            continue
        if isinstance(rec, dict) and not rec.get("control") and not rec.get("only"):
            runs.append((ts, int(name[2] or 1), rec))
    return [(ts, rec) for ts, _, rec in sorted(runs, key=lambda r: r[:2])]


def first_run(d):
    """(UTC datetime, entry_sha256) of the eval's earliest full run, or None."""
    return next(((ts, rec.get("entry_sha256")) for ts, rec in full_runs(d)), None)


def misses_in_a_row(runs):
    """Misses since the last WIN in full_runs' list, the first run left out; other verdicts neither count nor stop."""
    n = 0
    for _, rec in reversed(runs[1:]):
        if rec.get("verdict") == "WIN":
            break
        n += rec.get("verdict") in MISSES
    return n


def reminder(d):
    """The epic's goal and method to print after a second miss in a row, or None. It never raises: the run's
    result must not depend on it."""
    try:
        m = misses_in_a_row(full_runs(d))
        if m < 2:
            return None
        home = d.resolve()
        epic = home.parents[1].name if home.parent.name == "items" else home.name
        description, notes = epic_text(home, epic)
        intent = re.search(r"^## Intent\b[^\n]*(.*?)(?=^## |\Z)", description, re.M | re.S)
        goal = cut(intent[1]) if intent else ""
        if not goal:
            line = re.search(r"^Goal[^:\n]*:(.*)", description, re.M)
            goal = cut(line[1]) if line else ""
        methods = re.findall(r"^Method:(.*\S.*)", f"{description}\n{notes}", re.M)
        return "\n".join([f"This check has missed {m} times in a row since its first run.",
                          *([f"Epic goal ({epic}): {goal}"] if goal else []),
                          *([f"Method: {cut(methods[-1])}"] if methods else []),
                          "Go back to the agreed goal and method. Remove what you added before adding anything new."])
    except Exception:
        return None


def epic_text(home, epic):
    """(description, notes) of the epic from the first folder whose bd knows it, else two empty strings: the
    current one, then the project's subfolders, since checks are often started one folder too high."""
    project = next((p.parent for p in home.parents if p.name == ".claude"), None)
    for cwd in [Path("."), *(sorted(b.parent for b in project.glob("*/.beads")) if project else [])]:
        try:
            r = subprocess.run(["bd", "show", epic, "--json"], cwd=cwd, env=core.child_env(), timeout=10,
                               stdin=subprocess.DEVNULL, capture_output=True)
            item = json.loads(r.stdout)[0]
            if item["id"] == epic:  # bd also answers part of an id, with some other item
                return str(item.get("description") or ""), str(item.get("notes") or "")
        except Exception:  # no bd, no answer, or not an item: try the next folder
            continue
    return "", ""


def cut(text, limit=300):
    """text on one line, at most limit bytes of UTF-8 including the ` ...` that marks a cut."""
    raw = " ".join(text.split()).encode(errors="replace")
    return (raw if len(raw) <= limit else raw[:limit - 4] + b" ...").decode(errors="ignore")


def bar_record(d, first, entry_sha):
    """Did the bar move since the first run? Plan changes to the eval's epic (dir name) or its children, read
    from the change log plan_edit_guard writes, plus whether the entry script changed."""
    if first is None:
        return {"first_run": None, "bar_changed": False, "bar_changes": []}
    since, first_sha = first
    epic = d.resolve().name
    log = Path(os.environ.get("PLAN_CHANGES_LOG") or os.path.expanduser("~/.claude/mods/lanes/plan_changes.jsonl"))
    rows = []
    for line in log.read_text().splitlines() if log.is_file() else []:
        try:
            row = json.loads(line)
            when = datetime.datetime.strptime(row["time"], "%Y-%m-%dT%H:%M:%S%z")
        except (ValueError, KeyError, TypeError):
            continue
        item = str(row.get("item") or "")
        if (item == epic or item.startswith(epic + ".")) and when >= since:
            rows.append(row)
    return {"first_run": since.strftime("%Y%m%dT%H%M%SZ"), "first_entry_sha256": first_sha,
            "entry_changed": first_sha != entry_sha, "bar_changed": bool(rows) or first_sha != entry_sha,
            "bar_changes": rows}


def find_controls(d):
    """[(name, path, kind)] for each *.env or executable file in d/controls, kind 'env' or 'exec'."""
    out = []
    cdir = d / "controls"
    for f in sorted(cdir.iterdir()) if cdir.is_dir() else []:
        if f.is_file() and f.suffix == ".env":
            out.append((f.stem, f, "env"))
        elif f.is_file() and os.access(f, os.X_OK):
            out.append((f.name, f, "exec"))
    return out


def env_file(path):
    """KEY=VALUE lines of a .env control (blank and # lines skipped, one layer of quotes dropped)."""
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip().removeprefix("export ").strip()] = v
    return out


def controls(a):
    example = f"agent-cli eval controls {DIR}"
    cap = core.duration(a.cap, example)
    d, entry, argv = resolve(a, example)
    found = fail_pass_controls(d)
    if not any(name.startswith("fail-") for name, _, _ in found):
        core.die(Exit.BLOCKED, f"no fail-* control in {d / 'controls'}. {NO_FAIL_CONTROL} (win-condition skill)",
                 f"printf 'INPUT=empty\\n' > {d / 'controls/fail-empty-input.env'}")
    with held(a, (cap + 60) * len(found), example):
        return run_controls(a, d, entry, argv, cap, found)


def run_controls(a, d, entry, argv, cap, found):
    mismatched = []
    for name, path, kind in found:
        extra = {"CONTROL": name}
        if kind == "env":
            extra = {**env_file(path), **extra}
            cmd, control_file = argv, None
        else:
            extra["EVAL_ENTRY"] = str(entry)
            control_file = path.resolve()
            cmd = [str(control_file)]
        rec, ev = execute(d, entry, cmd, cap, extra, control=name, control_file=control_file)
        if rec["verdict"] == "TIMEOUT":  # only the cap firing stops the run early
            core.emit({"control": name, "verdict": "TIMEOUT", "evidence": str(ev)}, a.json)
            return Exit.TIMEOUT
        won, want = rec["verdict"] == "WIN", name.startswith("pass-")
        broken = rec["verdict"] == "ERROR"  # a control that could not start tested nothing
        good = won == want and not broken
        if not good:
            mismatched.append(name)
        if a.json:
            print(json.dumps({"control": name, "win": won, "ok": good, "verdict": rec["verdict"],
                              "evidence": str(ev)}))
        else:
            note = ("ok" if good else f"ERROR: {rec['error']}" if broken
                    else "MISMATCH: a fail control must not WIN" if won else "MISMATCH: a pass control must WIN")
            print(f"{name}: {'WIN' if won else 'no WIN'} ({note})")
    ok = len(found) - len(mismatched)
    if a.json:
        print(json.dumps({"controls": len(found), "ok": ok, "mismatched": mismatched}))
    else:
        print(f"controls: {ok}/{len(found)}" + (f"  mismatched: {', '.join(mismatched)}" if mismatched else ""))
    return Exit.FAIL if mismatched else Exit.OK
