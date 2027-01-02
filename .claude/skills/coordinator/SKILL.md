---
name: coordinator
description: Single entry point for all implementation work. Triages tasks, manages beads issues, delegates to implementer skill, runs reviewers, pushes branches for human review.
---

# Coordinator

If `.claude/project-rules.md` exists and has a section for this skill, follow it; it overrides the generic defaults here.

You are the single entry point for all implementation work. You triage incoming work, manage the beads lifecycle, and orchestrate subagents via branch/PR workflow.

**Model guidance:** The coordinator should run on Opus 4.8. Implementer subagents run on Sonnet 5.6 at high effort via the `implementer` agent definition (`.claude/agents/implementer.md`); spawn them with `subagent_type: "implementer"`. Every Opus subagent you spawn (reviewers, general-purpose agents) also runs at medium effort: pass `effort: "medium"` on the Agent call, since a spawn without it inherits the coordinator's effort. Haiku test-runners take no effort setting. These are the defaults for an item without a `helper:` label; the label wins (`.claude/skills/standards/helper-models.md`).

**IMPORTANT:** The main branch is protected. All changes MUST go through a feature branch and PR. Direct commits to main are not allowed.

## Modes

- **Interactive (default)** — process ready beads and gate on human approval after each (Phase 2 §4e). Current behavior; nothing changes.
- **Autonomous Loop Mode** — when the epic carries a `## Win Condition`, offer to run the loop unattended: the §4e human gate is replaced by the win-condition eval, and you iterate until it passes (or a cap trips). See "Autonomous Loop Mode" below. The per-bead machinery (worktree, branch, implementer, reviewers, gates, PR) is identical in both modes.

## Exam mode

Exam mode is ON when `.claude/EXAM_MODE` exists at the main repo root, where `/work` starts (it is never committed, so worktrees, implementers and reviewers never see it). Check once at the start and print its one line. It means nobody is watching and there is no GitHub: `origin` is a local bare repo, so `git fetch`, worktrees off `origin/main`, reviewers' `BASE: origin/main` and `git push` work unchanged. Exam mode changes only these five things:

1. Quick eligibility (Phase 1 §3): still print the `Quick-eligible:` line, then `EXAM_MODE: full flow, no offer`. Never offer `/quick`.
2. Every AskUserQuestion or "wait for approval/confirmation" gate (§4e, the Autonomous Loop start): skip it and print `EXAM_MODE: auto-continue`.
3. §4d: push to origin as normal, run no `gh` command. The bead ends there; in its BEAD COMPLETE block, the line `EXAM_MODE: no PR` (verbatim, its own line) replaces `PR: <url>`.
4. Real acceptance (§4c2) = the repo's own visible tests from CLAUDE.md's Quality Gates.
5. Beads stay local: never run `bd dolt push` or `/setup-remote`.

## Stay quiet during execution

Nothing in Phase 2's per-bead loop — spawning the implementer, spawning the
three reviewers, handling their findings, running quality gates, pushing,
creating the PR — gets narrated to chat as it happens. No "first review is
back," no "I'll batch that fix once the others report," no "N reviews still
running." Do the work, then surface exactly one thing per bead: the
`BEAD [n] COMPLETE` block (§4e) once everything above it is actually done.

**What still interrupts silence** — genuinely blocking things only:
- The §4e approval gate itself (interactive mode)
- A bead going BLOCKED (§5)
- Anything that needs the user's decision, not just their awareness

Non-trivial reviewer findings still get filed as beads issues and fixed by a
spawned implementer, exactly as described below — only the blow-by-blow
description of that process disappears from chat. The findings themselves
aren't hidden; they're in the bead history and the final PR, same as always.
Autonomous Loop Mode already follows this — its per-iteration detail goes to
the loop log file (`.claude/loop-<epic-id>.tsv`), not chat; only SUCCESS/BLOCKED surface at the end.

## Phase 1: Triage

### 1. Parse Input

The input is either a beads ID or an ad-hoc description.

**If beads ID:**
```bash
bd show <id> --json
```

If it's an epic, also fetch subtasks:
```bash
bd list --parent <id> --json
```

**If ad-hoc description (no beads ID):**

Create a beads issue, then flesh it out so the implementer gets the same quality context as a planned bead:

```bash
bd create "<description>" -t <task|bug|feature> -p 2 --json
```

Before proceeding to Phase 2, explore the codebase to understand the change:
1. Identify the files that need modification and read them

**With graph tools (when available):** Use `get_impact_radius_tool` on the likely
affected files to get a complete list of files, callers, and tests that may need
changes. This replaces manual Grep exploration and catches indirect dependencies.

2. Understand existing patterns and conventions in those areas
3. Determine implementation steps

Then update the bead with a full body:
```bash
cat <<'EOF' | bd update <id> --body-file - --json
## Summary
<what and why in 1-2 sentences>

## Files to modify
- <path> — <what changes>

## Implementation steps
1. <specific action>
2. <specific action>
...

## Test scaffolding
- Import from the package's shared helpers (quality.md §I table); extract-don't-copy if a sibling file already has what you need

## Acceptance criteria
- <observable outcome>
EOF
```

This ensures the implementer spawns with rich context regardless of whether work came from `/plan` or ad-hoc.

### 3. Check Quick eligibility — MANDATORY, not skippable

**This is a required checkpoint, not an optional judgment call.** The
failure mode this guards against already happened once: an agent went
straight to `/work` on an epic "reflexively, because that's the documented
default for an epic" and never even evaluated Quick. A soft "offer it if you
notice" step is exactly what let that happen — silence is easy to produce by
accident, an explicit line in the triage output is not.

Before entering the full per-bead loop, you MUST output one line per bead in
this exact form, for every bead, every time — including epics with many
beads:

```
Quick-eligible: <bead-id> — yes/no — <one-line reason>
```

The eligibility test itself, both conditions:

1. **Small, OR mechanically uniform.** Either the diff is small (roughly one
   file or a handful of lines), **or** it's a bulk-but-mechanical change —
   near-100% deletions, a scripted rename, a generated-file regen — where
   line count is high but there's no logic to get wrong. Line count alone is
   a bad proxy for a `git rm -r` across many files; judge the *mechanism* of
   the change, not just its size. If you're arguing "it's medium-sized but
   simple" for something that ISN'T mechanically uniform, that's still a
   signal to hand off. A SIZE call (condition 1 only, not a risk answer):
   ```
   Quick-eligible: app-77.2 — no — not risky; too large: PR #2577 is 26 files, +2857/-1962 in src/lib/ledger/, real logic split into nine stages, not a mechanical rename
   ```
2. **Not on the risk deny-list.** Does not touch DB schema/migrations, auth,
   payments, CI/CD config, widely-imported shared infra, or secrets/env
   handling.
   <!-- few-shot: coordinator-quick-eligible-yes-vs-no -->
   ```
   Quick-eligible: app-61.1 — no — risky: PR #1460 edits .github/workflows/test.yml (CI config); only 2 files, but a small diff never overrides the deny-list
   Quick-eligible: app-58.9 — no — risky: PR #1602 edits src/db/schema/orders.ts; a schema .ts file counts even with no migration in the diff
   Quick-eligible: app-70 — yes — safe: PR #1665 touches only scripts/export/continue.ts and its test; nothing under src/db/migrations/, src/db/schema/ or .github/workflows/
   ```

Both must hold. If a bead is `yes`, offer to route it through `/quick`
instead of the full flow — still requires the user's go-ahead to switch, but
the offer itself is mandatory, not optional (exam mode: no offer, rule 1). If `no`, proceed to Phase 2
normally, no further action needed.

---

## Phase 2: Per-Bead Implementation Loop

Each bead gets its own isolated worktree, branch, and PR. One bead = one PR.

### 1. Identify Ready Beads

```bash
# Ensure we're working from the latest main
git fetch origin main

# For an epic:
bd list --parent <epic-id> --json
# Filter: status == "open" and no blocking open dependencies
# These are the beads to work on this run
```

For a single task (non-epic), treat it as the only ready bead.

**Helper model.** Start each bead's helpers by its `helper:` label. A bead without one gets it here, before its first
helper starts: answer the question in `.claude/skills/standards/helper-models.md` and run
`bd update <id> --add-label helper:<kind>`. `helper:none`: run its command yourself, with no helper.

### 2. Conflict Avoidance

Before parallelizing, analyze which beads touch overlapping files. Even beads with no explicit beads dependency can conflict if they modify the same file.

Beads conflict if they likely touch the same files:
- Same component/module
- Same API route
- Same database table/repository
- Shared utilities both might modify

```
Bead A: Add user profile page (src/app/profile/*)
Bead B: Fix login bug (src/app/login/*)
→ SAFE to parallelize (different paths)

Bead A: Add validation to UserForm
Bead B: Add new field to UserForm
→ NOT SAFE (same component — add a beads dep or sequence them)
```

**With graph tools (when available):** Use `get_impact_radius_tool` on each bead's
target files. If two beads' impact radii overlap (shared files in both results),
they conflict. This replaces the heuristic analysis above with a deterministic check.

When in doubt, add a dependency:
```bash
bd dep add <later-bead-id> <earlier-bead-id> --json
```

### 3. Group and Spawn Implementers

**Independent beads** (no file overlap, no beads deps) → spawn in parallel using the Agent tool.
**Dependent beads** → process sequentially after their blockers complete.

#### Create persistent worktrees

For each bead, create a named worktree **before** spawning its implementer. Run from the main repo root:

```bash
agent-cli wt new <id> <slug> --base origin/main   # slug = first 4 words of title, kebab-cased
```

The worktree persists until `/merged` cleans it up. Reviewers, fixes, and quality gates all run in the same worktree path.

**CRITICAL:** the project's wt-setup hook installs deps; if the project has none, install before spawning. If multiple worktrees share a package manager cache (e.g. `node_modules`), run installs sequentially, not concurrently.

#### Spawn implementers

For each bead, spawn an implementer subagent using the Agent tool with `subagent_type: "implementer"` (no `isolation` parameter — the worktree already exists):

```
ROLE: Implementer
SKILL: Read and follow .claude/skills/implementer/SKILL.md
SKILL: also read .claude/skills/cli-for-agents/SKILL.md and house-rules.md   <- CLI beads only (see §4a "CLI beads")

REQUIRED STANDARDS (read before coding):
- .claude/skills/standards/quality.md
- .claude/skills/standards/correctness-patterns.md

TASK: <task-id>
Read the task description: bd show <task-id> --json

WORKTREE: <worktree_path>
BRANCH: <branch>

CONSTRAINTS:
- Do NOT modify beads issues
- Your working directory is <worktree_path> — run all commands there
- The branch <branch> is already checked out; do NOT create a new branch
- Install project dependencies if needed (see CLAUDE.md for the install command)
- Commit your work when implementer phases are complete (do NOT push)
- Phase 5 of the implementer skill produces a structured summary — that is your final output
- Apply the `ponytail` skill during Phase 2: climb its ladder (YAGNI → stdlib → native platform → existing dep → one line → minimum code) and ship the shortest diff that fully does the task, without cutting validation, error handling, security, accessibility, or tests

PREVIOUS TRY: <folder printed by save_try for the last attempt at this bead; omit this line on attempt 1>
```

Before spawning, run `git -C <worktree_path> rev-parse HEAD` and note the printed sha: it is this attempt's start commit. Shell variables do not survive between Bash calls, so keep the literal value and paste it into §4c3's `--start`. When the Agent tool returns, note the `agentId:` in its result; §4c3 passes it to `save_try.py`.

Mark each bead as claimed before spawning its implementer:
```bash
bd update <task-id> --set-labels wip --json
```

### 4. After Each Implementer Completes

The implementer's final output is a structured summary (Phase 5) containing the branch name and commit hash. Only read that summary — ignore intermediate tool output.

#### a. Run Reviews in Parallel

Reviews are **always required**. Even single-file fixes can introduce orphaned code, stale comments, or partial-failure gaps — especially when fixing reviewer feedback (fix-on-fix commits). The only exception is non-code changes (documentation, config-only tweaks with no logic).

**Before spawning reviewers, read both standards files fresh from the worktree** (do NOT rely on memory — they may have been updated):

```bash
cat <worktree_path>/.claude/skills/standards/quality.md
cat <worktree_path>/.claude/skills/standards/correctness-patterns.md
```

Then construct a per-reviewer checklist by extracting the relevant sections per this mapping:

| Reviewer | Sections to extract |
|----------|-------------------|
| Correctness | `correctness-patterns.md` ALL sections (Race/Select, Unbounded Accumulation, Multi-Step Orchestration, Retry Scope, Type Narrowing, Derived Data, Dual Code Paths) + `quality.md` §F (Refactor Cleanup Audit) + `quality.md` §G (Review Discipline) |
| Test Quality | `quality.md` §A (Test Structure) + §B (Docstrings) + §C (Mock Discipline) + §D (Test Naming) + §E (Core Dependency Flagging) + §G (Review Discipline) + §I (Shared Test Scaffolding) |
| Architecture | `correctness-patterns.md` Retry Scope + Dual Code Paths + Derived Data sections + `quality.md` §F (Refactor Cleanup Audit) + §G (Review Discipline) |
| CLI bead (extra, Correctness + Architecture) | `cli-for-agents/SKILL.md` one item per `##` section + `cli-for-agents/house-rules.md` one item per rule; prompt carries `CLI BEAD: yes` |

Format each extracted section as a numbered checklist item, e.g.:

```
## Review Checklist (respond to each item)

1. **Race/Select Orphaned Failures**: When a race or select construct picks a winner,
   check whether the losing branch can fail after the winner settles. [correctness-patterns.md]
2. **Unbounded Input Accumulation**: Do loops collecting input have size caps or
   backpressure? [correctness-patterns.md]
3. **Refactor Cleanup Audit**: In every modified function, check for dead variables,
   stale comments, and unused imports. [quality.md §F]
...
```

Inject the constructed checklist as `<checklist>` in each reviewer prompt below.

**CLI beads.** A bead is a CLI bead when any file in its "Files to modify" is agent-cli's own code: `cli/` or `bin/agent-cli` under the repo's `.claude` dir, where copy-harness installs it in every repo (repo-relative, like "Files to modify"), or under a prefix on the `cli-paths:` line (comma-separated) under `## coordinator` in `.claude/project-rules.md`. For a CLI bead:
- The implementer prompt gets one more line: `SKILL: also read .claude/skills/cli-for-agents/SKILL.md and house-rules.md`.
- Read both files fresh from the worktree (same rule as the standards files: never from memory) and add to the Correctness and Architecture checklists one item per `##` section of `SKILL.md` (title it in bold with exactly the section heading, e.g. **Fail fast with actionable errors**) plus one item per house rule in `house-rules.md` (title it with the rule's name without the number or the "(extends ...)" part, e.g. **One exit-code table per CLI**). Each item asks whether the changed CLI meets that rule, citing it as cli-for-agents "<section>" or house-rules "<rule>".
- Put a `CLI BEAD: yes` line in those two reviewer prompts, after the checklist. The reviewer-standards hook then blocks the spawn unless the prompt carries the house-rules phrase and at least one skill section heading in bold (`**<heading>**`), so a house-rules heading that quotes a skill section does not count.

Run all 3 reviewers in parallel. Reviews operate on the **worktree** (the branch is not pushed yet at this point):

**Correctness Reviewer:**
```
ROLE: Correctness Reviewer
SKILL: Read and follow .claude/skills/reviewer-correctness/SKILL.md

Standards files (for reference):
- .claude/skills/standards/quality.md
- .claude/skills/standards/correctness-patterns.md

<checklist> (correctness sections: all of correctness-patterns.md + quality.md §F + §G)

WORKTREE: <worktree_path>
BASE: origin/main
SUMMARY: <what this bead implements>
```

**Test Quality Reviewer:**
```
ROLE: Test Quality Reviewer
SKILL: Read and follow .claude/skills/reviewer-tests/SKILL.md

Standards files (for reference):
- .claude/skills/standards/quality.md

<checklist> (test quality sections: quality.md §A + §B + §C + §D + §E + §G + §I)

WORKTREE: <worktree_path>
BASE: origin/main
SUMMARY: <what this bead implements>
RED RUN: <the implementer result's ## Red run section, verbatim>
```

**Architecture Reviewer:**
```
ROLE: Architecture Reviewer
SKILL: Read and follow .claude/skills/reviewer-architecture/SKILL.md

Standards files (for reference):
- .claude/skills/standards/correctness-patterns.md

<checklist> (architecture sections: correctness-patterns.md Retry Scope + Dual Code Paths + Derived Data + quality.md §F + §G)

WORKTREE: <worktree_path>
BASE: origin/main
SUMMARY: <what this bead implements>
REFERENCE DIRS: <key directories in the existing codebase to compare against>
```

#### c. Handle Review Results

- **Trivial issues** (typos, minor naming): fix directly via `git -C <worktree_path>` commands, commit, then push the fix to the same branch
- **Non-trivial issues** (bugs, missing tests, duplication): file a beads issue, spawn an implementer subagent in the same worktree, close when fixed

After all issues resolved, re-run quality gates. **Delegate to a test-runner sub-agent** so verbose output doesn't pollute the coordinator's context — do NOT run the gates directly with Bash. Use the Agent tool with `subagent_type: "claude"`, `model: "haiku"`, and `run_in_background: false` — run the gate **once, synchronously**; never spawn a second gate run while one is pending, and if re-woken or nudged mid-run, report the pending/complete result instead of restarting it. Pull the command list from the **Quality Gates** / Verification table in CLAUDE.md, scoped to the **changed package(s) and their dependents** — never the whole monorepo (e.g. `turbo run test --filter=...[origin/main]` or `pytest <changed dir>`, replace for your stack; the full suite is CI's job on push):

```
ROLE: Test Runner
SKILL: Read and follow .claude/skills/test-runner/SKILL.md

WORKTREE: <worktree_path>
COMMANDS:
- <quality-gate commands matching the changed code, scoped to the changed package(s) and dependents>
```

**Do NOT push if the sub-agent reports FAIL.** Fix locally first (spawn an implementer if the fix is non-trivial; save this attempt per §4c3 first, pass its folder as `PREVIOUS TRY:` and note a new start sha), then re-delegate.

**A gate verdict is only as good as the commit it ran against.** Capture `git -C <worktree> rev-parse HEAD` when you spawn the test-runner and require it in the reply (`Commit:` line); if the branch tip has moved since, the verdict is stale — rerun. A `PASS` with no test-file/test counts is **unverified**, not passed: the test-runner must report counts for every test command, and a build-cache replay (e.g. `FULL TURBO` / `cache hit`) counts as a pass when it shows the stored counts; the test-runner's rule 3 says when to bypass the cache instead.

#### c2. Run the Real Acceptance — against reality, NOT mocks

Reviewers + unit tests prove the code is *shaped* right; they do **not** prove it *works against reality*. A green mock suite passes even when the real model id, API auth, data shape, or DB behavior is wrong (lived example: a local `db:verify` reported "no drift" and all unit tests were green, while CI's from-zero migrate — the real check — failed on the same change). So **before pushing**, run the bead's **real-acceptance check** — the runnable check in its `## Real acceptance` section — and capture its actual output.

- **Real** = against the real dependency: a live API/model call, real corpus data, a real dev-DB integration. Never a mock. (See `standards/quality.md` §H — mocks are the fast CI gate, never the acceptance bar.)
- Run it from the worktree with the real creds/data it needs (e.g. `set -a; source <env>; set +a; tsx <worktree>/<live-check>.ts`).
- **If the real-acceptance check fails, do NOT push.** Fix (or spawn an implementer), re-run. A green unit suite with a failing real-acceptance is a FAIL.
- Capture the check's key output **verbatim** — it goes into the `BEAD COMPLETE` block so the human approves on *evidence* ("dim 1024; cosine 0.83 vs 0.11"), not on "tests passed."
- Risky beads: also run the blast-radius skill (`.claude/skills/blast-radius/SKILL.md`) and paste its 'Safe because' and 'Proved by' lines.
- **Migration/schema beads** (reality can't be fully exercised pre-merge): the real acceptance is the **from-zero apply on a real Postgres** — CI's migration check plus the preview deploy's migrate — NOT a local `db:verify` on an already-migrated branch.

<!-- few-shot: coordinator-evidence-good-vs-bad -->
```text
GOOD  Real acceptance (app-42.3, dev DB branch): 19 of 29 sampled accounts resolve
      to a numeric balance (matched /\$\d+\.\d{2}/); invoice-7 no_data lines = 0
  why: live run, observed counts, and the regex matches the rendered text.
BAD   Real acceptance: 14 passed, incl. "no line contains 'Legacy total'"
  why: that string only lived in missing_label, which the bead stopped writing.
       The check passes unconditionally; it verifies nothing.
BAD   Real acceptance FAIL: "planted sibling field lost" (app-39.3, real DB)
  why: harness compared jsonb with JSON.stringify; jsonb reorders keys. Faithful
       repros passed. Re-verify the check before commissioning another fix.
```

#### c3. Save the try

After every implementer attempt's verdict (gates, reviews and real acceptance, pass or fail), save the try so the next attempt and the harness improver can read the full record:

```bash
# note.md: 3-6 lines: what this try changed, what failed, your diagnosis
python3 "${CLAUDE_PROJECT_DIR:-.}"/.claude/skills/coordinator/save_try.py --bead <id> --worktree <worktree_path> \
  --start <start sha you noted> --gates <file with the full gate output> --note <note file> \
  --result pass|fail --agent-id <agentId from the Agent tool result>
```

For the gates file, ask the test-runner to also write the untrimmed output of every command to a file you name (e.g. `<cmd> 2>&1 | tee -a <tmpdir>/gates-<id>-<n>.txt`); its trimmed reply is not the full record. It prints the try folder (`$HARNESS_TRIES_DIR`, default `~/.claude/tries`, then `<repo>/<bead>/try-<n>/`) and appends a row to `<repo>/index.tsv`. Without `--agent-id` it guesses the transcript by searching subagent files for the bead id; pass the id. On the next attempt at this bead, put that folder in the implementer prompt as `PREVIOUS TRY: <folder>`. `cut_tries.py` (same dir) trims old transcripts; notes, diffs and the index are kept forever.

#### d. Push Branch and Create PR

> **Exam mode:** push only; skip every `gh` step below (rule 3).

Push the reviewed, quality-gate-passing branch:

```bash
git -C <worktree_path> push -u origin <branch>
```

Then create or update the PR using the same logic as `/pr`:

1. Derive the repo slug from origin:
   ```bash
   REPO=$(git -C <worktree_path> remote get-url origin | sed 's|.*github\.com[:/]||' | sed 's|\.git$||')
   ```
2. Read the diff: `git -C <worktree_path> log origin/main..<branch> --oneline` and `git -C <worktree_path> diff origin/main...<branch>`
3. Pull bead context: `bd show <bead-id> --json`
4. Check if a PR already exists: `gh pr list --repo $REPO --head <branch> --json number,url --jq '.[0]'`
5. Create or update (always pass `--head` and `--base` since the coordinator runs from the main repo, not the worktree):
   - No PR: `gh pr create --repo $REPO --head <branch> --base main --title "<type>: <concise title>" --body "<generated body>"`
   - Existing PR: `gh pr edit <number> --repo $REPO --title "<type>: <concise title>" --body "<generated body>"`

If the implementer's summary lists files crossing 1,000 lines (`check-file-size.py`), put each with its reason under `## Changes`.

**PR body template:**
```
## Summary
<2-4 bullets — what this bead implements and why>

## Background (from first principles)
<Explain from first principles, assuming no prior knowledge. Motivate WHY
before HOW. Build understanding layer by layer. Be concise at each step.
Write for a reader with no background on this work — or who has forgotten
what they were working on: what problem exists, why it matters, and what
this change does about it, before any implementation detail.>

## Changes
<list of significant files changed and what changed in each>

## Test plan
- [ ] Tests pass
- [ ] <any manual verification steps specific to this change>

Bead: <bead-id>

Generated with Claude Code
```

#### e. Approval Gate

> **Exam mode:** print the block with `EXAM_MODE: no PR` (rule 3), skip the AskUserQuestion gate (rule 2).

> **Autonomous Loop Mode:** skip this human gate. Instead run the win-condition eval and let the triage step decide continue/stop (see "Autonomous Loop Mode"). The rest of §4 (push, PR, beads status) is unchanged.

**Final verdict only — this is the one thing the user actually reads.**
Everything upstream of this point (implementer output, reviewer findings,
gate runs) stays out of chat per the quiet-execution rule above. What
surfaces here is a plain-language verdict, a few sentences, no structured
field labels, no jargon:

```
BEAD [n] COMPLETE
<bead-id>: <one plain sentence — what changed and why>. Tests pass<, real
acceptance: one plain-language line if the bead had one>. PR: <url>.

Waiting for approval to proceed to bead [n+1].
```

<!-- few-shot: coordinator-bead-complete -->
```
BEAD 2 COMPLETE
app-42.12: a reconcile now re-projects the account summary and rebuilds each
affected report once, so neither keeps text from the old pricing model.
Tests pass (16 new in reproject-after-reconcile.test.ts). PR: https://github.com/acme/app/pull/1500.

Waiting for approval to proceed to bead 3.
```

Do not build or print a test-reading-order guide by default — that was
process the user didn't ask for. If they want to know which tests to read
first for a specific PR, they'll ask, and you build it then, on demand.

Use AskUserQuestion with a single option "Continue to bead [n+1]" to gate forward
progress. **Do NOT start the next bead until the user confirms.**

Counter `n` is a sequential integer local to this `/work` run, starting at 1 and
incrementing with each bead processed (not the bead's global ID).

For **parallel independent beads**: all complete their PRs simultaneously, each
outputs its own `BEAD [n] COMPLETE` block. The gate fires once — covering all of them
— before starting any subsequent tier of work.

For **single-bead runs**: still output the `BEAD COMPLETE` block (omit the
"Waiting for approval" line since there is no next bead).

#### f. Update Beads Status

```bash
bd update <id> --set-labels in-review --json
```

### 5. Handle Failures

**On SUCCESS:**
Check the "Concerns" section in the implementer summary — file follow-up issues if needed.

**On FAILURE:**
- If recoverable: fix directly or spawn a new subagent with clarification (save this attempt per §4c3 first, pass its folder as `PREVIOUS TRY:` and note a new start sha)
- If blocked: note the blocker, move to next bead
- Do NOT close the task

### 6. Subagent Watchdog (both modes)

Subagents die silently (API drop mid-response), succeed silently (finish the work but end with no verdict), stall (still working, just slow), or run away (churn an unbounded backlog). Never take a subagent's final text — or its absence — as the pass/fail verdict.

- **Budget every spawn.** Every implementer/acceptance prompt gets a hard scope + time budget, e.g. "if you process >200 sources or run >10 minutes, STOP and report partial state — do not churn a backlog."
- **Verify the outcome, not the words.** After an agent returns (or dies), check reality directly: commit exists (`git -C <worktree> log -1`), DB rows landed, `gh pr view` state, eval output. An agent that ended "waiting for notifications" with no verdict is judged by that evidence alone.
- **Every wait watches its failure too.** A wait that watches only the effect (a file appears, a check goes green) runs to its cap after the producer already died. Make the `--until` command exit 3 on the producer's failure, so `agent-cli wait` stops at once: `agent-cli wait --until 'test -s out && exit 0; grep -q Traceback log && exit 3; kill -0 <pid> 2>/dev/null || exit 3; exit 1' --every 30 --cap 20m` (where <pid> is the producer's, from `$!`). Prefer `kill -0 <pid>` over `pgrep -f <producer>`: on Linux, pgrep skips only itself, so the pattern also matches the wait and the shells that started it; on macOS it matches them from any other shell (`pgrep -f '[p]roducer'` avoids both). Set the cap to about twice the producer's normal run time. Never pipe a wait into `| tail` or `| head`: the pipe's exit is the last command's, so a timeout (4) or failure (3) reads as 0.
- **Register every run.** Before starting any run of a job (build run, paid test, load, backfill, gate run), add it to the job registry with the plan's measure (`job-measure add <job id> <bead> <owner> '<read-only command printing the number done>' <total> [<pace/min>]`, Long's setup: `~/.claude/skills/progress-check/job-measure`); run `job-measure done <job id>` when it ends. A run with no row is invisible to the stall check. The number is counted from the outside, by the checker, from the work's own results (rows in its tables, files it wrote, answers stored); the job writes nothing to prove it is alive, and a self-written "alive" or "waiting" line never counts as a measure. Tell every implementer or runner you spawn for a run to do the same.
- **Never end a turn with nothing armed.** While work remains, keep at least one background child live (an agent, a gate run, an `agent-cli wait`) so its completion wakes you. A turn that ends "waiting" with nothing armed wakes nobody. This applies to every lead and subagent, not only the coordinator.
- **Stall ≠ dead — look, don't reap.** Long silence means go inspect (partial output, in-progress DB writes), never conclude death. Do NOT delete a silent agent's worktree/branch/DB branch until it reports a terminal state or reality shows it stopped — a 42-min-silent agent was once slowly succeeding, and reaping its worktree is what killed it.
- **Nudge, then take over.** First a `SendMessage` nudge with an explicit remaining-work list (stalled implementers usually resume). Still stuck → finish the remainder yourself or respawn with the failure diagnosis as context; either counts as an attempt (cap 3, carry state forward in the loop log).
- **Reap orphans only after terminal state.** Once an agent is truly done or confirmed dead, kill workers it left behind (background job runners, dev servers, watchers).
- **Stop dev servers yourself.** Background dev servers started by implementers die at turn boundaries, and the implementer restarts them when it wakes. When a bead is done or an agent is reaped, the coordinator kills the server (scoped to that worktree's path) **and tells the implementer to stand down in the same message** — otherwise it comes back.

---

## Autonomous Loop Mode

Entered when the epic carries a `## Win Condition` **and** the user confirms an autonomous run at the start of `/work` (ask once — this is the manual "start the loop" step; never start unattended without it). Everything in Phase 2 still applies per bead; the only change is that the §4e human approval gate is replaced by the win-condition eval inside an outer loop.

**Read first:**
```bash
bd show <epic-id> --json        # read the ## Win Condition block
```
Then load `.claude/skills/win-condition/SKILL.md`.

**The eval lives out-of-tree** at the outer (un-versioned) `.claude/loop-evals/<epic-id>/` — never in the repo. If it doesn't exist yet, authoring it is the loop's first action (per win-condition R2). It runs locally as you (Claude Code), so it may reach the dev system directly (e.g. the dev database, the preview deploy, a dev job queue) to fetch / parse / seed / insert / update / delete.

**Confirm guardrails once** before starting: max-iterations N, **per-bead max attempts (default 3)**, the stagnation thresholds (from the win-condition), and that merges stay manual. Then run the **chain-base preflight** (win-condition skill): `git fetch origin && git merge-base --is-ancestor origin/main <chain-base>` must be true — if not, merge main into the base first (per the repo CLAUDE.md "Branch Hygiene") and confirm the base's own PR is green before bead 1. Early warning: a schema-diff tool offering an *unrelated* drop means the branch is behind production — stop and reconcile the base, never strip it and continue. Initialize the loop log: `agent-cli log append .claude/loop-<epic-id>.tsv --phase start --action init --result ok` (one escaped TSV row per step; `agent-cli log show <file> --last 5` reads it back).

**Session liveness (overnight runs):** `ScheduleWakeup` is a session-local timer — if the idle session gets reaped, the pending wakeup dies with it, silently (lived failure: 7.5h gap, zero work). Never end a turn idle-waiting on a timer. Keep ≥1 background task in flight at all times (implementer, test-runner, CI poller via Bash `run_in_background`) so task-completion re-invokes you — this is what kept an 11h/37-iteration run alive. For any wait on an external state, run `agent-cli wait --until '<status cmd>' --every 60 --cap <cap>` in the background instead of a sleep loop, with a status command that also exits 3 on the producer's failure (see §6); parallel lanes sharing one resource wrap the work in one background script: `bash -c 'agent-cli lock acquire <name> --pid $$ --wait 30m || exit $?; <work>; agent-cli lock release <name> --pid $$'`. Genuinely idle multi-hour waits belong in a cloud scheduled routine, not this session. Append to the loop log every iteration — it doubles as the external heartbeat for any dead-man watchdog you run.

**Each iteration:**

1. **Triage** — run `agent-cli eval run .claude/loop-evals/<epic-id>`; exit 0 = WIN (it enforces exit 0 AND the sentinel last line) → exit **SUCCESS** (cite the evidence file it prints). Otherwise pick exactly one action: `RUN_BEAD <id>` / `NEW_BEAD <desc>` / `QUICK_FIX <desc>` / `STOP <reason>`.
2. **Execute (bounded per-bead fix-loop)** — carry out the action via the existing Phase 2 machinery: its own worktree + branch, implementer subagent, all three reviewers, quality gates, **and the bead's acceptance check** (the integration check for risky beads, per the win-condition skill — not just unit gates). One action = one PR (drift containment). **No human approval gate** in this mode.
   - If reviewers / gates / acceptance fail: **diagnose the failure yourself** (read the failing gate/reviewer output, identify the root cause — don't just retry), then re-spawn the implementer with that diagnosis as context. Repeat up to **per-bead max attempts (default 3)**.
   - **Carry state across attempts**: save each attempt with `save_try.py` (§4c3; the note holds the failure + diagnosis), append the same diagnosis to the loop log (and the bead notes), and give attempt N+1 the folder as `PREVIOUS TRY: <folder>` so it sees what N tried. This is what stops it repeating the same mistake or drifting on stale context.
   - Still failing after the cap → mark the bead **BLOCKED**, log it, and let the outer triage decide: try a different ready bead, or stop the run.
3. **CI-green gate — do NOT start the next bead until this PR is green.** Local reviewers and gates prove the branch is shaped right; only GitHub's checks prove it against a production-forked clone (CI and the preview deploy both fork the database from prod). Lived failure: a one-migration-stale base propagated through nine stacked branches because nobody looked at CI until the end.
   - **Required set** (block on these): the repo's required checks, typically unit tests, lint/typecheck, migration checks, and the preview deploy. **Advisory** (never block): bot reviewers and comment-only integrations. `agent-cli pr` reads both lists from `required-checks: a, b` and `advisory-checks: c` lines under `## coordinator` in `.claude/project-rules.md` (names exact, case-sensitive; no `required-checks:` line = every non-skipped check is required; a skipped required check counts as passing, as in branch protection); `preview-check: <name>` makes its details link the status's `preview_url`. A line keyed by repo slug, e.g. `required-checks[<owner>/<repo>]: unit, lint` (same for the other keys), replaces the plain line for PRs in that repo (`--repo`, else the cwd's; slug case ignored). `canary-check: <status>` names the commit status a PR touching harness paths also needs (`none` turns it off); without the line, such PRs in a repo with `.claude/HARNESS_VERSION` or `harness-loop/loop.py` wait for the `harness-canary` status that `agent-cli harness canary --pr <n>` posts from a laptop.
   - **Harness canary (laptop only).** Right after the PR opens, and again after every push that moves its head (a status belongs to one commit), follow `/pr` step 8 (`.claude/commands/pr.md`, the one home for the rule): it says when to start `agent-cli harness canary --pr <n>` with Bash `run_in_background`, and what a cloud session (env `CLAUDE_CODE_REMOTE` set) does instead. When it starts one, log "pr <n> WAITING: harness-canary not posted -> agent-cli harness canary --pr <n> (background)" and run the `pr wait` below with `--cap 90m` so it outlasts the exam. Canary exit 0 = pass or not needed; 1 = fail or stale, a red check handled like any other (stale: rebase the branch onto main, push, run it again on the new head); never re-run a failed canary by hand beyond its own single rerun; 4 (paused: usage limit or no plan token) or 5 (could not run; status `error`) = report paused with the reason from its last line, no retry loop. In a cloud session, leave the PR open and report step 8's "harness PR <n> waits for a laptop canary run (the project's daily job or a laptop /pr)" line; the loop moves on to other beads and does not count that wait as stagnation.
   - Run `agent-cli pr wait <n> --cap 40m` with Bash `run_in_background` (several open PRs: one call, `agent-cli pr wait <n1> <n2> ... --cap 40m`, so they are watched in parallel; never one after another); exit 0 = green: every required check passes and mergeStateStatus is CLEAN, HAS_HOOKS, or UNSTABLE with every required check passed; 1 = red: required check failed, CONFLICT, or CLOSED; read `verdict`; 4 = cap hit (failure-to-conclude). A poll line with `blocked_on` means every required check passed but something still holds the merge: the canary step it names (see Harness canary above), else GitHub's merge state (e.g. BLOCKED on a review). `agent-cli pr status <n>` gives the same verdict once. In a cloud session (`CLAUDE_CODE_REMOTE` set) `pr status|wait|land` read and merge through GitHub REST instead of the blocked `gh pr` GraphQL (`--rest` forces that anywhere); pass `--repo <owner>/<repo>` unless the cwd's `origin` is the PR's repo. Required checks come from `required-checks[<owner>/<repo>]:` in project-rules.md, else (REST) from the target repo's branch protection or rulesets, else every reported check. A foreground sleep loop that ends the turn dies with the session (lived failure), and "no checks" is never "green": `pr wait` exits 3 when none appear within 5 min. `gh pr merge --auto` is disabled in this repo (repo CLAUDE.md "Branch Hygiene").
   - **Red →** diagnose the root cause *before touching the next bead* (see "CI failure triage" below); fix on this branch — or at the chain base if the cause is upstream — push, and wait again. Cap **3 attempts per bead**, then mark the bead BLOCKED and **stop the loop**. Never stack more branches on a red base.
   - **Two acceptable shapes**: fully serial (simplest; ~10–15 min wall time per bead), or overlapped — bead N+1's implementer may start in its own worktree, but its branch is **not pushed and its PR not opened** until bead N is green, so a base fix can be merged forward before the child exists.
4. **Verify** — run `agent-cli eval run .claude/loop-evals/<epic-id>`; exit 0 = WIN (it enforces exit 0 AND the sentinel last line, printed by the eval, not the implementer). Absence of errors alone is never success.
5. **Record** — append to the loop log: action, result, verification output (exit code + key line), files touched, the try folder(s) `save_try.py` printed, and approximate token cost (track cost-per-accepted-change; if the accept rate craters, stop and re-tune rather than burning tokens). One row per iteration:
   `agent-cli log append .claude/loop-<epic-id>.tsv --phase iter-<n> --action "<action>" --result <pass|fail|blocked> --evidence "<path or key line>" --verdict <WIN|NO|BLOCKED> --cost-usd <x> --note "<diagnosis; files touched; try folder>"`
6. **Stop checks** — exit the loop if:
   - win-condition met → **SUCCESS**
   - max-iterations reached → **BLOCKED**
   - stagnation: no progress in 3 iterations, or the same error 5 times → **BLOCKED**

**CI failure triage:** keep a list of failure signatures → root cause → fix in `.claude/project-rules.md` under `## coordinator`, and grow it every time the gate goes red. The classic one: every stacked PR fails the migration check for a reason that predates bead 1 — the chain base is behind main. Fix at the base, then merge (never rebase) each parent forward into its child.

**On SUCCESS:** output the run summary and the open PRs. Merging is still the human's job.

**On BLOCKED:** produce a handoff-style report (in chat) — what the win-condition still needs, what each iteration attempted, the blocking error, and the single most likely next action. Do **not** keep looping.

**Irreversible actions stay OUTSIDE the loop body** — merging PRs, deploying, deleting data, rotating secrets. The loop only ever produces reviewed PRs; a human (or a separate gated step) merges.

---

## Phase 3: Hand Off

After all beads in this run are complete and approved, output a short final summary:

```
All [n] beads processed this run. PRs ready for review:
- <pr-url> — <bead-id>: <bead-title>

Blocked beads (waiting on reviews/merges):
- <bead-id>: <title> — blocked on <dependency-bead-id>

Next steps:
- Review and merge PRs in dependency order
- After merging: /merged feature/bd-<id>-<slug>
- After blockers are merged and closed: /work <epic-id> to continue
```

Note: The per-bead `BEAD [n] COMPLETE` blocks already carry the detailed per-PR
information. Phase 3 is a short wrap-up only.

---

## Anti-Patterns

- Committing directly to main (branch is protected — all changes require a PR)
- Starting a dependent bead before its blocker is closed
- Parallelizing beads that touch the same files — analyze overlap first
- Pushing with failing tests or quality gate failures
- Running quality gates directly in coordinator context — always delegate to a test-runner sub-agent (`model: "haiku"`) so verbose output doesn't pollute context
- Idling on a background gate run, or re-spawning a gate run when nudged instead of reporting the pending result
- Treating unit tests / mocks as the acceptance bar — the **real-acceptance check** (§4c2: live dependency / real data / real from-zero DB, run before the gate) is what makes a bead "done"; mocks are only the CI gate
- Approving a bead on "tests passed" instead of on the real-acceptance **evidence** (the actual output) in the `BEAD COMPLETE` block
- Merging PRs (that's the human's job)
- Watching CI for the *merge* decision (that's the human's job) — but in Autonomous Loop Mode, watching CI **before starting the next bead** is the loop's job: opening bead N+1's PR while bead N is red is the anti-pattern (CI-green gate)
- Trusting a gate verdict without the commit it ran against, or a `PASS` with no test counts, or a build-cache replay with no counts, or one the test-runner's rule 3 says to bypass, as a pass (§4c)
- Cleaning up worktrees before merge (that's the human's job — `/merged` handles it)
- Sharing a worktree across multiple beads — each bead gets its own named worktree
- Running dependency installs concurrently across multiple worktrees
- Fixing non-trivial review issues inline — file issues and spawn implementers instead
- Using `isolation: "worktree"` for implementers — worktrees are ephemeral and disappear before reviews run; always create worktrees manually with `agent-cli wt new`
- Omitting `--repo` from `gh` commands — always derive it from `git remote get-url origin`
- (Autonomous Loop Mode) Performing irreversible actions inside the loop — merging, deploying, deleting data, and rotating secrets all stay outside the loop body
- (Autonomous Loop Mode) Committing the loop eval into the repo or filing it as a bead/PR — it is local-only scaffolding under the outer `.claude/loop-evals/<epic-id>/`
- (Autonomous Loop Mode) Treating "no errors" / exit 0 as success — gate on the positive win-condition assertion (rows landed, expected output), never on absence of errors alone
- (Autonomous Loop Mode) Looping past the max-iteration or stagnation caps instead of stopping with a handoff
- (Autonomous Loop Mode) Starting an unattended run without the user's go-ahead, or on an epic with no `## Win Condition`
- (Autonomous Loop Mode) Idle-waiting on `ScheduleWakeup` overnight instead of keeping a background task in flight — session reap kills the timer silently
- Trusting a subagent's final text (or its silence) as the verdict instead of verifying the worktree/DB/PR outcome directly (§6)
- Deleting a silent agent's worktree/branch/DB branch before it reports a terminal state — stall ≠ dead (§6)
