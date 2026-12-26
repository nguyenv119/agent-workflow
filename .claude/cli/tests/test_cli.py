"""Tests for agent-cli's help, exit codes, `self`, `lib`, `eval lib` and the core helpers project CLIs import."""
import argparse
import importlib.util
import io
import json
import os
import re
import resource
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import CLAUDE, GIT, HookCase, TmpCase, agent_cli, bash_event, clean_env, make_project, run

sys.path.insert(0, str(CLAUDE / "cli"))
from agent_cli import core, main  # noqa: E402

LEAVES = [[], ["hook"], ["hook", "pretooluse"], ["hook", "test"], ["hook", "rules"], ["eval"], ["eval", "lib"],
          ["self"], ["self", "env"], ["self", "install"], ["lib"], ["lib", "path"],
          ["wt"], ["wt", "new"], ["wt", "list"], ["wt", "audit"], ["wt", "rm"],
          ["wait"], ["lock"], ["lock", "acquire"], ["lock", "release"], ["lock", "status"],
          ["pr"], ["pr", "status"], ["pr", "wait"], ["pr", "land"],
          ["harness"], ["harness", "drift"], ["harness", "inventory"]]
EXIT_HEADER = "Exit codes (every agent-cli command):"
# Leaf commands that are not read commands, so house-rules "--json" does not ask them for --json.
NOT_READ = {"hook pretooluse": "a hook: stdout is Claude Code's hook protocol, not ours",
            "hook posttooluse": "a hook: records a command shape, prints nothing",
            "hook posttoolusefailure": "a hook: records a command shape, prints nothing",
            "hook userpromptsubmit": "a hook: stdout is Claude Code's hook protocol, not ours",
            "eval init": "writes a scaffold", "pr land": "merges a PR",
            "harness canary": "runs an exam and posts a commit status; streams loop.py's output"}


def leaves(parser, path=()):
    """("verb path", parser) for every leaf command under parser."""
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        return [(" ".join(path), parser)]
    return [x for name, child in subs[0].choices.items() for x in leaves(child, (*path, name))]


class Help(TmpCase):
    def test_every_help_starts_with_its_summary_and_ends_with_examples(self):
        """cli-for-agents "`--help` that works": each layer's --help opens with `<prog>: <summary>` and ends in an
        Examples: block.

        Project CLIs list themselves via `<cli> --help | head -1`, and agents copy the examples.
        """
        # GIVEN an installed project
        p = make_project(self.tmp / "proj")
        for path in LEAVES:
            # WHEN each layer's help is printed
            r = agent_cli(p, *path, "--help")
            lines = r.stdout.rstrip("\n").splitlines()
            # THEN line 1 is the summary and the last block is Examples with real invocations (the root's
            # exit-code table follows its Examples)
            with self.subTest(path=path):
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(lines[0].startswith(" ".join(["agent-cli", *path]) + ": "), lines[0])
                ex = lines.index("Examples:")
                end = lines.index(EXIT_HEADER) - 1 if not path else len(lines)
                self.assertTrue(all(ln.startswith("  ") and "agent-cli" in ln for ln in lines[ex + 1:end]),
                                lines[ex:end])
                self.assertGreater(end, ex + 1)

    def test_bare_command_prints_root_help(self):
        """`agent-cli` alone prints the command list (exit 0), never prompts (house-rules "Never prompt")."""
        # GIVEN an installed project
        p = make_project(self.tmp / "proj")
        # WHEN run with no args
        r = agent_cli(p)
        # THEN the root help with its commands is shown
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent-cli: shared chores for agent sessions", r.stdout)
        for name in ("hook", "eval", "self", "lib"):
            self.assertRegex(r.stdout, rf"\n    {name}\s+\S")

    def test_root_help_lists_project_clis_from_the_path_seam(self):
        """Project CLIs on the seam's dirs appear under Project CLIs with their own first help line."""
        # GIVEN a project whose path seam names tools/ holding one CLI
        p = make_project(self.tmp / "proj", {"path": "tools\n"})
        (p / "tools").mkdir()
        cli = p / "tools/proj-cli"
        cli.write_text("#!/bin/sh\necho 'proj-cli: does project chores'\necho more\n")
        cli.chmod(0o755)
        # WHEN the root help is printed
        r = agent_cli(p, "--help")
        # THEN the CLI is listed with its summary
        self.assertRegex(r.stdout, r"Project CLIs:\n  proj-cli\s+proj-cli: does project chores\n")

    def test_each_command_module_registers_itself(self):
        """build() takes its top-level commands from main.COMMANDS, one register(sub) per module, so a new
        command module is one list entry."""
        # GIVEN the module list
        # WHEN the root parser is built
        root = main.build()
        names = list(next(a for a in root._actions if isinstance(a, argparse._SubParsersAction)).choices)
        # THEN every module registered exactly the commands the root lists, in list order
        self.assertTrue(all(callable(getattr(m, "register", None)) for m in main.COMMANDS))
        self.assertEqual(names, ["hook", "eval", "self", "lib", "wt", "wait", "lock", "pr", "run", "log", "page", "card", "redact",
                                 "repeats", "harness"])

    def test_group_prints_its_help_when_called_bare(self):
        """core.group: a command group whose bare call prints its own help (house-rules "Never prompt"), with a
        subparser set."""
        # GIVEN a parser with one group holding one leaf
        root = core.build_parser("demo", "a demo", ["demo grp leaf"])
        sub = root.add_subparsers(title="Commands", metavar="<command>", parser_class=core.Parser)
        grp, gs = core.group(sub, "grp", "a group", ["demo grp leaf"])
        core.subcommand(gs, "leaf", "a leaf", ["demo grp leaf"]).set_defaults(func=lambda a: "leaf")
        out = io.StringIO()
        # WHEN the group is called bare, and the leaf is called
        with redirect_stdout(out):
            root.parse_args(["grp"]).func(None)
        leaf = root.parse_args(["grp", "leaf"]).func(None)
        # THEN the group printed its help and the leaf ran
        self.assertTrue(out.getvalue().startswith("demo grp: a group\n"), out.getvalue())
        self.assertEqual(leaf, "leaf")

    def test_bad_usage_exits_2_with_an_example(self):
        """cli-for-agents "Fail fast with actionable errors" + house-rules "exit-code table": a bad invocation fails fast on
        stderr with `error:` and a correct example, exit 2."""
        # GIVEN an installed project
        p = make_project(self.tmp / "proj")
        # WHEN eval lib is called without its required flag
        r = agent_cli(p, "eval", "lib")
        # THEN exit 2, error line and an example line
        self.assertEqual(r.returncode, 2)
        self.assertRegex(r.stderr, r"^error: .+\n  example: agent-cli eval lib --sh\n$")


class HouseRules(TmpCase):
    def test_root_help_ends_with_the_exit_code_table(self):
        """house-rules "exit-code table": `agent-cli --help` ends with one table naming every core.Exit code.

        Callers and evals branch on these numbers; the table is where an agent learns them without reading code.
        """
        # GIVEN an installed project
        p = make_project(self.tmp / "proj")
        # WHEN the root help is printed
        lines = agent_cli(p, "--help").stdout.rstrip("\n").splitlines()
        # THEN its last block is the header plus one `  <n>  <name>  <meaning>` row per Exit member, in order
        rows = lines[lines.index(EXIT_HEADER) + 1:]
        got = [re.fullmatch(r"  (\d)  ([a-z]+) +\S.*", ln) for ln in rows]
        self.assertTrue(all(got), rows)
        self.assertEqual([(int(m[1]), m[2]) for m in got], [(int(e), e.name.lower()) for e in core.Exit])

    def test_every_read_verb_takes_json(self):
        """house-rules "--json": every leaf command except the named non-read ones accepts --json.

        A new read verb without --json fails here, so the rule cannot drift again.
        """
        # GIVEN the built command tree
        tree = dict(leaves(main.build()))
        # WHEN each leaf's options are read
        missing = [v for v, p in tree.items() if v not in NOT_READ and "--json" not in p._option_string_actions]
        # THEN only the exempt ones lack --json, and every exempt name is still a real command
        self.assertEqual(missing, [])
        self.assertLessEqual(set(NOT_READ), set(tree))

    def test_path_printers_emit_one_json_object(self):
        """`lib path`, `eval lib` and `self env` with --json print one JSON object naming what they print bare."""
        # GIVEN a project with a path seam
        p = make_project(self.tmp / "proj", {"path": "tools\n"})
        cases = [(["lib", "path"], {"path": str(p / ".claude/cli")}),
                 (["eval", "lib", "--sh"], {"path": str(p / ".claude/cli/agent_cli/eval_lib/verdict.sh")}),
                 (["eval", "lib", "--py"], {"path": str(p / ".claude/cli/agent_cli/eval_lib/verdict.py")}),
                 (["self", "env"], {"dirs": [f"{p}/.claude/bin", f"{p}/tools"],
                                    "export": f'export PATH="{p}/.claude/bin:{p}/tools:$PATH"',
                                    "project_dir": ""})]
        for args, want in cases:
            # WHEN each runs with --json
            r = agent_cli(p, *args, "--json")
            # THEN stdout is exactly one JSON object with those fields
            with self.subTest(args=args):
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout)
                self.assertEqual(json.loads(r.stdout), want)

    def test_self_env_json_when_switched_off_is_empty(self):
        """AGENT_CLI_PATH_OFF=1 with --json still prints one object, with no dirs and no export line."""
        # GIVEN the off switch
        p = make_project(self.tmp / "proj")
        # WHEN self env --json runs
        r = agent_cli(p, "self", "env", "--json", env={"AGENT_CLI_PATH_OFF": "1", "CLAUDE_PROJECT_DIR": "/x"})
        # THEN one empty object, exit 0
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"dirs": [], "export": "", "project_dir": ""}))


class SelfEnv(TmpCase):
    def test_env_prints_bin_dir_then_seam_dirs(self):
        """`self env` puts .claude/bin and the project's seam dirs ahead of $PATH."""
        # GIVEN a project with a relative and an absolute path seam entry
        p = make_project(self.tmp / "proj", {"path": "# tools\ntools\n/opt/x\n"})
        # WHEN self env runs
        r = agent_cli(p, "self", "env")
        # THEN one export line in that order
        self.assertEqual(r.stdout, f'export PATH="{p}/.claude/bin:{p}/tools:/opt/x:$PATH"\n')

    def test_env_prints_nothing_when_switched_off(self):
        """AGENT_CLI_PATH_OFF=1 stops the PATH wiring (the SessionStart hook appends nothing)."""
        # GIVEN the off switch
        p = make_project(self.tmp / "proj")
        # WHEN self env runs
        r = agent_cli(p, "self", "env", env={"AGENT_CLI_PATH_OFF": "1"})
        # THEN no output, exit 0
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_env_escapes_shell_specials(self):
        """A dir holding `$` or a quote cannot run code when the export line is sourced."""
        # GIVEN a path seam dir with $ and "
        p = make_project(self.tmp / "proj", {"path": '/opt/a$b"c\n'})
        # WHEN self env runs
        r = agent_cli(p, "self", "env")
        # THEN they are backslash-escaped inside the double quotes
        self.assertIn(r'/opt/a\$b\"c:', r.stdout)

    def test_env_exports_project_dir_when_set(self):
        """Hooks get CLAUDE_PROJECT_DIR but Bash tool calls do not; `self env` passes it on."""
        # GIVEN CLAUDE_PROJECT_DIR=/x
        p = make_project(self.tmp / "proj")
        # WHEN self env runs
        r = agent_cli(p, "self", "env", env={"CLAUDE_PROJECT_DIR": "/x"})
        # THEN the PATH line is followed by an export of it
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 2, r.stdout)
        self.assertTrue(lines[0].startswith('export PATH="'), r.stdout)
        self.assertEqual(lines[1], 'export CLAUDE_PROJECT_DIR="/x"')

    def test_env_has_no_project_dir_line_when_unset_or_empty(self):
        """No CLAUDE_PROJECT_DIR (or an empty one) means no export line for it."""
        p = make_project(self.tmp / "proj")
        for value in (None, ""):
            # GIVEN CLAUDE_PROJECT_DIR unset, then empty
            # WHEN self env runs
            r = agent_cli(p, "self", "env", env={"CLAUDE_PROJECT_DIR": value})
            # THEN only the PATH line
            with self.subTest(value=value):
                self.assertNotIn("CLAUDE_PROJECT_DIR", r.stdout)
                self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout)

    def test_env_prints_nothing_when_switched_off_even_with_project_dir(self):
        """AGENT_CLI_PATH_OFF=1 also drops the CLAUDE_PROJECT_DIR line."""
        # GIVEN the off switch and CLAUDE_PROJECT_DIR set
        p = make_project(self.tmp / "proj")
        # WHEN self env runs
        r = agent_cli(p, "self", "env", env={"AGENT_CLI_PATH_OFF": "1", "CLAUDE_PROJECT_DIR": "/x"})
        # THEN no output, exit 0
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_env_escapes_project_dir(self):
        """A CLAUDE_PROJECT_DIR holding `$`, a quote or a backtick cannot run code when sourced."""
        # GIVEN a project dir value with shell specials
        p = make_project(self.tmp / "proj")
        # WHEN self env runs
        r = agent_cli(p, "self", "env", env={"CLAUDE_PROJECT_DIR": '/a$b"c`d'})
        # THEN they are backslash-escaped inside the double quotes
        self.assertIn('export CLAUDE_PROJECT_DIR="/a\\$b\\"c\\`d"\n', r.stdout)

    def test_env_json_carries_project_dir_line(self):
        """--json puts the CLAUDE_PROJECT_DIR export under project_dir, still one object."""
        # GIVEN CLAUDE_PROJECT_DIR=/x
        p = make_project(self.tmp / "proj")
        # WHEN self env --json runs
        r = agent_cli(p, "self", "env", "--json", env={"CLAUDE_PROJECT_DIR": "/x"})
        # THEN one object whose project_dir is the export line
        self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout)
        self.assertEqual(json.loads(r.stdout)["project_dir"], 'export CLAUDE_PROJECT_DIR="/x"')


class SeamLookup(TmpCase):
    """find_seam order, observed through `self env` (which reads the `path` seam)."""

    def env_dirs(self, project, cwd=None, env=None):
        out = agent_cli(project, "self", "env", cwd=cwd, env=env).stdout
        return out.split('"')[1].split(":")[1:-1]

    def test_installed_claude_dir_wins_over_project_dir_env(self):
        """The .claude agent-cli is installed in wins: a project's own seam is never overridden by env."""
        # GIVEN an install with a seam, and another dir with a different seam in CLAUDE_PROJECT_DIR
        p = make_project(self.tmp / "a", {"path": "/from/install\n"})
        other = make_project(self.tmp / "b", {"path": "/from/env\n"}, install=False)
        # WHEN looked up
        # THEN the install's seam is used
        self.assertEqual(self.env_dirs(p, env={"CLAUDE_PROJECT_DIR": str(other)}), ["/from/install"])

    def test_project_dir_env_is_second(self):
        """With no seam in the install, $CLAUDE_PROJECT_DIR/.claude is used."""
        # GIVEN an install without seams and a project dir with one
        p = make_project(self.tmp / "a")
        other = make_project(self.tmp / "b", {"path": "/from/env\n"}, install=False)
        # WHEN looked up
        # THEN the env project's seam is used
        self.assertEqual(self.env_dirs(p, env={"CLAUDE_PROJECT_DIR": str(other)}), ["/from/env"])

    def test_walks_up_from_cwd(self):
        """Without the env var (common in Bash tool calls), the cwd's enclosing project is found."""
        # GIVEN an install elsewhere, and cwd deep inside a project with a seam
        p = make_project(self.tmp / "a")
        proj = make_project(self.tmp / "c", {"path": "/from/cwd\n"}, install=False)
        (proj / "x/y").mkdir(parents=True)
        # WHEN looked up from x/y
        # THEN that project's seam is used
        self.assertEqual(self.env_dirs(p, cwd=proj / "x/y"), ["/from/cwd"])

    def test_falls_back_to_the_git_main_worktree_root(self):
        """A linked worktree without the (untracked) seam still finds it in the main checkout."""
        # GIVEN a main repo with an untracked seam and a linked worktree outside it
        p = make_project(self.tmp / "a")
        main = make_project(self.tmp / "main", install=False)
        run(GIT + ["commit", "-q", "--allow-empty", "-m", "c"], main)
        make_project(main, {"path": "/from/main\n"}, install=False)
        run(GIT + ["worktree", "add", "-q", str(self.tmp / "wt")], main)
        # WHEN looked up from the worktree
        # THEN the main checkout's seam is used
        self.assertEqual(self.env_dirs(p, cwd=self.tmp / "wt"), ["/from/main"])

    def test_never_reads_home_claude(self):
        """The walk stops before $HOME, so a seam in ~/.claude never applies to every repo under it."""
        # GIVEN HOME with a seam and a project under HOME without one
        p = make_project(self.tmp / "a")
        home = make_project(self.tmp / "home", {"path": "/from/home\n"}, install=False)
        (home / "proj").mkdir()
        # WHEN looked up from home/proj
        # THEN nothing is found
        self.assertEqual(self.env_dirs(p, cwd=home / "proj", env={"HOME": str(home)}), [])


class LinkedClaudeDirs(TmpCase):
    """A project whose .claude/{bin,cli,agent-cli-hooks} are dir symlinks into a shared harness checkout."""

    def setUp(self):
        super().setUp()
        self.harness = make_project(self.tmp / "harness", {"path": ".claude/local-scripts/tools-cli\n"})
        self.proj = self.tmp / "proj"
        (self.proj / ".claude").mkdir(parents=True)
        for name in ("bin", "cli", "agent-cli-hooks"):
            (self.proj / ".claude" / name).symlink_to(self.harness / ".claude" / name, target_is_directory=True)
        self.away = self.tmp / "away"
        self.away.mkdir()

    def test_self_env_names_the_project_dirs_not_the_harness(self):
        """`self env` puts <proj>/.claude/bin and the proj-relative seam dir on PATH, never <harness>/... dirs.

        A project that links its .claude dirs into a shared harness keeps its own scripts under
        <proj>/.claude/local-scripts; resolving the links would point PATH at the harness checkout instead,
        so project CLIs go missing (or the harness's copies run) in every session of that project.
        """
        want = [f"{self.proj}/.claude/bin", f"{self.proj}/.claude/local-scripts/tools-cli"]
        for env in ({}, {"CLAUDE_PROJECT_DIR": str(self.proj)}):
            with self.subTest(env=env):
                # GIVEN cwd outside both trees, with and without CLAUDE_PROJECT_DIR
                # WHEN self env --json runs through the project's launcher
                r = agent_cli(self.proj, "self", "env", "--json", cwd=self.away, env=env)
                # THEN the dirs are the project's, none under the harness
                self.assertEqual(r.returncode, 0, r.stderr)
                dirs = json.loads(r.stdout)["dirs"]
                self.assertEqual(dirs, want)
                self.assertFalse([d for d in dirs if d.startswith(str(self.harness))], dirs)

    def test_lib_path_names_the_project_cli_dir(self):
        """`lib path` through the project's launcher prints <proj>/.claude/cli, so a project CLI that imports
        agent_cli.core from it gets CLAUDE_DIR = <proj>/.claude, not the harness's (whose seams differ)."""
        # GIVEN the linked layout
        # WHEN lib path runs through the project's launcher
        r = agent_cli(self.proj, "lib", "path", cwd=self.away)
        # THEN it names the project's cli dir
        self.assertEqual(r.stdout.strip(), str(self.proj / ".claude/cli"), r.stderr)

    def test_relative_shim_link_to_the_project_launcher_keeps_the_project(self):
        """A file link to the project's launcher (relative target, as a hand-made shim might be) is followed
        to <proj>/.claude/bin/agent-cli and stops there, so the dir link above it is not resolved either.
        The target counts from the link's own dir (one level deeper than the cwd here, so a cwd-relative
        reading would miss), also when that dir is reached through a dir link (a dotfiles-managed bin dir)."""
        # GIVEN shims/bin/agent-cli -> ../../proj/.claude/bin/agent-cli, and dotbin -> shims/bin
        bindir = self.tmp / "shims" / "bin"
        bindir.mkdir(parents=True)
        (bindir / "agent-cli").symlink_to(Path("../..") / "proj/.claude/bin/agent-cli")
        (self.tmp / "dotbin").symlink_to(bindir, target_is_directory=True)
        for shim in (bindir / "agent-cli", self.tmp / "dotbin" / "agent-cli"):
            with self.subTest(shim=shim):
                # WHEN lib path runs through the link
                r = run([sys.executable, str(shim), "lib", "path"], self.away, env=clean_env())
                # THEN it answers from the project, not the harness
                self.assertEqual(r.stdout.strip(), str(self.proj / ".claude/cli"), r.stderr)

    def test_only_bin_linked_falls_back_to_the_real_cli(self):
        """A project that links only .claude/bin (no .claude/cli of its own) still runs: the launcher uses the
        cli dir beside the real bin dir instead of failing to import agent_cli."""
        # GIVEN a project whose only .claude entry is a bin dir link into the harness
        lone = self.tmp / "lone"
        (lone / ".claude").mkdir(parents=True)
        (lone / ".claude" / "bin").symlink_to(self.harness / ".claude" / "bin", target_is_directory=True)
        # WHEN lib path runs through its launcher
        r = agent_cli(lone, "lib", "path", cwd=self.away)
        # THEN it answers from the harness's cli dir
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(self.harness / ".claude/cli"))


class SavedBytecode(HookCase):
    """The launcher keeps compiled files in ~/.cache/agent-cli/pycache (HOME is a temp dir here)."""

    def call(self, home, **env):
        """`hook pretooluse` on a hand-typed worktree add, with bytecode saving on (the test default is off)."""
        return self.hook(bash_event("git worktree add ../x -b y"),
                         env={"HOME": str(home), "PYTHONDONTWRITEBYTECODE": None, **env})

    def test_compiled_files_land_in_the_home_cache_not_the_project(self):
        """Every tool call starts agent-cli, so its compiled files must be saved or each start pays for compiling
        them; saved beside the source they would litter every project's .claude/ with __pycache__."""
        # GIVEN an empty home
        home = self.tmp / "home"
        # WHEN the hook runs
        self.decision(self.call(home))
        # THEN our compiled modules are in the home cache and the project has no __pycache__
        self.assertTrue(list((home / ".cache/agent-cli/pycache").rglob("agent_cli/main.*.pyc")))
        self.assertEqual(list((self.p / ".claude").rglob("__pycache__")), [])

    def test_unwritable_home_gives_the_same_answer(self):
        """A read-only or missing home (sandbox, container) must not break the hook: a crash there would drop
        every deny. The home sits under a regular file, so not even root can create it."""
        # GIVEN the answer with a normal home, and a home that cannot exist
        want = self.decision(self.call(self.tmp / "home"))
        (self.tmp / "file").write_text("")
        # WHEN the hook runs with that home
        r = self.call(self.tmp / "file/home")
        # THEN the same deny comes back, nothing on stderr and nothing compiled into the project
        self.assertEqual(want["permissionDecision"], "deny")
        self.assertEqual((self.decision(r), r.stderr), (want, ""))
        self.assertEqual(list((self.p / ".claude").rglob("__pycache__")), [])

    @unittest.skipIf(os.geteuid() == 0, "root can write to a read-only folder")
    def test_read_only_cache_leaves_pythons_own_compiled_library_in_use(self):
        """With a cache folder that exists but takes no files (read-only mount), a start must not get slower than
        with no cache at all: redirecting there would recompile python's own library on every tool call."""
        # GIVEN an empty read-only cache folder, and python's own compiled argparse
        cache = self.tmp / "home/.cache/agent-cli/pycache"
        cache.mkdir(parents=True)
        cache.chmod(0o555)
        compiled = importlib.util.cache_from_source(argparse.__file__)
        if not os.path.exists(compiled):
            self.skipTest("this python ships no compiled library")
        # WHEN the hook runs, naming each file it loads
        r = self.call(self.tmp / "home", PYTHONVERBOSE="1")
        # THEN it still denies, and argparse came from python's own compiled file
        self.assertEqual(self.decision(r)["permissionDecision"], "deny")
        self.assertIn(f"code object from '{compiled}'", r.stderr)

    def test_full_disk_leaves_no_broken_compiled_file(self):
        """Python renames a half-written compiled file into place when the disk is full; every later start would
        then crash on it and drop every deny until someone deletes the cache."""
        # GIVEN a first call whose files are cut off at 8 KB
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (8192, hard))
        try:
            first = self.call(self.tmp / "home")
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        # WHEN the hook runs again with room to write
        r = self.call(self.tmp / "home")
        # THEN both calls deny, with nothing on stderr
        self.assertEqual(self.decision(first)["permissionDecision"], "deny")
        self.assertEqual((self.decision(r), r.stderr), (self.decision(first), ""))

    def test_edited_module_is_used_on_the_next_call(self):
        """An updated harness must take effect at once: a stale compiled copy would keep running the old rules."""
        # GIVEN a warm cache
        self.call(self.tmp / "home")
        # WHEN a module is edited and the hook runs again
        with open(self.p / ".claude/cli/agent_cli/main.py", "a") as f:
            f.write("\n\ndef main():\n    print('edited')\n")
        r = self.call(self.tmp / "home")
        # THEN the edited code ran
        self.assertEqual(r.stdout, "edited\n")


class SelfInstall(TmpCase):
    def test_install_links_then_reports_exists(self):
        """cli-for-agents "Idempotency": the first run links bin-dir/agent-cli; a second run reports `exists:` and
        changes nothing."""
        # GIVEN an empty bin dir
        p = make_project(self.tmp / "proj")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        # WHEN installed twice
        first = agent_cli(p, "self", "install", "--bin-dir", str(bindir))
        second = agent_cli(p, "self", "install", "--bin-dir", str(bindir))
        # THEN a link to the shim exists and the second run says so
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(os.readlink(bindir / "agent-cli"), str(p / ".claude/bin/agent-cli"))
        self.assertTrue(second.stdout.startswith("exists: "), second.stdout)

    def test_linked_shim_runs(self):
        """The symlinked shim resolves its own package, so it works from any bin dir."""
        # GIVEN an installed link
        p = make_project(self.tmp / "proj")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        agent_cli(p, "self", "install", "--bin-dir", str(bindir))
        # WHEN run through the link
        r = run([sys.executable, str(bindir / "agent-cli"), "lib", "path"], self.tmp, env=clean_env())
        # THEN it answers from the real install
        self.assertEqual(r.stdout.strip(), str(p / ".claude/cli"))

    def test_dry_run_writes_nothing(self):
        """cli-for-agents "Destructive actions": --dry-run says what it would do and leaves the bin dir alone."""
        # GIVEN an empty bin dir
        p = make_project(self.tmp / "proj")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        # WHEN dry-run
        r = agent_cli(p, "self", "install", "--bin-dir", str(bindir), "--dry-run", "--json")
        # THEN nothing is written and the plan is reported
        self.assertFalse((bindir / "agent-cli").exists())
        self.assertEqual(json.loads(r.stdout)["status"], "would-link")

    def test_refuses_to_replace_another_file(self):
        """An unrelated agent-cli already in the bin dir is never overwritten (exit 2)."""
        # GIVEN a different file at the link path
        p = make_project(self.tmp / "proj")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "agent-cli").write_text("other")
        # WHEN installed
        r = agent_cli(p, "self", "install", "--bin-dir", str(bindir))
        # THEN refused, file intact
        self.assertEqual(r.returncode, 2)
        self.assertEqual((bindir / "agent-cli").read_text(), "other")

    def test_missing_bin_dir_fails(self):
        """A bin dir that does not exist is an error with an example, not a silent mkdir."""
        # GIVEN no such dir
        p = make_project(self.tmp / "proj")
        # WHEN installed
        r = agent_cli(p, "self", "install", "--bin-dir", str(self.tmp / "nope"))
        # THEN exit 1 with an example
        self.assertEqual(r.returncode, 1)
        self.assertIn("  example: agent-cli self install --bin-dir", r.stderr)


class LibAndEvalPaths(TmpCase):
    def test_lib_path_lets_a_project_cli_import_core(self):
        """A project CLI puts `agent-cli lib path` on sys.path and imports the stable helpers."""
        # GIVEN the lib path
        p = make_project(self.tmp / "proj")
        lib = agent_cli(p, "lib", "path").stdout.strip()
        # WHEN a script imports from it
        code = ("import sys; sys.path.insert(0, sys.argv[1]); "
                "from agent_cli.core import build_parser, Exit, emit, die, parse_duration, find_seam; "
                "print(int(Exit.PARTIAL))")
        r = run([sys.executable, "-c", code, lib], self.tmp)
        # THEN the import works
        self.assertEqual(r.stdout.strip(), "5", r.stderr)

    def test_eval_lib_prints_existing_library_paths(self):
        """`eval lib --sh|--py` name the verdict libraries to source / import."""
        # GIVEN an installed project
        p = make_project(self.tmp / "proj")
        # WHEN asked for each
        sh, py = (agent_cli(p, "eval", "lib", f).stdout.strip() for f in ("--sh", "--py"))
        # THEN both files exist with the right names
        self.assertEqual(Path(sh), p / ".claude/cli/agent_cli/eval_lib/verdict.sh")
        self.assertEqual(Path(py), p / ".claude/cli/agent_cli/eval_lib/verdict.py")


class Core(unittest.TestCase):
    def test_exit_codes(self):
        """house-rules "exit-code table": exit codes are fixed numbers every caller and eval relies on."""
        # GIVEN / WHEN the enum
        # THEN values match house-rules "exit-code table"
        self.assertEqual([int(c) for c in core.Exit], [0, 1, 2, 3, 4, 5])
        self.assertEqual(core.Exit.TIMEOUT, 4)

    def test_parse_duration(self):
        """Durations take s/m/h/d suffixes or bare seconds; anything else is an error."""
        # GIVEN / WHEN parsed
        got = [core.parse_duration(s) for s in ("40m", "90", "2h", "1d", "15s")]
        # THEN seconds
        self.assertEqual(got, [2400, 90, 7200, 86400, 15])
        for bad in ("", "5x", "-1m", "m"):
            with self.assertRaises(ValueError):
                core.parse_duration(bad)

    def test_duration_refuses_a_bad_value_with_exit_2_and_the_example(self):
        """core.duration is parse_duration for commands: a bad value exits 2 naming a correct invocation."""
        # GIVEN a good and a bad duration
        # WHEN parsed
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            core.duration("5x", "agent-cli wait --cap 30m")
        # THEN seconds for the good one, exit 2 + example for the bad one
        self.assertEqual(core.duration("2m", "unused"), 120)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("  example: agent-cli wait --cap 30m", err.getvalue())

    def test_git_returns_none_or_exits_1_when_git_cannot_run(self):
        """core.git never raises: with git missing it returns None, or with check exits 1 and the example."""
        # GIVEN no git on PATH
        with mock.patch.dict(os.environ, {"PATH": ""}):
            # WHEN called without and with check
            quiet = core.git("rev-parse", "HEAD", check=False)
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                core.git("rev-parse", "HEAD", example="agent-cli wt list")
        # THEN None, then exit 1 naming the git command and the example
        self.assertIsNone(quiet)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("error: git rev-parse HEAD: ", err.getvalue())
        self.assertIn("  example: agent-cli wt list", err.getvalue())

    RULES = ("## coordinator\nrequired-checks: test\n- `required-checks[ Acme / Infra ]:` unit, leak\n"
             "## reviewer\nrequired-checks[acme/web]: wrong\n")

    def test_rules_line_scope_prefers_the_keyed_line_and_falls_back_to_the_plain_one(self):
        """With a scope, `key[scope]:` beats `key:` under the section; another scope gets the plain line.

        This lets one rules file carry per-repo values (e.g. CI check names) while every other repo keeps its default.
        """
        # GIVEN a plain line and one keyed to acme/infra
        # WHEN read for acme/infra and for acme/docs
        infra = core.rules_line("coordinator", "required-checks", self.RULES, scope="acme/infra")
        docs = core.rules_line("coordinator", "required-checks", self.RULES, scope="acme/docs")
        # THEN the keyed value, then the plain one
        self.assertEqual((infra, docs), ("unit, leak", "test"))

    def test_rules_line_scope_ignores_case_and_whitespace_in_the_brackets(self):
        """`[ Acme / Infra ]` matches scope `ACME/infra`: slugs are case-insensitive and hand-typed brackets vary."""
        # GIVEN the keyed line written with spaces and mixed case
        # WHEN read with the scope in another case
        got = core.rules_line("coordinator", "required-checks", self.RULES, scope="ACME/infra")
        # THEN it matches
        self.assertEqual(got, "unit, leak")

    def test_rules_line_without_scope_never_returns_a_keyed_line(self):
        """Callers that pass no scope see exactly the plain lines, as before keyed lines existed."""
        # GIVEN a section holding only a keyed line
        # WHEN read without a scope
        got = core.rules_line("coordinator", "required-checks", "## coordinator\nrequired-checks[acme/infra]: unit\n")
        # THEN missing
        self.assertIsNone(got)

    def test_rules_scopes_lists_keyed_lines_of_that_section_only(self):
        """rules_scopes names the scopes keyed under `## <section>` only, so a keyed line elsewhere costs no lookup."""
        # GIVEN keyed lines under coordinator and under reviewer
        # WHEN listed for each section
        # THEN each sees its own, normalised
        self.assertEqual(core.rules_scopes("coordinator", "required-checks", self.RULES), {"acme/infra"})
        self.assertEqual(core.rules_scopes("reviewer", "required-checks", self.RULES), {"acme/web"})
        self.assertEqual(core.rules_scopes("coordinator", "advisory-checks", self.RULES), set())

    def test_child_env_drops_names_and_puts_bin_first_on_path(self):
        """core.child_env is os.environ minus the dropped names, with agent-cli's bin ahead of $PATH."""
        # GIVEN a variable to drop and one to keep
        with mock.patch.dict(os.environ, {"DROP_ME": "1", "KEEP_ME": "2", "PATH": "/usr/bin"}):
            # WHEN the child env is built
            env = core.child_env(drop=("DROP_ME",))
        # THEN dropped, kept, and bin first with the old PATH last
        self.assertNotIn("DROP_ME", env)
        self.assertEqual(env["KEEP_ME"], "2")
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(core.BIN))
        self.assertEqual(env["PATH"].split(os.pathsep)[-1], "/usr/bin")

    def test_emit_json_and_text(self):
        """house-rules "--json": --json is one object per line; text mode is `key: value` lines."""
        # GIVEN an object
        obj = {"id": 3, "url": "u"}
        # WHEN emitted both ways
        a, b = io.StringIO(), io.StringIO()
        with redirect_stdout(a):
            core.emit(obj, True)
        with redirect_stdout(b):
            core.emit(obj, False)
        # THEN
        self.assertEqual(a.getvalue(), '{"id": 3, "url": "u"}\n')
        self.assertEqual(b.getvalue(), "id: 3\nurl: u\n")

    def test_die_prints_error_and_example_then_exits_with_code(self):
        """cli-for-agents "Fail fast with actionable errors": die writes `error:` and `  example:` to stderr and
        exits with the given code."""
        # GIVEN a captured stderr
        err = io.StringIO()
        # WHEN die runs
        with redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            core.die(core.Exit.BLOCKED, "lock held", "agent-cli lock list")
        # THEN
        self.assertEqual(cm.exception.code, 3)
        self.assertEqual(err.getvalue(), "error: lock held\n  example: agent-cli lock list\n")

    def test_run_seam_prepends_self_env_dirs(self):
        """A seam runs with .claude/bin first on PATH, so it can call agent-cli by name."""
        # GIVEN a seam script that prints its PATH
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        seam = tmp / "s"
        seam.write_text('#!/bin/sh\necho "$1 $PATH"\n')
        seam.chmod(0o755)
        # WHEN run with capture asked for (kwargs pass through to subprocess.run)
        r = core.run_seam(seam, ["arg"], capture_output=True, text=True)
        # THEN the args pass through and .claude/bin leads PATH
        self.assertTrue(r.stdout.startswith(f"arg {CLAUDE / 'bin'}:"), r.stdout)

    def test_run_seam_streams_output_by_default(self):
        """A long seam (e.g. a worktree setup) shows its output live: nothing is captured unless asked."""
        # GIVEN a seam script that prints a marker and exits 3, and a file standing in for our stdout
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        seam = tmp / "s"
        seam.write_text('#!/bin/sh\necho streamed-$1\nexit 3\n')
        seam.chmod(0o755)
        # WHEN run with no kwargs, its stdout inherited from ours
        with open(tmp / "out", "w") as out:
            r = _run_inheriting(seam, out)
        # THEN the output went to our stdout, not into the result, and the exit code is kept
        self.assertIsNone(r.stdout)
        self.assertEqual(r.returncode, 3)
        self.assertEqual((tmp / "out").read_text(), "streamed-x\n")


def _run_inheriting(seam, out):
    """core.run_seam(seam, ["x"]) with the process's fd 1 pointed at out, so inheritance is observable."""
    saved = os.dup(1)
    sys.stdout.flush()
    os.dup2(out.fileno(), 1)
    try:
        return core.run_seam(seam, ["x"])
    finally:
        os.dup2(saved, 1)
        os.close(saved)


if __name__ == "__main__":
    unittest.main()
