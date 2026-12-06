---
name: copy-harness
disable-model-invocation: true
description: Install this agent harness into another repo that is already cloned, so /plan, /work, /merged, /handoff and the other skills and commands work there. Use it whenever someone wants to move, copy, port, install, set up or refresh the harness, "our skills", "the workflow" or "the slash commands" in another repo or folder, even if they never say "harness". Invoked via /copy-harness <path-to-repo>.
---

# Copy the harness into another repo

The installer in agent-workflow does this job. It lives in `harness-loop/`, which is never installed into target repos, so run it from a clone of agent-workflow:

1. If `AGENT_WORKFLOW_DIR` is unset, tell the user to clone github.com/nguyenv119/agent-workflow and set `AGENT_WORKFLOW_DIR` to that clone, then stop until they have.
2. Run `python3 "$AGENT_WORKFLOW_DIR/harness-loop/install_harness.py" --commit main --target <repo> [--addon <dir>]`. Pass `--addon` only when the user names a private add-on directory (project-only skills and `project-rules.md`, laid out like `.claude/`).
3. If it exits 2, relay its message as-is. A previous install needs `--force`, which deletes only the files that install's manifest lists.
4. Report the commit it printed and the number of files installed.

`agent-cli pr status|wait|land` read four optional lines from the target's `.claude/project-rules.md`, under `## coordinator`. Tell the user they can add them with their repo's real check names (exact, case-sensitive); without `required-checks:` every non-skipped check is required:

```
## coordinator
required-checks: <test check>, <lint check>, <preview deploy check>
advisory-checks: <bot reviewer check>
preview-check: <preview deploy check>
canary-check: harness-canary
```

If PRs in another repo have different check names, add a line keyed by that repo's slug, e.g. `required-checks[<owner>/<repo>]: <its test check>` (same form for the other keys). It replaces the plain line for PRs in that repo, whether `--repo` names it or the command runs in a checkout of it.

`canary-check:` names the commit status a PR touching harness paths also needs before it is green; `none` turns that off. Without the line, such PRs in a repo with `.claude/HARNESS_VERSION` or `harness-loop/loop.py` wait for the `harness-canary` status that `agent-cli harness canary --pr <n>` posts from a laptop.

One more optional line under `## coordinator` widens what counts as a CLI bead (the coordinator then loads the cli-for-agents skill and gives reviewers its checklist). Without it, only beads touching agent-cli's own code (`cli/` or `bin/agent-cli` under `.claude`) count:

```
## coordinator
cli-paths: <dir of the project's own CLI>/, <another CLI dir>/
```

The weekly gardener's Pass 3 (`agent-cli hook scan`) reads one more optional line, under `## gardener`: the dirs whose scripts it counts for chores still done by hand (comma-separated, relative to the repo root). Without it, Pass 3 is skipped:

```
## gardener
scan-dirs: <dir with eval or helper scripts>, <another dir>
```

`agent-cli repeats` (command shapes typed by hand in 3+ sessions) drops shapes that already start with a command. It knows `agent-cli`; the target can name its own CLIs on an optional line under `## repeats`, so their calls are not reported as uncovered chores:

```
## repeats
commands: <project cli>, <another cli>
cli-phrases: <one regex for the user's own "make this a command" phrasing>
```

`cli-phrases:` is optional too: the UserPromptSubmit hook already knows "should be a CLI", "make this a command", "turn this into a CLI" and "we keep typing this", and adds this regex (case-insensitive) to them.
