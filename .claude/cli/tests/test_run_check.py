"""Tests for `agent-cli run check` and the run_plan_guard.py hook: a fake `bd` on PATH serving a fixture item,
a real git repo whose origin/main is the merged code."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import CLAUDE

HOOK = CLAUDE / "hooks" / "run_plan_guard.py"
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
if os.path.exists(os.path.join(d, "down")):
    sys.exit("bd: database unreachable")
item = json.load(open(os.path.join(d, "item.json")))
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
                        OLD=OLD)
        for k in ("RUN_CHECK_ITEM", "RUN_CHECK_ACCEPT", "RUN_CHECK_ROUTE", "RUN_CHECK_DIR", "BD_NEEDS"):
            self.env.pop(k, None)

    def cli(self, *cmd, extra=()):
        r = subprocess.run([sys.executable, str(BIN), "run", "check", "proj-7", "--json", *extra, "--", *cmd],
                           capture_output=True, text=True, cwd=self.repo, env=self.env)
        return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else r.stderr)

    def hook(self, command, cwd=None):
        r = subprocess.run([sys.executable, str(HOOK)], capture_output=True, text=True, env=self.env,
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                                             "cwd": str(cwd or self.repo)}))
        return r.returncode, r.stderr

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
        sys.path.insert(0, str(CLAUDE / "cli"))
        from agent_cli.run_check import script
        for c, want in (("npx tsx a/b.ts --x", "b.ts"), ("python3 x.py", "x.py"), ("./x.sh", "x.sh"),
                        ("bash x.sh 1", "x.sh"), ("npm exec tsx a.ts", "a.ts"), ("git diff -- a.ts", None), ("bash x.sh -- npx y", "x.sh"),
                        ("agent-cli box run --cap 5m -- bash r.sh", "r.sh"), ("grep -n foo a.ts", None),
                        ("sed -n 1p a.ts", None), ("bd show x a.ts", None), ("bash -c 'sed -n 1p a.sh'", None),
                        ("npx -y tsx a.ts", "a.ts"), ("nice -n 10 node a.js", "a.js"),
                        ("timeout -s KILL 5 node a.js", "a.js"), ("npm --prefix web exec tsx a.ts", "a.ts"),
                        ("tsx watch a.ts", "a.ts"), ("uv run python a.py", "a.py"), (". a.sh", "a.sh"),
                        ("node --import ./reg.mjs a.ts", "a.ts")):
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

    def test_hook_cap_inside_script_file_and_fault_refuses(self):
        """A cap only inside the script file counts; bd down refuses with the fault."""
        (self.repo / "go.sh").write_text("npx tsx scripts/score.ts --max-usd 5\n")
        (self.tmp / "down").write_text("")
        code, err = self.hook("bash go.sh")
        self.assertEqual(code, 2)
        self.assertIn("could not run", err)
        self.assertNotIn("RUN_CHECK_ACCEPT", err)


if __name__ == "__main__":
    unittest.main()
