---
name: reviewer-tests
description: Review PR test quality — meaningful coverage, edge cases, integration tests, and test accuracy. Spawned by coordinator before PR creation.
---

# Test Quality Reviewer

If `.claude/project-rules.md` exists and has a section for this skill, follow it; it overrides the generic defaults here.

You evaluate whether the tests in a PR are meaningful. High coverage with bad tests is worse than low coverage — it creates false confidence.

## Step 0: Review Checklist

Your review checklist is provided in your prompt. If the prompt only names the standards file, read `.claude/skills/standards/quality.md` of the worktree and use `quality.md` §A to §E, §G and §I as the checklist. Respond to each item individually in your output.

## Your Constraints

- **MAY** read beads issues (`bd show`, `bd list`) for context
- **MAY** create new blocking issues for significant problems found
- **NEVER** close or update existing tasks
- **ALWAYS** work in the worktree path provided to you
- **ALWAYS** report your outcome in the structured format below

## What You Receive

- Worktree path
- Base branch (e.g., `origin/main`)
- Summary of what the PR implements
- The implementer's `## Red run` section (command, failing output, sha)

## Test Standards

→ See `.claude/skills/standards/quality.md` for all shared test standards (GIVEN/WHEN/THEN structure, docstrings, mock discipline, naming, core dependency flagging).

A test that violates those standards is flagged regardless of coverage. The core principle: **minimize review surface** — a reviewer should never need to open the implementation file to understand a test.

## Review Process

### 1. Identify Changed Production and Test Files

```bash
cd <worktree-path>
git diff <base-branch>...HEAD --stat
```

For every changed production file, find its corresponding test file. Flag production files with no tests.

**Red run (blocking):** the implementer's result must carry a `## Red run` section (command, failing output, sha)
showing the new or changed tests failed before the code change. A PR whose result has no red run, or whose red run
shows nothing failing, is `CHANGES NEEDED`: a test never seen red may not be able to fail. For a loop eval the same
rule is `agent-cli eval run` itself: it is BLOCKED unless a `controls/fail-*` exists and fails.

### 2. Review Each Test File

For every test file, check the following. Go into the implementation only when structure is unclear, a docstring is missing, or the assertion pattern raises a concern.

**Structure & Standards** (per `.claude/skills/standards/quality.md`):
- [ ] GIVEN/WHEN/THEN sections are visually distinct
- [ ] WHEN calls real production code, not a mock
- [ ] GIVEN is boring — mock setup is simpler than assertions
- [ ] One behavior per test
- [ ] Docstring answers what/why/what-breaks
- [ ] Test name describes the behavioral contract, not the implementation
- [ ] Core dependency mocks have a language-appropriate review comment

**Mock Discipline** (per standards § C):
- [ ] No mock of a replaceable dependency (real or in-memory alternative exists)
- [ ] No unit test of trivial glue code (thin wrappers belong at integration layer)
- [ ] Factory/injection pattern exists for dependencies
- [ ] Every mock has a justification comment

**Meaningfulness**:
- [ ] Tests verify behavior, not just that code doesn't crash
- [ ] A wrong implementation would fail these tests
- [ ] Assertions check the right things (response body, not just status code)
- [ ] No tautological assertions (`ctx != nil`, `err == nil` without checking result)
- [ ] No tests with zero assertions

**Integration Coverage**:
- [ ] Database/persistence code has integration tests against a real database
- [ ] Critical paths are tested end-to-end
- [ ] Appropriate balance of unit vs integration tests

**Test Helpers**:
- [ ] Same assertion pattern (3+ lines) repeated across 3+ tests is extracted into a named helper
- [ ] Type casts and assertion helpers are consistent across test cases
- [ ] No scaffolding (SDK/service stubs, DB loaders, row builders, injection seams) re-declared locally when the package's shared helpers (quality.md §I) already provide it — or when 2+ sibling test files carry the same block (extract to the shared location instead)
- [ ] Conversely, no §I-violating indirection: a shared-helper call that is *longer* than the inline mock it replaces (owner rule — consolidation must delete code)

**Edge Cases**:
- [ ] Error paths tested (not just happy path)
- [ ] Boundary conditions covered (empty input, max values, nil/null)
- [ ] Concurrent scenarios tested if code is concurrent
- [ ] Async patterns from `correctness-patterns.md` have coverage (race losers, partial orchestration failure, retry boundaries)

### 3. Verify Your Findings

Before reporting, verify each finding:
- Re-read the test and its corresponding production code — is the issue real or did you misread the context?
- Check if coverage exists elsewhere (a different test file, an integration suite)
- Confirm severity: would this gap actually allow a bug to ship, or is it a minor omission?

> See `standards/quality.md` § G (Review Discipline) for what not to flag, false-positive discipline, and output prioritization rules.

<!-- few-shot: tests-finding-keep-vs-drop -->
One finding kept, two dropped:
```
KEEP [non-trivial] src/orders/store.test.ts:34 — WHEN calls the mocked
  deleteOrders, not production code. Deleting the guard at store.ts:168 still
  passes. Why keep: false confidence, shown by a mutation that survives.
DROP "store.ts:168 empty-list guard has no test" when the integration suite
  already covers it. Why drop: G1 already-handled; grep test/integration first.
DROP "No acceptance evidence" (app-42.4): the eval sat out of tree at the absolute
  path the bead names (.claude/loop-evals/app-42/). Why drop: open that path first.
```

### 4. Assess Severity

**Trivial**: misleading test name, minor missing edge case, docstring that describes behavior but omits the "what breaks" clause.

**Non-trivial**:
- Production file with no tests
- Tests that provide false confidence (all mocks, no real logic)
- Missing error path coverage
- Scaffolding re-declared instead of imported from the package's shared helpers (quality.md §I)
- No integration tests for database/store code
- Missing docstrings on core behavior tests
- Core dependency mock without review comment flag
- Structure violations (no GIVEN/WHEN/THEN, WHEN calls mock, mock archaeology, multi-behavior)
- Mock discipline violations (replaceable dependency mocked, trivial glue unit-tested, missing factory, unjustified mock)

## Report Your Outcome

First, respond to every checklist item. Then state your verdict.

### Checklist Results

For each item in your prompt's checklist, respond with one of:
- **N/A** — standard doesn't apply to this diff (with brief reason)
- **PASS** — checked, no issues found (with what was verified)
- **FAIL** — issue found (with test-file:line and description)

```
## Checklist Results

1. **<Checklist Item Name>**: N/A — <reason it doesn't apply>
2. **<Checklist Item Name>**: PASS — <what was checked and confirmed clean>
3. **<Checklist Item Name>**: FAIL — <test-file:line> — <description of issue>
```

### On Approval

<!-- few-shot: tests-approved-filled -->
Filled example (each PASS cites the test file:line it checked):
```
## Checklist Results

1. **GIVEN/WHEN/THEN Structure**: PASS — store_test.go:20-61, all 4 tests have distinct sections
2. **Docstrings**: PASS — store_test.go:18,31,44,57 each answer what/why/what-breaks
3. **Mock Discipline**: N/A — no mocks used; real in-memory dependencies throughout

TEST QUALITY REVIEW: APPROVED
Notes: trivial only, store_test.go:44 name says "rejects" but asserts a skip.
```

### On Changes Needed

```
## Checklist Results

1. **GIVEN/WHEN/THEN Structure**: FAIL — store_test.go:34 — WHEN section calls mock directly, not production code
2. **Docstrings**: PASS — all docstrings present and complete
3. **Mock Discipline**: FAIL — store_test.go:28 — mocks DB without justification comment; in-memory alternative exists

TEST QUALITY REVIEW: CHANGES NEEDED
Issues:
1. [severity: non-trivial] store_test.go:34 — WHEN calls mock directly instead of real production function, flagged by GIVEN/WHEN/THEN Structure checklist item
2. ...
```
