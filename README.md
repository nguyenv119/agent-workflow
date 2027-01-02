# agent-workflow

SWE is building what people want. This repo allows us to effectively automate the overhead surrounding that so we can focus on what matters. It houses a set of Claude Code skills, commands and hooks for building with multi-agent workflows.

## The problem

One agent cannot hold a whole project in its context window. Give it a large feature and it forgets what it read at the start by the time it reaches the end. "Done" is often ambiguous and tests passing aren't always the best eval for a passing unit of work.

## The approach

Humans and agents need to understand two things before they write any code:

1. **The scope and flavor of the task.** What problem is this, who has it, what stays broken without a fix, and what already exists in the codebase…etc
2. **The mechanics.** Which files, in what order, checked by what command.

The harness gets agents to both with a loop.

![The loop: brainstorm and discover, plan, backlog, then each task in parallel, repeating until the win condition passes](docs/loop.svg)

1. **Brainstorm and discover.** Humans braindump down what we think we know. The agent answers from the knowledge base and the code, and reports what it could not confirm. We go back and forth until that list is empty or deliberately deferred.
2. **Plan.** The planner writes the tasks and a plan reviewer adversarially reviews them. We repeat until the reviewer approves.
3. **Backlog.** The plan becomes units of work: what it is, why it exists, what breaks without it, and the deterministic check that proves it. The backlog also holds the **win condition**, one end-to-end check for the whole epic that runs in a dev copy of the system, never in prod.
4. **Work, once per task.** A fresh agent takes each task that has unblocked, in its own worktree: tests first, three reviewers, the task's real acceptance check, then a PR. Tasks that do not depend on each other run at the same time.
5. **Merge or stack, then go around again.** If it fails, the failure becomes new tasks. The loop ends when the win condition passes.

## Commands

**Core workflow**

| Command | What it does |
| --- | --- |
| `/plan <description>` | Explore the code, discuss the approach with you, file tasks with dependencies and a win condition, run the plan reviewer |
| `/work <id-or-description>` | Implement, review and open a PR per task. With a win condition, can loop until the check passes |
| `/pr [branch]` | Regenerate a PR summary after more commits |
| `/merged [branch]` | After you merge: close the task, clean up, unblock dependents |
| `/epic <id>` | Redirects to `/work` |
| `/setup-remote` | Share the task database across machines through DoltHub |

**Utility**

| Command | What it does |
| --- | --- |
| `/review <source>` | Process external review feedback and fix the harness so the same miss does not recur |
| `/handoff` | Write an end-of-session briefing for a fresh agent |
| `/prune` | Find dead code, with a reason attached to each verdict |
| `/gardener` | Weekly: prune report plus proposed checks for mistakes agents keep repeating (proposals only) |
| `/gh-issue` | File a GitHub issue |

**Skills you ask for by name**

| Skill | Use it for |
| --- | --- |
| `discover` | Check what is true before planning. Reads the knowledge base first, then sends read-only sub-agents to verify the rest |
| `document` | Keep a living HTML page for a topic: why, how it works layer by layer, open questions, and a collapsed "For agents" section that holds notes and links. A `## document` section in project-rules.md overrides its defaults |
| `anti-slop-writing` | Review or rewrite prose so it does not read like generic LLM output |
| `win-condition` | Define the end-to-end check for an epic |
| `quick` | Small, low-risk fixes. One reviewer instead of three, still a real branch and PR. It refuses anything risky and hands off to `/work` |
| `copy-harness` | Install this harness in another repo by running `harness-loop/install_harness.py` from a clone of agent-workflow |

## Quick start

1. From a checkout of this repo, install a pinned version into your project: `python3 harness-loop/install_harness.py --commit <ref> --target <your project>`. It copies the committed `.claude/` and `AGENTS.md` at that commit and records the commit in `.claude/HARNESS_VERSION`.
   An add-on dir (`--addon <dir>`) holds a project's private skills and rules, copied over the base. Its optional `.skipbase` opts the project out of base pieces it already gets elsewhere: `path <prefix>` skips base files, `setting <a.b>` and `hook <Event> <matcher>` drop entries from the installed `settings.json`. Unmatched entries are an error. Its optional `settings.add.json` adds to the installed `settings.json` instead of replacing it: hook groups are appended to their event, other keys merge in (an identical group or a shape conflict is an error), so one extra project hook no longer needs a forked settings file. A skill dir that is a symlink in your project is left in place and skipped, with a note saying whether it matches the base copy.
2. Start your project's CLAUDE.md from `templates/CLAUDE.md` (the installer does not copy it). Fill in your build, test and lint commands, and the dev environment an agent can safely break.
3. `/plan "your feature"`, then `/work <epic-id>`.

## How it works

[EXAMPLE.md](EXAMPLE.md) walks one feature through the whole loop: a new endpoint on an app that already has several.

In short: `/plan` turns a feature into tasks with dependencies and a win condition. `/work` takes the unblocked tasks, gives each to an implementer in its own worktree, runs three reviewers in parallel and opens a PR. By default you merge each PR before the next task starts, and `/merged` closes the task and unblocks it. In autonomous mode the coordinator stacks PRs on each other and loops until the win condition passes. Merges stay yours either way.

## agent-cli

`.claude/bin/agent-cli` (Python 3.9+, stdlib only) is one command for the chores agents otherwise script by hand: eval verdicts today, with worktrees, PR checks, waits and locks to follow. A SessionStart hook puts it on PATH and exports `CLAUDE_PROJECT_DIR` to Bash calls (`agent-cli self env`; outside Claude Code, `agent-cli self install --bin-dir <dir>`), and a PreToolUse hook denies or warns on hand-rolled versions of those chores (see `## Rule -> enforcer` in AGENTS.md). Every command has layered `--help` ending in examples, `--json` output and fixed exit codes (0 ok, 1 fail, 2 refused, 3 blocked, 4 timeout, 5 partial). A project plugs in through seams, files in its own `.claude/agent-cli-hooks/`: `path` (dirs of its own CLIs, listed in `agent-cli --help` and added to PATH), `command-prefixes` (wrapper words its agents put before commands), `subcommand-tools` (its multi-command tools, whose second word the shape recorder keeps) and `pretooluse-rules.json` (its own rules, whose `match` and `unless` can use `{CMD}` for command position and `{BODY}` for a loop body; `"unless_env": "NAME=value"` switches a rule off while the environment has NAME=value). Project CLIs can `from agent_cli.core import build_parser, Exit, emit, die` after putting `agent-cli lib path` on `sys.path`.

## Looping the plan review

`/plan` runs the plan reviewer once after the tasks are filed, and shows you what it found. To keep going until it approves, say so in the same message: "run the plan reviewer again after each fix until it approves." The harness does not loop on its own. You decide when you trust the plan.

## Auto-handoff at 256k tokens

Model quality drops as a session's context fills. Published long-context scores hold roughly flat to about 256k tokens and fall steeply after that (GPT-5.4 on MRCR v2: 79% at 128k-256k, 57.5% at 256k-512k, 36.6% at 512k-1M). So the harness compacts at 256k and treats the compaction summary as a handoff, letting the same session carry on without anyone typing.

- `.claude/settings.json` sets `"autoCompactWindow": 256000`. Change that number to move the trigger.
- The summary follows the `## Compact Instructions` section in `CLAUDE.md`: what was verified and how, what was ruled out and why, open items with one next action each, and a closing TLDR/Next block. That section is the whole handoff skill pasted in, because compaction can't run skills or open files. After editing `.claude/skills/handoff/SKILL.md`, run `python3 .claude/hooks/sync-compact-instructions.py .claude/skills/handoff/SKILL.md CLAUDE.md` to refresh it. Keep that section when you replace the template `CLAUDE.md` with your own.
- After compaction, `.claude/hooks/save-compact-summary.sh` writes the summary to `~/.claude/handoffs/<date>-<time>-compact-<first 8 chars of session id>.md`. Each session gets its own file, so parallel agents never share one.
- A second PostCompact hook (`asyncRewake`) wakes the session about 2 seconds later and tells it to continue from the summary's Next line. Claude Code shows this as a "Stop hook blocking error" notification. That label is expected; the notification is the wake-up.
- A SessionStart hook with the `compact` matcher repeats the rule: pick up from TLDR/Next, do not re-check what was verified, do not retry what was ruled out.

If you also have these hooks in `~/.claude/settings.json`, remove them there. Otherwise both copies fire and the session gets woken twice.

## Parts you can swap

The loop is the same everywhere. These pieces are the ones this repo happens to use, and each has a plain-language role you can fill another way.

| Role | Used here | Another way |
| --- | --- | --- |
| Task tracker with dependencies | [beads](https://github.com/jdelfino/beads) on Dolt | Any tracker where a task can block another and carry a long description |
| Isolated workspace per task | git worktree | A separate clone or container |
| Code host and PRs | GitHub and `gh` | Any host with pull requests |
| Dev copy of the system | A database branch plus a dev deploy | A docker-compose stack, a staging environment, a seeded local database |
| Quality gates | Commands listed in `CLAUDE.md` | Whatever your project runs in CI |

The win condition and the per-task acceptance check have to run against the dev copy, so that is the one row you cannot leave empty.

## Architecture

```
.claude/
  commands/         Slash command routers (plan.md, work.md, merged.md, ...)
  skills/           Agent behavior
    coordinator/    Picks tasks, runs implementers and reviewers, opens PRs
    planner/        Turns a request into tasks and a win condition
    implementer/    Test-first development in one worktree
    reviewer-*/     Plan, correctness, tests, architecture
    win-condition/  Defines the end-to-end check for an epic
    discover/       Knowledge-base lookup and read-only verification
    document/       Living HTML page for a topic
    anti-slop-writing/  Prose review and rewrite against generic LLM style
    quick/          Lightweight flow for small fixes
    standards/      Shared rules injected into reviewers, and which model does which item
  agents/           Subagent definitions (implementer, quick-reviewer)
  hooks/            Task-database sync, and a check that reviewers got their standards
  bin/agent-cli     Shared chores CLI; its package and tests live in cli/
  settings.json     Permissions, plugins, hooks
AGENTS.md           Loaded into every session: workflow rules and task tracker usage
CLAUDE.md           Your project's build, test and lint commands
.beads/             Task database (Dolt)
```

## Requirements

- [Claude Code](https://claude.ai/code) CLI
- [beads](https://github.com/jdelfino/beads) and [Dolt](https://docs.dolthub.com/introduction/installation)
- `gh` CLI, authenticated
- git, `jq`, `python3` (the `discover` skill's index script)

## License

MIT