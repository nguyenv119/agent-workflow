"""Tests for `agent-cli run check` and the run_plan_guard.py hook: a fake `bd` on PATH serving a fixture item,
a real git repo whose origin/main is the merged code."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import CLAUDE

HOOK = CLAUDE / "hooks" / "run_plan_guard.py"


def rc():
    """agent_cli.run_check, imported without leaving the cli folder on sys.path."""
    with mock.patch.object(sys, "path", [str(CLAUDE / "cli"), *sys.path]):
        from agent_cli import run_check
    return run_check
BIN = CLAUDE / "bin" / "agent-cli"
DESC = ("Run it as `npx tsx scripts/score.ts --set <s> --fresh --max-usd 5 --json`, wrapped in "
        "`agent-cli lock acquire slots --slots 4` and with `--fresh` on.")
OLD = "Run it as `npx tsx scripts/score.ts --set <s> --max-usd 5`."
FAKE_BD = r"""#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_BD_DIR"]
a = sys.argv[1:]
if os.environ.get("BD_NEEDS") and not os.getcwd().startswith(os.environ["BD_NEEDS"]):
    sys.exit("bd: no beads database here")
if os.path.exists(os.path.join(d, "nodb")):
    sys.exit("Error: no beads database found")
if os.path.exists(os.path.join(d, "down")):
    sys.exit("bd: database unreachable")
item = json.load(open(os.path.join(d, "item.json")))
if a[0] in ("show", "history") and a[1] != item["id"]:
    sys.exit(f"Issue {a[1]} not found")
if a[0] == "show":
    print(json.dumps([item]))
elif a[0] == "list":
    print(json.dumps([item]))
elif a[0] == "history":
    print(json.dumps([{"CommitDate": "2026-12-05T13:00:00Z", "Issue": item},
                      {"CommitDate": "2026-12-05T11:00:00Z", "Issue": dict(item, description=os.environ["OLD"])}]))
elif a[0] == "update":
    open(os.path.join(d, "notes.log"), "a").write(a[a.index("--append-notes") + 1] + "\n")
"""


class RunCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "bd").write_text(FAKE_BD)
        (self.tmp / "bin" / "bd").chmod(0o755)
        (self.tmp / "item.json").write_text(json.dumps(
            {"id": "proj-7", "status": "in_progress", "description": DESC, "acceptance_criteria": ""}))
        self.repo = self.tmp / "repo"
        g = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)
        self.repo.mkdir()
        g("init", "-q", "-b", "main")
        (self.repo / "score.ts").write_text('opts("--set", "--max-usd", "--json")\n')
        g("add", ".")
        g("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
        g("update-ref", "refs/remotes/origin/main", "HEAD")
        self.env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}", FAKE_BD_DIR=str(self.tmp),
                        OLD=OLD, HOME=str(self.tmp), PYTHONDONTWRITEBYTECODE="1")
        for k in ("RUN_CHECK_STATE", "RUN_CHECK_ITEM", "RUN_CHECK_ACCEPT", "RUN_CHECK_ROUTE", "RUN_CHECK_DIR", "BD_NEEDS", "RUN_CHECK_SPEND_LIMIT", "RUN_CHECK_WARN"):
            self.env.pop(k, None)

    def cli(self, *cmd, extra=()):
        r = subprocess.run([sys.executable, str(BIN), "run", "check", "proj-7", "--json", *extra, "--", *cmd],
                           capture_output=True, text=True, cwd=self.repo, env=self.env)
        return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else r.stderr)

    def hook(self, command, cwd=None):
        r = subprocess.run([sys.executable, str(HOOK)], capture_output=True, text=True, env=self.env,
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                                             "cwd": str(cwd or self.repo)}))
        return r.returncode, r.stderr + r.stdout  # an allowed run's warning is stdout JSON

    def notes(self):
        p = self.tmp / "notes.log"
        return p.read_text() if p.exists() else ""

    def test_script_file_expanded_and_every_difference_named(self):
        """A wrapper script is read one level; missing, extra and not-in-code flags are all named; lock line ignored."""
        (self.repo / "go.sh").write_text("agent-cli lock acquire slots --pid $$\n"
                                         "npx tsx scripts/score.ts --set $1 --max-usd $2 --dry --out x  # run\n")
        code, r = self.cli("bash", "go.sh", "a", "5", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(r["differences"], ["--fresh missing from the command", "--json missing from the command",
                                            "--dry extra (in no planned command)",
                                            "--out extra (in no planned command)",
                                            "--fresh absent from merged code"])

    def test_matching_command_exits_0(self):
        """Every required flag (span flags plus bare flag spans) present: exit 0, no differences."""
        (self.repo / "score.ts").write_text("--set --max-usd --json --fresh\n")
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit",
                        "-qam", "y"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        code, r = self.cli("npx tsx scripts/score.ts --set a --fresh --max-usd 5 --json")
        self.assertEqual((code, r["differences"]), (0, []))

    def test_as_of_reads_the_older_snapshot(self):
        """--as-of picks the last history snapshot at or before T (UTC): the older plan has no --json or --fresh."""
        code, r = self.cli("npx tsx scripts/score.ts --set a --max-usd 5", extra=("--as-of", "2026-12-05 12:03:00"))
        self.assertEqual((code, r["differences"]), (0, []))

    def test_bd_down_blocks(self):
        (self.tmp / "down").write_text("")
        code, err = self.cli("npx tsx scripts/score.ts --max-usd 5")
        self.assertEqual(code, 3)
        self.assertIn("unreachable", err)

    def test_hook_refuses_capped_run_missing_a_flag(self):
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5 --json")
        self.assertEqual(code, 2)
        self.assertIn("--fresh missing from the command", err)
        self.assertEqual(self.notes(), "")

    def test_hook_runs_bd_in_the_cd_target(self):
        """From a folder with no beads db, a leading `cd <repo>` is where bd runs: the item-specific answer."""
        self.env["BD_NEEDS"] = str(self.repo)
        code, err = self.hook(f"cd {self.repo} && npx tsx scripts/score.ts --set a --max-usd 5 --json", cwd=self.tmp)
        self.assertEqual(code, 2)
        self.assertIn("--fresh missing from the command", err)
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5 --json", cwd=self.tmp)
        self.assertIn("could not run", err)

    def test_hook_outside_a_checkout_uses_run_check_dir(self):
        """Event cwd outside any git checkout and no cd: $RUN_CHECK_DIR is where bd and git run."""
        self.env.update(BD_NEEDS=str(self.repo), RUN_CHECK_DIR=str(self.repo))
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5 --json", cwd=self.tmp)
        self.assertEqual(code, 2)
        self.assertIn("--fresh missing from the command", err)
        self.env["RUN_CHECK_DIR"] = "repo"  # relative: under the event cwd
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5 --json", cwd=self.tmp)
        self.assertIn("--fresh missing from the command", err)

    def test_hook_accept_switch_is_ignored(self):
        """No run-anyway: RUN_CHECK_ACCEPT (command or env) still refuses, writes no note, and names the route."""
        self.env["RUN_CHECK_ACCEPT"] = "env gap"
        code, err = self.hook("RUN_CHECK_ACCEPT='known gap' npx tsx scripts/score.ts --set a --max-usd 5 --json")
        self.assertEqual(code, 2)
        self.assertIn("proj-7", err)
        self.assertIn("--fresh missing from the command", err)
        self.assertIn("no override", err)
        self.assertIn("suggest the plan change to whoever owns the plan", err)
        self.assertEqual(self.notes(), "")
        self.env["RUN_CHECK_ROUTE"] = "message the plan owner"
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5 --json")
        self.assertEqual(code, 2)
        self.assertIn("message the plan owner", err)

    def test_hook_leaves_ordinary_commands_alone(self):
        """No planned script run (a time cap or a flag named in grep is no run): untouched, even with bd down."""
        (self.tmp / "down").write_text("")
        for c in ("agent-cli wait --until 'true' --cap 30m", "grep -n -- --max-usd README.md", "python3 other.py",
                  "npx tsx scripts/score.ts --set a"):
            self.assertEqual(self.hook(c), (0, ""))

    def test_hook_refuses_uncapped_planned_script_missing_a_flag(self):
        """Any run of a planned script is checked, cap or not; an unplanned uncapped script is not."""
        code, err = self.hook("npx tsx scripts/score.ts --set a --json")
        self.assertEqual(code, 2)
        self.assertIn("--fresh missing from the command", err)
        self.assertEqual(self.hook("python3 other.py --set a"), (0, ""))

    def test_reading_or_naming_a_planned_script_is_not_a_run(self):
        """grep/sed/wc/ls/bd show naming score.ts (or a .sh holding a run) are allowed; launches are still checked."""
        (self.repo / "go.sh").write_text("npx tsx scripts/score.ts --set a\n")
        for c in ("grep -n opts scripts/score.ts", "sed -n 1,20p scripts/score.ts && wc -l scripts/score.ts",
                  "ls scripts/score.ts", "bd show proj-7 | grep score.ts", "sed -n 1p go.sh"):
            self.assertEqual(self.hook(c), (0, ""), c)
        for c in ("npx tsx scripts/score.ts --set a", "tool env exec --worktree w -- npx tsx scripts/score.ts",
                  "bash go.sh", "./go.sh", "X=1 timeout 30m node --import tsx scripts/score.ts"):
            self.assertEqual(self.hook(c)[0], 2, c)

    def test_script_names_only_launched_files(self):
        script = rc().script
        for c, want in (("npx tsx a/b.ts --x", "b.ts"), ("python3 x.py", "x.py"), ("./x.sh", "x.sh"),
                        ("bash x.sh 1", "x.sh"), ("npm exec tsx a.ts", "a.ts"), ("git diff -- a.ts", None), ("bash x.sh -- npx y", "x.sh"),
                        ("agent-cli box run --cap 5m -- bash r.sh", "r.sh"), ("grep -n foo a.ts", None),
                        ("sed -n 1p a.ts", None), ("bd show x a.ts", None), ("bash -c 'sed -n 1p a.sh'", None),
                        ("npx -y tsx a.ts", "a.ts"), ("nice -n 10 node a.js", "a.js"),
                        ("timeout -s KILL 5 node a.js", "a.js"), ("npm --prefix web exec tsx a.ts", "a.ts"),
                        ("tsx watch a.ts", "a.ts"), ("uv run python a.py", "a.py"), (". a.sh", "a.sh"),
                        ("node --import ./reg.mjs a.ts", "a.ts"), ("npx jest a.test.ts", None),
                        ("yarn exec tsc -p a.ts", None), ("do bash x.sh", "x.sh"), ("export A=1 B=2", None)):
            self.assertEqual(script(c), want, c)

    def plan(self, desc, code):
        (self.tmp / "item.json").write_text(json.dumps(
            {"id": "proj-7", "status": "in_progress", "description": desc, "acceptance_criteria": ""}))
        (self.repo / "score.ts").write_text(code + "\n")
        g = lambda *a: subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t", *a],
                                      check=True, capture_output=True)
        g("commit", "-qam", "plan")
        g("update-ref", "refs/remotes/origin/main", "HEAD")

    def test_item_with_two_planned_commands_passes_either_one(self):
        """An ask run and a grade-only run of one script: each planned command passes as written, all flags joined
        still pass, and a mix is refused with the differences from the closest planned command."""
        ask = "npx tsx scripts/score.ts --set a --only r1 --out d --max-usd 9 --json"
        grade = "npx tsx scripts/score.ts --set a --rescore d --max-usd 4 --json"
        self.plan(f"Ask with `{ask}`, then grade with `{grade}`.", "--set --only --out --rescore --max-usd --json")
        for c in (ask, grade, ask + " --rescore d"):
            self.assertEqual(self.hook(c), (0, ""), c)
            self.assertEqual(self.cli(c)[0], 0, c)
        code, err = self.hook("npx tsx scripts/score.ts --set a --rescore d --out e --max-usd 4 --json")
        self.assertEqual(code, 2)
        self.assertIn("--out extra (not in the closest planned command)", err)
        self.assertIn(f"closest planned command for score.ts: {grade}", err)
        self.assertNotIn("--only missing", err)
        code, err = self.hook("npx tsx scripts/score.ts --set a --rescore d --json")
        self.assertEqual(code, 2)
        self.assertIn("--max-usd missing from the command", err)

    def test_two_planned_scripts_in_one_command_are_each_checked(self):
        """One script run as planned does not cover a second planned script run without its flags or cap."""
        a, b = "npx tsx scripts/score.ts --set a --max-usd 5", "npx tsx scripts/grade.ts --y --max-usd 3"
        self.plan(f"Run `{a}` then `{b}`.", "--set --max-usd --y")
        self.assertEqual(self.hook(f"{a} && {b}"), (0, ""))
        for second in ("npx tsx scripts/grade.ts", "npx tsx scripts/grade.ts --y"):
            code, err = self.hook(f"{a} && {second}")
            self.assertEqual(code, 2, second)
            self.assertIn("--max-usd missing from the command", err)

    def test_script_mention_or_uncapped_span_is_not_a_command_of_its_own(self):
        """The plan naming the script, or showing it without the spend cap, never lets a run without the cap through."""
        self.plan("Run `npx tsx scripts/score.ts --set a --max-usd 5`; see `scripts/score.ts`, `npx tsx scripts/score.ts` "
                  "and the dry form `npx tsx scripts/score.ts --set a`.", "--set --max-usd")
        self.assertEqual(self.hook("npx tsx scripts/score.ts --set a --max-usd 5"), (0, ""))
        for c in ("npx tsx scripts/score.ts", "npx tsx scripts/score.ts --set a"):
            code, err = self.hook(c)
            self.assertEqual(code, 2, c)
            self.assertIn("--max-usd missing from the command", err)

    def test_hook_refuses_capped_run_matching_no_item(self):
        code, err = self.hook("python3 other.py --max-usd 3")
        self.assertEqual(code, 2)
        self.assertIn("RUN_CHECK_ITEM=<id>", err)
        self.assertEqual(self.hook("RUN_CHECK_ACCEPT=why python3 other.py --max-usd 3")[0], 2)

    def test_hook_cap_inside_script_file_and_fault_passes_with_warning(self):
        """A cap only inside the script file counts; bd down lets the capped run go ahead with a printed warning."""
        (self.repo / "go.sh").write_text("npx tsx scripts/score.ts --max-usd 5\n")
        (self.tmp / "down").write_text("")
        r = subprocess.run([sys.executable, str(HOOK)], capture_output=True, text=True, env=self.env, input=json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "bash go.sh"}, "cwd": str(self.repo)}))
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)  # stdout JSON: the model sees it (stderr on exit 0 it does not)
        self.assertIn("warning: run check could not run", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertIn("warning", out["systemMessage"])

    def test_unknown_item_is_refused_by_name(self):
        """bd's own `Issue <id> not found` refuses a named item by id; a missing database is a fault, not an
        unknown id, so the capped run passes with the warning."""
        code, err = self.hook("RUN_CHECK_ITEM=proj-zz npx tsx scripts/score.ts --set a --fresh --max-usd 5 --json")
        self.assertEqual(code, 2)
        self.assertIn("no work item proj-zz; file it or fix the id", err)
        (self.tmp / "nodb").write_text("")
        code, err = self.hook("RUN_CHECK_ITEM=proj-zz npx tsx scripts/score.ts --max-usd 5")
        self.assertEqual(code, 0)
        self.assertNotIn("no work item", err)

    def test_quoted_and_heredoc_mentions_are_not_launches(self):
        """Prose naming --max-usd, RUN_CHECK_ITEM= or `npx tsx x.ts` in a heredoc or quotes runs nothing."""
        self.plan("Run `npx tsx scripts/x.ts --set a --max-usd 5`.", "--set --max-usd")
        for c in ("cat > note.md <<'EOF'\nrun npx tsx scripts/x.ts --max-usd 9\nRUN_CHECK_ITEM=proj-zz\nEOF\necho done",
                  "cat <<-EOF > n.md\n\tnpx tsx x.ts --max-usd 3; RUN_CHECK_ITEM=proj-zz\n\tEOF",
                  'echo "npx tsx x.ts --max-usd 5; RUN_CHECK_ITEM=proj-zz" && git commit -m \'npx tsx x.ts --max-usd 2\'',
                  "bd update proj-7 --notes 'RUN_CHECK_ITEM=proj-zz npx tsx scripts/x.ts --max-usd 70'"):
            self.assertEqual(self.hook(c), (0, ""), c)
        self.assertFalse((self.tmp / ".claude" / "run-check").exists())
        # after a heredoc the real launch is still judged; a quoted RUN_CHECK_ITEM names nothing
        code, err = self.hook("cat > n.md <<EOF\nRUN_CHECK_ITEM=proj-zz\nEOF\nnpx tsx scripts/x.ts --max-usd 5")
        self.assertEqual(code, 2)
        self.assertIn("--set missing from the command", err)
        self.assertNotIn("proj-zz", err)

    def test_lines_running_one_script_are_judged_each_and_short_capped_form_is_a_mention(self):
        """PR 169 limits: two lines of one script never pool flags; a short capped form does not stand alone."""
        full = "npx tsx scripts/score.ts --set a --json --max-usd 5"
        self.plan(f"Run `{full}`; in short `npx tsx scripts/score.ts --max-usd 5`.", "--set --json --max-usd")
        self.assertEqual(self.hook(full), (0, ""))
        code, err = self.hook("npx tsx scripts/score.ts --max-usd 5")
        self.assertEqual(code, 2)
        self.assertIn("--set missing from the command", err)
        code, err = self.hook("npx tsx scripts/score.ts --set a --max-usd 5; npx tsx scripts/score.ts --json --max-usd 5")
        self.assertEqual(code, 2)
        self.assertIn("--json missing from the command", err)

    def test_bookkeeping_subcommand_and_prose_span_are_not_the_planned_command(self):
        """`lane_items.py add --needs-long` (prose span, other subcommand) runs freely, direct or in a wrapper."""
        self.plan("Rows via `lane_items.py add --needs-long`; check `python3 hooks/lane_items.py waits --json`.",
                  "--needs-long --json")
        run = "python3 hooks/lane_items.py add --needs-long --work-item proj-7 --lane 6"
        (self.repo / "w.sh").write_text(run + "\n")
        for c in (run, "bash w.sh"):
            self.assertEqual(self.hook(c), (0, ""), c)
        self.assertEqual(self.hook("python3 hooks/lane_items.py waits")[0], 2)

    def ledger(self):
        return json.loads((self.tmp / ".claude" / "run-check" / "spend" / "proj-7.json").read_text())

    RUN = "npx tsx scripts/score.ts --set a --fresh --max-usd {} --json"

    def test_spend_adds_up_per_item_and_refuses_the_crossing_launch(self):
        """Caps (read through nested scripts and $1) add up; the launch reaching $50 is refused with the ask-Long text
        and charges nothing; a cap that is no number counts as the whole limit."""
        self.plan(DESC, "--set --fresh --max-usd --json")
        (self.repo / "one.sh").write_text("U=$1\n" + self.RUN.format("$U") + "\n")
        (self.repo / "all.sh").write_text("D=.\nbash $D/one.sh 20 &\nbash $D/one.sh 15 & wait\n")
        self.assertEqual(self.hook("bash all.sh"), (0, ""))
        self.assertEqual(self.ledger()["total_usd"], 35)
        code, err = self.hook("bash one.sh 15")
        self.assertEqual(code, 2)
        self.assertIn("Ask Long in chat whether proj-7 may spend up to $50;", err)
        self.assertEqual(self.ledger()["total_usd"], 35)
        self.assertEqual(self.hook(self.RUN.format(14.5)), (0, ""))  # 49.5 still under
        code, err = self.hook("bash one.sh $(cat n)")
        self.assertEqual(code, 2)
        self.assertIn("may spend up to $99.5;", err)

    def test_spend_limit_inf_allows_and_still_ledgers(self):
        """RUN_CHECK_SPEND_LIMIT=inf: a $100 cap run starts and is still recorded in the ledger."""
        self.plan(DESC, "--set --fresh --max-usd --json")
        self.env["RUN_CHECK_SPEND_LIMIT"] = "inf"
        self.assertEqual(self.hook(self.RUN.format(100)), (0, ""))
        self.assertEqual(self.ledger()["total_usd"], 100)

    def test_warn_mode_lets_a_refused_run_start_with_a_warning(self):
        """RUN_CHECK_WARN=1: the launch crossing $50 starts, is ledgered, and the ask-Long text comes back as a
        warning; a run that differs from its plan also starts with a warning."""
        self.plan(DESC, "--set --fresh --max-usd --json")
        self.env["RUN_CHECK_WARN"] = "1"
        self.assertEqual(self.hook(self.RUN.format(45)), (0, ""))
        code, out = self.hook(self.RUN.format(10))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (not refused): spend limit", out)
        self.assertEqual(self.ledger()["total_usd"], 55)
        code, out = self.hook("npx tsx score.ts --max-usd 1")
        self.assertEqual(code, 0)
        self.assertIn("WARNING (not refused): this command differs from the plan of", out)
        self.assertNotIn("coordinator", out)

    def test_longs_approval_lets_the_run_over_50_start(self):
        """An approval line (any case) at or over the new total lets the run start; past it, refused again."""
        self.plan(DESC, "--set --fresh --max-usd --json")
        self.assertEqual(self.hook(self.RUN.format(45)), (0, ""))
        self.assertEqual(self.hook(self.RUN.format(10))[0], 2)
        log = self.tmp / ".claude" / "approvals" / "spend.log"
        log.parent.mkdir(parents=True)
        log.write_text("2026-12-06T21:00:00+00:00\tapprove spend PROJ-7 60\tsid\ttyped\napprove spend proj-77 900\n")
        self.assertEqual(self.hook(self.RUN.format(10)), (0, ""))  # 55 <= 60
        code, err = self.hook(self.RUN.format(5.5))
        self.assertEqual(code, 2)
        self.assertIn("may spend up to $60.5;", err)

    def test_longs_chat_yes_lets_the_crossing_run_start(self):
        """Long, 8 Dec: after his yes in chat the agent reruns with SPEND_YES; the run starts and the ledger keeps it."""
        self.plan(DESC, "--set --fresh --max-usd --json")
        self.assertEqual(self.hook(self.RUN.format(45)), (0, ""))
        self.assertEqual(self.hook(self.RUN.format(10))[0], 2)
        self.assertEqual(self.hook("SPEND_YES='yes go' " + self.RUN.format(10)), (0, ""))
        led = self.ledger()
        self.assertEqual((led["total_usd"], led["launches"][-1]["yes"]), (55, "yes go"))
        self.assertNotIn("yes", led["launches"][0])

    def test_spend_sums_shell_split_caps(self):
        """Caps sum across lines and nested scripts; a variable takes its largest value from any branch (never
        under); a capped launch in a loop, or a cap that is nan, inf, negative or text, is charged $50."""
        spend, segments = rc().spend, rc().segments
        (self.repo / "sw.sh").write_text("N=$1; U=$2; [ $N = b ] && U=4\n"
                                         "if [ $N = c ]; then U=9; fi\ncase $N in d) local U=12;; esac\n"
                                         "npx tsx x.ts --max-usd $U --set $N\n")
        self.assertEqual(spend("bash sw.sh a 3 && bash sw.sh b 2; python3 y.py --max-cost=1.5", str(self.repo)), 25.5)
        (self.repo / "lo.sh").write_text("for s in a b c; do\n  npx tsx x.ts --max-usd 1 --set $s\ndone\n")
        self.assertEqual(spend("bash lo.sh", str(self.repo)), 50)
        self.assertEqual(spend("while true; do npx tsx x.ts --max-usd 1; done", str(self.repo)), 50)
        (self.repo / "mix.sh").write_text("U=2\n[ -f x ] && U=$(cat cap)\nnpx tsx x.ts --max-usd $U\n")
        self.assertEqual(spend("bash mix.sh", str(self.repo)), 50)
        for bad in ("nan", "inf", "-5", "1e999", "five"):
            self.assertEqual(spend(f"npx tsx x.ts --max-usd {bad}", str(self.repo)), 50, bad)
        self.assertEqual(spend("echo 'npx tsx x.ts --max-usd 9'", str(self.repo)), 0)
        self.assertEqual(segments("a 'x; y' && b \"p | q\" # c; d\n(e) &"), ["a 'x; y'", 'b "p | q"', "e"])

    def test_outside_script_flags_are_not_judged_against_merged_code(self):
        """r2ny0.10: the plan runs a results-folder script and names `--max-budget-usd` (the claude CLI's cap,
        passed through). It counts as a spend cap, and a script outside the repo is not checked against merged code."""
        out = self.tmp / "results"
        out.mkdir()
        (out / "run_arms.sh").write_text('CAP=$3\nclaude -p "$(cat p)" --model m --max-budget-usd $CAP --output-format json\n')
        self.plan(f"Runs: `bash {out}/run_arms.sh` and the bare `--max-budget-usd`.", "--other")
        self.assertEqual(self.hook(f"RUN_CHECK_ITEM=proj-7 bash {out}/run_arms.sh wave 1 --max-budget-usd 8"), (0, ""))
        self.assertEqual(self.ledger()["total_usd"], 8)
        code, err = self.hook(f"RUN_CHECK_ITEM=proj-7 bash {out}/run_arms.sh wave 2")
        self.assertEqual(code, 2)
        self.assertIn("--max-budget-usd missing from the command", err)
        self.assertNotIn("absent from merged code", err)
        self.assertEqual(self.hook(f"bash {out}/run_arms.sh wave 3 --max-budget-usd 45")[0], 2)  # 53: over the limit

    def test_spend_replay_refuses_the_crossing_launch_from_an_empty_ledger(self):
        """Recorded launches in order: a hook-refused call and an untimed copy are skipped; 30 then 25 crosses."""
        def use(i, cmd, t="2026-12-05T10:00:00Z"):
            return {"type": "assistant", "timestamp": t, "cwd": str(self.repo), "message": {"content": [
                {"type": "tool_use", "id": i, "name": "Bash", "input": {"command": cmd}}]}}
        res = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b", "is_error": True,
                                                         "content": "PreToolUse:Bash hook error: start-tag"}]}}
        recs = [use("a", "npx tsx x.ts --max-usd 30", "2026-12-05T10:00:00Z"), use("b", "npx tsx x.ts --max-usd 99"), res,
                dict(use("c", "npx tsx x.ts --max-usd 25"), timestamp=None),
                use("d", "cat > n <<EOF\nnpx tsx x.ts --max-usd 70\nEOF\nnpx tsx x.ts --max-usd 25", "2026-12-05T11:00:00Z"),
                use("e", "npx tsx x.ts --max-usd 10", "2026-12-05T12:00:00Z")]
        t = self.tmp / "t.jsonl"
        t.write_text("".join(json.dumps(r) + "\n" for r in recs))
        r = subprocess.run([sys.executable, "-m", "agent_cli.spend_replay", "--item", "proj-7", "--transcripts", str(t),
                            "--json"], capture_output=True, text=True, cwd=CLAUDE / "cli", env=self.env)
        out = json.loads(r.stdout)
        self.assertEqual(r.returncode, 0)
        self.assertEqual([(x["cost_usd"], x["allowed"]) for x in out["launches"]], [(30, True), (25, False), (10, True)])
        self.assertEqual(out["checks"], {"first_refusal_is_crossing": True, "allowed_before_first_refusal_usd": 30,
                                         "every_refusal_asks_long": True})
        self.assertIn("may spend up to $55;", out["launches"][1]["refusal"])
        self.assertEqual(len(out["hook_sha256"]), 64)
        self.assertFalse((self.tmp / ".claude" / "run-check").exists())


if __name__ == "__main__":
    unittest.main()
