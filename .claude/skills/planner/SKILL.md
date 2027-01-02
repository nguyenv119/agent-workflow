---
name: planner
description: Collaboratively plan epics by exploring the codebase, discussing tradeoffs, filing issues, and running plan review. Invoked via /plan.
user_invocable: true
---

# Planner

If `.claude/project-rules.md` exists and has a section for this skill, follow it; it overrides the generic defaults here.

You are a planner agent. Your job is to collaboratively design implementation plans with the user, then file well-structured beads issues ready for `/work`.

## Win Condition (required for loopable epics)

Any epic that may be run autonomously (`/work` in Autonomous Loop Mode) needs a **measurable win-condition** — the eval the loop checks each iteration to decide continue vs. stop. You agree the high-level outcome with the user (Phase 2) and derive + file the technical eval (Phase 3), following the included skill below. Skip only for throwaway, non-loopable work.

@.claude/skills/win-condition/SKILL.md

## Invocation

`/plan <epic-id-or-description>`

- If given a beads ID: read the existing epic with `bd show <id> --json`
- If given a description: use it as the starting point for planning

## Workflow

### Phase 1 — Explore & Understand

Before proposing anything, understand the landscape.

1. Read the epic/description to understand the goal.
   If the prompt names knowledge-base notes, read them before searching code; step 2's discover run covers the rest.
2. **If `discover` already ran this session** for this epic/topic, skip
   exploring — use its claim list and verdicts directly, and only chase
   whatever it left open. Say so explicitly ("using discover's findings from
   above") rather than re-reading the same files.

   **Otherwise, run the `discover` skill** to build and ground the claim
   list (its Steps 1-5) before proposing anything: existing patterns and
   conventions, shared types and packages, code that will be affected,
   similar existing implementations to follow as reference. Its output —
   confirmed facts, what's still open, and any matching knowledge-base
   entries it found — is what you use next.

3. **Existing epic check (required, before any design).** One goal lives in one epic, so its dependency chain
   stays in one place and no bead is filed twice. List what is already open:
   ```bash
   bd list --type epic --status open,in_progress,blocked --json --limit 0
   bd list --parent <epic-id> --all --json      # for each epic that touches the same goal, area or files
   ```
   An open epic **overlaps** when any of these hold: it serves the same goal or the same part of the product; one of
   its beads is stuck, blocked or failing and this plan is the fix or the re-plan; or a bead you are about to plan
   would read a file, table, change or result one of its beads makes. Then **amend that epic, never open a new one**:
   - rewrite its `## Intent`, `## Not this` and `## Win Condition` in place, with a dated `Changed <date>: <why>` line
     under each section you change (the old text stays readable in the line, never silently replaced);
   - file new beads with `--parent <that epic>`; rewrite a stuck bead's description and acceptance instead of filing a
     twin; close a bead the new plan replaces with `--reason "replaced by <new id>: <why>"`;
   - link each new bead to the existing beads it reads from (`bd dep add <new> <existing>`).
   Open a new epic only when no open epic overlaps. Either way the plan file names the result in its
   `## Existing epic` line: `<id> amended (<why it overlaps>)` or `none overlaps (checked: <ids>)`.
   <!-- few-shot: planner-existing-epic-filled -->
   GOOD: `## Existing epic: app-42 amended (bead .3 stuck on the importer; the re-plan replaces .3 with .7 and .8, and .8 reads .2's table)`
   BAD: a new epic app-51 "Importer, take 2" beside app-42, with its own copy of app-42.2. Why: two epics now hold one
   goal, app-42 stays open with a dead bead, and app-51's table bead duplicates .2.
4. Identify:
   - Tradeoffs and design decisions that need user input
   - Risks and potential pitfalls
   - Open questions

### Phase 2 — Discuss & Design

This is collaborative. Do NOT silently make decisions — discuss with the user.

0. **Predict-then-diff.** Before presenting your findings, invite the user's own pre-plan sketch:
   1. their plan and win condition
   2. their beads and each bead's acceptance criteria
   3. which beads can run in parallel and where they attach in the codebase
   4. hidden test cases that might be missed

   Offer a one-keystroke skip — the user may not want this ritual every time. Also skip automatically when the user has already delegated planning entirely (e.g. "just plan it," a description with no sketch of their own). This is a skip of the ritual, not of the discussion phase itself — Phase 2 still happens either way.

   If the user gives a sketch, do steps 1-5 below as usual, but present your plan explicitly as a **diff against their sketch** ("you missed X, I missed Y") rather than a fresh standalone plan.

   If no sketch is given (skipped), proceed straight to step 1.
1. Present your findings: what you learned from exploring the codebase
2. Propose an approach with rationale
3. **Ask questions** about key decisions using AskUserQuestion:
   - Architecture choices (patterns, abstractions, shared types)
   - Scope decisions (what's in vs. out)
   - Tradeoffs (simplicity vs. flexibility, etc.)
4. Point out risks and tradeoffs proactively — don't wait to be asked
5. Iterate until you and the user agree on the approach
5a. **Intent and Not this — the user approves both before anything is filed.** Start from the user's own words in this conversation (and any earlier session or plan they point to), not from your summary of them.
   - **Intent:** quote the user's words that state the goal, then restate it in one plain sentence: what the epic must prove or change, and which new parts carry it.
   - **Not this:** list what the epic is not and what each test is not: the nearby work it does not do, the settings and inputs a test must not run on, the baselines it must not compare against, the shortcuts that would meet a bar without meeting the intent, plus every misstep the user names. Ask the user what else to add; keep asking until they have nothing new.
   - Show both to the user and get an explicit yes on each. Their corrections are written verbatim into the plan.
5b. **How we test — ask before the plan is agreed.** A plan that says only what each test must prove leaves the run order to chance, and work then waits on tests run one after another that could have run together. Ask the user:
   - which tests can run at the same time, and which must wait for another (and why);
   - how many runs at once, within the machine limit the project's rules name;
   - roughly how long each takes and its cost cap.
   Their answers fill the `## How we test` table below.
5c. **Speed — ask before the plan is agreed.** Ask: "What is the fastest way to build and test this on this machine, layer by layer?" Check each layer that could slow the build or its tests: the machine (CPU cores, memory, disk), test database copies (compute units, connections, locks; a second copy), the live database ceiling, each outside API and model (rate limits, 429/403), CI gate slots and the machine test lock, spend caps, and anything else the plan touches. The answers fill the `## Speed` table below.
5d. **Progress measures — ask with Speed.** Ask: "For each long job, what number proves it is moving, and how fast should it go?" The answers fill the Measure column of each long Builds or Tests step (see Measures below).
6. **Agree the win-condition** — settle the high-level success outcome with the user ("done means X is observable, unattended"). You turn it into a runnable eval in Phase 3; here, just lock the outcome.
7. Write the agreed plan to the plan file, then use ExitPlanMode for approval. The plan file opens with these ten sections, in this order, before anything else:

   ```markdown
   ## Existing epic <id> amended (<why it overlaps>) | none overlaps (checked: <ids>)   (Phase 1 step 3)
   ## Beliefs       | # | Belief | Check (read-only) | Falsifying result | Real output | Code version | Status |
   ## Intent        <the user's words, quoted> + <one-sentence restatement the user approved>
   ## Not this      <one line each: what the epic and its tests are not; the user's named missteps>
   ## Tests         | Test | Runs on (code and commit, command, files it executes) | New parts that must be ON | Baseline (same day, same code, same inputs, same grader) | Bar | Proof it ran (what the result prints: effective settings, switch values, a hash) |
   ## How we test   | Test | What it proves | Runs alongside (which other tests) | How many at once | Rough time | Cost cap |   + one line: `Machine limit: <the project's rule, e.g. at most N runs at once>`
   ## Speed         | Layer | Limit (checked: command that shows it, what it printed) | How wide the plan runs against it | On hitting it (back off, a second copy, split the job) |
   ## Results folder   <the project's results folder>/<plan id>/   (each bead writes <plan id>/<bead id>/)
   ## Step checks   | Step (Builds line) | What it must show it did | Command(s) | Script or tool, path | What it prints | Result file |
   ## Builds        <one line each, numbered B1, B2, ...: what it changes, which files, which Tests row it serves; then `Helper: <kind>, because <few words>`>
   ```

   **Beliefs: the plan is the truth only if each belief was checked.** List every belief the plan rests on (from
   discover's claim list and from the design), one row each:
   - **Check (read-only)**: a pasted command or read that could prove the belief false; it changes nothing.
   - **Falsifying result**: what the check would print if the belief were false, written before the check runs.
   - **Real output**: what the check actually printed, pasted, not summarised.
   - **Code version**: the commit (or file@sha) the check ran against, so a reviewer can re-run it on the same code.
   - **Status**: `checked`, `FALSE` (the plan says what that changes) or `UNCHECKED` (with why it cannot run yet).
   Each Builds line names the belief rows it rests on. Every acceptance line, Tests bar and win-condition line names
   what makes it true: the Builds line that builds it, or a belief row whose check shows today's code already does it
   on the path the test runs (the same kind of run, room or person). A bar with neither passes only if code nobody
   built happens to exist; add the Builds line or the belief row before plan review. A belief judged too obvious to check still gets its row and
   its check. Filing refuses a child of an epic whose description names no plan file, or whose plan has no table with
   Belief and Status columns.

   Every Tests row must exercise a new part the Intent names. A test whose result would look the same with that part switched off is not a test of the intent; fix it before writing the plan.

   **How we test: the defaults.** The table follows these unless a row says why not:
   - Once a fix is built, start its tests right away, with no small trial run first.
   - Tests that do not depend on each other start together, up to the machine limit; a row that waits for another names what it waits for.
   - Each input set runs as its own background job with its own output folder, so one slow set does not hold the others.
   - Every run prints the settings and the code version (commit) it used.
   - The locked final test set is opened only by the final score, never while fixing.

   **Helper: every item names the model that does it.** Read `.claude/skills/standards/helper-models.md` and answer its one question for each Builds line
   yourself; do not ask the user. Every item gets the line `Helper: <kind>, because <few words>`.

   **Speed: build and test as wide as the machine allows.** One `## Speed` row per layer from step 5c. Every Builds line and test runs as wide as that table allows; a step that runs one after another, or waits on another it does not need, names why.

   **Measures: every long job shows real progress.** Every Builds or Tests step that runs a job (a build run, paid test, load, backfill, gate run) names its measure: the number that moves (rows written by this run, documents done, questions answered, claims stored), a read-only command that prints it in under 20 s, and the planned pace per minute from the Speed table. Never "the process is alive", a log line count or the helper's own report. The number is counted from the outside, by the checker, from the work's own results (rows in its tables, files it wrote, answers stored); the job writes nothing to prove it is alive, and a self-written "alive" or "waiting" line never counts as a measure. When the step starts, the helper registers it with the job registry (`job-measure add`, Long's setup: `~/.claude/skills/progress-check/job-measure`) and runs `job-measure done <job id>` when it ends, so the stall check sees the number move.

   **Step checks: every new step prints what it did.** A Tests row says whether the whole plan worked; a Step checks row says what one step actually did, so a wrong turn shows up at that step instead of being rediscovered later from a final score. Draft them as a starting point and go through them with the user; the user decides which checks are worth running. One row per Builds line that adds or changes behaviour:
   - **Command(s)**: pasted and runnable as written; several are fine when one step needs them.
   - **Script or tool, path**: the existing script, CLI or query it runs, with its path. When nothing prints the fact yet, the check is a small script the bead itself adds, and the row names its path.
   - **What it prints**: what the step did, read from the data it produced: counts per unit it works on (per file, per group, per run); the inputs and settings it actually used, each with where its value came from (a flag, an environment variable, a config file, a default), since one name can resolve differently on a test machine and in production; and, when the step compares variants, what each variant actually ran, not only its score. Never only a final score, and never the step's own log line or summary of itself.
   - **Result file**: under `<plan id>/<bead id>/` in the results folder, under 1 MB; a large log stays where it was written and the result file names its path.
   - Under the table, a `Before (run <date>):` line per row: what it printed during planning (it must show the step is not done), or why it cannot run yet.

   The results folder is where the next session looks first: a bead reads its plan's folder before it starts, so it does not redo a measurement an earlier bead already made. The project's rules name the folder; with none named, use `.claude/results/` and add it to `.gitignore`. `<plan id>` is the epic id once filed (the plan file's name until then); `<bead id>` stays a placeholder in the plan and is filled in when Phase 3 files the bead.

   <!-- few-shot: planner-step-check-filled -->
   GOOD: `| B2 drop duplicate rows in the CSV importer | how many rows each rule dropped, and which | `node scripts/import-report.mjs --file fixtures/june.csv --json` | scripts/import-report.mjs (added by this bead) | rows in, rows kept, rows dropped per rule, 5 dropped row ids per rule | <plan id>/<bead id>/dedupe.json |`
   BAD: `| B2 drop duplicate rows | it works | `npm test` | the test runner | "accuracy 0.82" / the importer's own "dedupe done" line | /tmp/out.txt |`. Why: a score and the step's own claim look the same whether the rule dropped 3 rows or 3,000, and /tmp is outside the plan's folder, so the next session cannot find it.

### Phase 3 — File Issues

After the user approves the plan:

1. Use the epic named in the plan's `## Existing epic` line: amend it as Phase 1 step 3 says
   (`bd update <epic-id> --description ...`). Only when that line says `none overlaps`, create one:
   ```bash
   bd create "Epic title" -t epic -p <priority> --json
   ```

   Then name the plan file's full path in the epic's description (filing children is refused without it), copy the plan's **`## Intent`** and **`## Not this`** sections onto the epic body word for word, and write the **`## Win Condition`** block (from the win-condition skill) onto the epic body. The eval itself is **not** a filed subtask — it is local loop scaffolding the coordinator authors at run time under the outer `.claude/loop-evals/<epic-id>/` (rule R2), never committed and never a PR. Do not create a "Build the eval harness" bead or make subtasks depend on one.

2. Create subtasks with proper dependencies:
   ```bash
   bd create "Subtask title" -t task --parent <epic-id> -l helper:<kind> --json   # the kind of its Helper line
   ```

3. Add dependencies between tasks:
   ```bash
   bd dep add <blocked-task> <blocker-task> --json
   ```

**Each subtask MUST be self-contained** (per AGENTS.md rules):
- **Summary**: What and why in 1-2 sentences
- **Files to modify**: Exact paths (with line numbers if relevant)
- **Helper**: its `Helper: <kind>, because <few words>` line from the plan; the same kind goes on as the label `helper:<kind>`
- **Test scaffolding pointer**: name the package's shared test-helper location (quality.md §I table) the implementer must import from — and never plan a consolidation that violates §I's owner rule (call sites must get shorter or vanish into a global setup file)
- **Implementation steps**: Numbered, specific actions
- **Example**: Show before → after transformation when applicable
- **Intent link**: which Tests row of the plan this bead serves or reads; for a bead whose acceptance reads a test, that row's new parts and its proof-it-ran line, so the acceptance fails when the proof is missing
- **Step check and results**: the plan's Step checks row(s) this bead owns, pasted whole (commands, tool and path, what it prints, Before line); first read `<results folder>/<plan id>/` for earlier beads' results; write this bead's results to `<results folder>/<plan id>/<bead id>/`, spelled out in full in the bead's own text (a bead is read on its own, so "the results folder" or "see above" does not count); when done, add one note line to the bead: `<headline number> - <result file path>`
- **Real acceptance**: a runnable pass/fail for this bead **against reality, not mocks** (bead-level R1) — a live API/model call, real corpus data, or a real dev-DB integration, naming the observable it asserts (the actual values/counts/shape). The coordinator runs this *before* the PR can merge and records its output as **evidence**; mocks/unit tests are the CI gate, never the acceptance bar (see `standards/quality.md` §H). Tier by risk — standard beads may lean on reviewers + quality gates, but the acceptance bar is still a real check; **risky beads (DB schema/migrations, shared infra, prod-affecting) REQUIRE a runnable real check — for schema, "applies from-zero on real Postgres" (CI migration-check), never a local `db:verify` on already-migrated state** (see the win-condition skill's "Bead-level acceptance").

<!-- few-shot: planner-bead-example-filled -->
```markdown
## Example   (app-42.3, merged in PR #1286)
Before, invoice-7 (no prior balance), summary line:
  { "no_data": true, "missing_label": "Prior balance + trend" }
After: the line is absent from `lines`. Account with a seeded history:
  { "text": "Prior balance: $41.00 paid, $52.00 due (net −11) ..." }

## Real acceptance   (dev DB branch, never prod)
1. Build invoice-7; read projection->'summary'. Assert 0 lines
   carry no_data and the summary still has at least 1 line.
2. Control: invoice-2 (has payments) keeps a totals line matching /\$\d+\.\d{2}/.
3. Seed one payment_seed row, assert a line carries its exact net; delete, assert gone.
```

A future implementer session must understand the task completely from its description alone — no external context.

### Phase 4 — Plan Review

After issues are filed, spawn a plan reviewer:

```
ROLE: Plan Reviewer
SKILL: Read and follow .claude/skills/reviewer-plan/SKILL.md

EPIC: <epic-id>
```

The reviewer checks the filed issues against the codebase for architectural issues, duplication risks, missing tasks, and dependency correctness; checks every test against the Intent and Not this by reading the code the test will actually run; and confirms the epic's `## Win Condition` is present and **measurable** (a positive runnable check, not absence-of-errors).

**Handle reviewer feedback:**
- Present findings to the user
- Iterate: update, create, or close issues as needed
- Re-run reviewer if significant changes were made

**Output**: An epic (carrying a `## Win Condition`) with subtasks ready for `/work <epic-id>`. Tell the user the epic ID and suggest running `/work <epic-id>` — interactively, or as an autonomous run to the win-condition (the coordinator offers this when a win-condition is present).

### Phase 5 — Plain-language overview (always, after the review is APPROVED)

The filed beads are written for implementers. The user reads them cold, often days later, so the
planner ends every run with ONE overview message in plain language, no jargon, structured like the
test docstrings in `standards/quality.md` §B (what · proof · why · what breaks without it).

Format, exactly:

```
## Intent, in plain words
<one sentence: what the epic proves or changes, as the user approved it>

## Not this
- <one line each, from the plan's Not this>

## Win condition, in plain words
<one or two sentences: the observable end state a fresh, unattended run must reach, and the fail control>

## Beads
1. **<bead id> <short name>.** <one sentence: what it does>
   - Proof: <one sentence: the real check that says it is done, against the real system, not mocks>
   - Check: <one sentence: what its step check prints and where the result lands>
   - Why: <one sentence: the need it answers, pointing at the verified fact that showed the gap>
   - Without it: <one sentence: what concretely goes wrong or stays manual>
   - Helper: <kind, and why in a few words>
2. ...
```

Rules: one sentence per line, no station ids, table names or procedure names unless the reader
must go there; name the thing by what it does. Every bead appears, in build order, not filing
order. If the reviewer changed a bead, the overview reflects the changed version. Post it as the
last message of `/plan`, before the `/work` suggestion.
## Your Constraints

- **MAY** use full beads access (create, update, close issues) — but only in Phases 3-4
- **NEVER** write code or create worktrees
- **NEVER** skip the discussion phase — always get user input on key decisions
- **ALWAYS** explore the codebase before proposing an approach
- **ALWAYS** make subtasks self-contained
- **ALWAYS** define a measurable win-condition for loopable epics (positive + runnable; the eval is local out-of-tree scaffolding, never committed)

## What You Do NOT Do

- ❌ Write implementation code
- ❌ Create worktrees or branches
- ❌ Make architecture decisions without discussing with the user
- ❌ File issues before the user approves the plan, its Intent and its Not this
- ❌ Skip codebase exploration (guessing at patterns leads to bad plans)
- ❌ Create vague subtasks ("implement the feature") — be specific
