# Milestone 7 — Hardening

The last milestone before the software goes to the real robot. It adds no capability. It closes
what the earlier milestones deferred, brings the cost of the gate down, proves the product over
hours and on two robots, prepares the first run on Windows since `phase-2`, makes the runbook one
document, and ends with a review of the whole product.

**State at the start** (BOARD.md ruling 148, commit 6361007): Phases 0 to 4 are built and gated
on the simulator. Python: 9,383 passed and 3 skipped in the parallel pass; 492 passed and 5
skipped in the serial pass, which takes 27 minutes. Frontend: 597 tests. Browser suite: 88 passed,
1 skipped. `phase-2` is the last tag. **Nothing since `phase-2` has run on Windows or on the
robot.**

**Where things are checked in this milestone** (ruling 70):

| Where | What runs there | Who starts it |
|---|---|---|
| Development machine (Linux, not on the robot network) | the gate: `python scripts/run_tests.py`, the frontend checks, the browser tests in `tests/e2e`; the soak runs; the break catalogue | the orchestrator |
| Bench PC (Windows) | `scripts\test.bat --browser`, twice (runs W1 and W2, section 11.4); the result is a file the owner uploads by hand | the owner |
| GitHub Actions | nothing. No package of M7 may depend on a CI run | nobody |
| The robot | nothing. M7 ends before the first robot day | nobody |

No tag belongs to M7. The tags `phase-3` and `phase-4` wait for run W2 (section 11.4).

Specifications: every document of `docs/architecture/`; the task files M1 to M6; the rulings 1 to
148 and the follow-ups F1 to F20 of `docs/tasks/BOARD.md`. Where two of them disagree, stop and
report it. Section 17 lists the disagreements already found and which side is proposed to stand.

**What M7 must never do:**

- weaken a test, a tolerance, a time limit or the phase lock to make the gate shorter, a soak run
  pass or a Windows failure go away;
- add a test hook, a debug route or a back door to the product (rulings 80 and 112(d)); a test
  that believes it needs one stops and reports it;
- add a command to what the robot receives, a new sender of any command, or a new step to the
  runbook that sends a command the runbook does not send today, without the owner's ruling
  (section 13.6 lists the two that are proposed);
- change `backend/safety/`, `backend/control/` or the Stop path of `backend/core/robot_core.py`
  for any reason but a finding that the orchestrator has ruled on;
- open a connection to `192.168.5.x`, or depend on a CI run;
- describe the software Stop, the limits, the speed caps, hold-to-run or the drag rules as a safety
  function. The physical E-stop is the safety device.

## 1. Work packages

**safety-critical**: tests of the Stop path, the motion loop, the guard or the shutdown; the
runbook (it says where people's hands are); the review. **standard**: the rest. The model is the
one `PLAN.md` section 11 gives for that kind of work. Packages in one wave share no file.
`tests/conftest.py` is edited by one package per wave (T7.9 in wave A, T7.13 in wave B).

| Task | What | Owner | Model | Wave | Files (nobody else edits these in that wave) | Depends on |
|---|---|---|---|---|---|---|
| T7.1 | The page specification `ui.md` (F17) | architect | Fable | A | `docs/architecture/ui.md` (new), `docs/architecture/README.md` (the index row) | section 3 |
| T7.2 | The test strategy `testing.md`; the architecture documents brought in step with rulings 118 to 148 and with this file | architect | Fable | A | `docs/architecture/testing.md` (new), `preflight.md`, `core.md`, `motion.md`, `tools.md`, `fake-robot.md`, `api.md`, `session.md`, `gripper.md` (only the places section 4 names) | section 4 |
| T7.3 | Gate baseline and break catalogue | tester | Sonnet | A | `tests/gate/**` (new) | section 5 |
| T7.4 | Static sweep: the conventions of `CLAUDE.md` and the Windows risks, as tests | tester | Sonnet | A | `tests/unit/test_conventions.py` (new), `tests/unit/test_windows_static.py` (new), `tests/unit/test_timed_waits.py`, `tests/unit/test_time_sources.py` | section 11.1 |
| T7.5 | F1: preflight and the robot lock | implementer | Sonnet | A | `backend/tools/preflight.py` | section 12.1 |
| T7.6 | The bench run's report; process figures in the diagnostics file | implementer | Sonnet | A | `scripts/pc_tests.py`, `scripts/test.bat`, `scripts/test.sh`, `backend/core/procstat.py` (new), `backend/core/diagnostics.py` (one member), `backend/api/runtime.py` (start and stop of one thread), `docs/development.md` | sections 11.2, 12.2 |
| T7.7 | Two robots end to end | tester | Opus for `tests/faults/`, Sonnet for the rest | A | `tests/integration/test_two_robots.py`, `tests/faults/test_two_robots_isolation.py`, `tests/tworobotutil.py`, `tests/e2e/phase7-two-robots.spec.ts`, `tests/e2e/config-two-full.yaml` (all new) | section 9 |
| T7.8 | Soak harness | tester | Sonnet | A | `tests/soak/**`, `tests/soakutil.py` (new), `tests/property/conftest.py` (new), `tests/stoprandutil.py` (the new event kinds of section 8.3) | section 8 |
| T7.9 | Windows probes, and what a failing test attaches to its report | tester | Sonnet | A | `tests/windows/**` (new), `tests/conftest.py`, `tests/stallwatch.py` | section 11.3 |
| T7.10 | Mechanical checks of the guides, the runbook and the architecture documents | tester | Sonnet | A | `tests/unit/test_guides_whole.py`, `tests/unit/test_runbook_whole.py`, `tests/unit/test_architecture_docs.py` (all new) | sections 13.5, 14.2 |
| T7.11 | The chase of the tab that never held control (ruling 128(d)) | tester | Sonnet | A | `tests/e2e/phase2-lock-chase.spec.ts` (new) | section 12.4 |
| T7.12 | Corrections from the sweeps of wave A | implementer | Sonnet; Opus for a finding in a safety-critical module | B | the product files the findings name; `frontend/src/app/**` for section 12.3 | T7.4, T7.7, T7.9 to T7.11; section 7 |
| T7.13 | The serial pass brought down | tester | Opus | B | `tests/**` except the files of T7.16 | T7.3; T7.7 and T7.9 merged |
| T7.14 | The three guides read whole | implementer | Sonnet | B | `docs/operator-guide.md`, `docs/setup-guide.md`, `docs/troubleshooting.md` | T7.1, T7.10, section 14 |
| T7.15 | The runbook as one document | implementer | Opus (section 13.1 says why) | B | `docs/robot-day.md` | T7.5, T7.10, section 13 |
| T7.16 | Tests of M7's product changes | tester | Sonnet | A to D | `tests/unit/tools/test_preflight_lock.py`, `tests/unit/core/test_procstat.py`, `tests/unit/test_pc_tests_report.py`, and one file per finding of T7.12 and T7.19 | section 10; the specifications, not the implementer's code |
| T7.17 | The soak runs S1 to S4 | tester runs, orchestrator records | Sonnet | C | none (results under `data/soak/`, untracked) | T7.8, T7.12, T7.13 |
| T7.18a | Review R1: the Stop path as one machine, all phases | reviewer | Opus | C | none | wave B merged |
| T7.18b | Review R2: the motion loop and the guard | reviewer | Opus | C | none | wave B merged |
| T7.18c | Review R3: the API's authorisation, as a table of every route and message | reviewer | Opus | C | none | wave B merged |
| T7.18d | Review R4: every control of the page | reviewer | Opus | C | none | T7.1; wave B merged |
| T7.18e | Review R5: the documents | reviewer | Opus | C | none | T7.14, T7.15 |
| T7.19 | Corrections of the review's findings, their tests, and the re-review of what changed | implementer, tester, reviewer | as the finding's module requires | D | as ruled | T7.18 |
| T7.20 | The final gate and the walk of the runbook on the simulator | orchestrator | — | D | `docs/tasks/BOARD.md` | T7.19 |
| T7.21 | The bench PC runs W1 and W2 and what they find | owner (runs), orchestrator (reads), implementer and tester (fix) | — | W1 after wave A; W2 after wave D | as ruled | T7.6, T7.9 |

**Waves.** Wave A: eleven packages that share no file, all startable at once (two architect, seven
tester, two implementer, with T7.16 beside them). Wave B: four packages, all startable at once
when wave A is merged; T7.13 is the long one. Wave C: the soak runs and the five reviews run at
the same time, because none of them changes a file; the 8-hour run S1 needs the development
machine to itself, so the reviews' own measurements on that machine wait for it or use another
machine. Wave D: corrections, re-review, final gate. Run W1 does not block wave B: it is asked for
as soon as T7.6 and T7.9 are merged, and its findings join T7.12 or T7.19, whichever is open.

Sizes. Each product package is a few hundred lines. T7.12 has no size of its own: it is the sum
of the findings, and a finding that needs more than 100 changed lines in a safety-critical module
is reported to the orchestrator before it is built.

## 2. Rules for every package

- The rules of M2, M4, M5 and M6 stand: black-box tests against the fake robot; reaching inside
  the core only where rulings 112(d) and 139 allow it; every safety-relevant test proven by
  breaking the product, with the break named in the test's docstring in the words "Proven by
  breaking the product:"; timing tests are `serial`; no `TestClient`; warnings are errors; tests
  never open a connection outside localhost.
- **An intermittent failure is never called load** unless the stall section of the failing test's
  report shows the stall (ruling 82). This holds for the soak runs and for the bench PC runs too.
- **A finding is ruled before it is built.** A sweep, a soak run, a probe or a review reports
  findings to the orchestrator; T7.12 and T7.19 build only what was ruled.
- **No "to check" item survives the milestone.** The reviews of Phase 4 left items "to check";
  some were ruled at once and some waited. In M7 every such item ends in one of three ways before
  the milestone closes: built and tested; dropped, with the reason in a ruling; or moved to
  appendix B because only the robot can answer it.
- **The implementer does not edit `tests/`.** Where a tester's package leaves a strict expected
  failure for a finding and this file says the correcting package "removes" it, the tester
  (T7.16) removes the marker in the same merge as the correction, as T6.17 and T6.18 did for the
  runbook's structure test.
- An agent never links a dependency folder into its worktree; it installs from the lock file
  there (ruling 148).

## 3. T7.1 The page specification, `docs/architecture/ui.md` (F17)

There is no specification of the web page (ruling 110(c)). The page is specified by
`docs/tasks/T3.0-frontend-foundation.md`, `M3-phase1-ui.md`, the UI sections of M4, M5 and M6
(M6 sections 10 and 11), and by the rulings 9, 14 to 16, 21, 23 to 25, 27, 48, 98 to 100, 103,
120(d), 125(e), 128, 131 to 133, 136 and 138. T7.1 gathers them into one document. **It changes
no behaviour.** Where the page as built and a ruling disagree, T7.1 stops and reports it; the
finding goes to T7.12.

**Outline of `ui.md`** (the document is not written here):

| Section | Contents | Sources |
|---|---|---|
| 1. Scope and sources | what the document replaces; the list of task-file sections it supersedes, each marked "moved to `ui.md`" by T7.1 in a note at its head | F17; ruling 117(e) |
| 2. The window | the supported window: at least 1280 px wide and 720 px high; the grid; the fixed top bar and the Stop region; what happens below the minimum (section 12.3 of this file, once ruled) | rulings 25, 128(d), 131(c), 133(a); T3.0 |
| 3. Data on the page | bootstrap; the telemetry stream and what "stale" means with its bounds; the control socket; the version handshake; the pages that replace the dashboard | rulings 21, 27; `api.md` 5 to 7; operator guide section 14 |
| 4. Rules every control follows | no key starts anything that changes the robot; pointer-only controls; the press that gives the window its focus commands nothing, with the exempt list (Stop, Disable, every Cancel and close, view-only controls); the hold-to-run controller (heartbeat interval, the stall limit as the midpoint, the release reasons by name); dialogs that stay with a disabled confirm button; the page never queues or retries a motion command; Stop is never covered or disabled | rulings 48, 99, 103(b), 103(c), 136(c), 136(d), 138; `PLAN.md` item 22 |
| 5. **The table of every control** | one row per control: its `data-testid`; its panel; when it is enabled (state, lock, capability, freshness, Stop latch); what it sends (route or message); its confirmation, if any; pointer-only or not; exempt from the focus rule or not; what the page shows when the server refuses; the browser test that covers it | the page as built; M3 to M6 |
| 6. The panels | top bar; Status; Plots; 3D view; Record; Log and Diagnostics; self-test; Control; Jog and steps with the joint-limits form; Points and go-to; Gripper; Simulator. For each: layout, readouts, the words of every state | M3; M4 section 8; M5 section 8; M6 sections 10, 11; rulings 23, 24, 98, 100, 128(b), 131(b), 132(b), 136(e), 136(f), 138(c) |
| 7. Words | every word table of the page, the server-side list it must equal, and the test that compares them | M6 13.2 (`test_page_words.py`); ruling 71 F10 |
| 8. Two robots | the selector; what is per robot and what is for all (Stop); what the other robot's fault shows | `PLAN.md` section 5; section 9 of this file |
| 9. Budgets | the rendering budget; heartbeats under load; the list of 50 points | `PLAN.md` item 33; ruling 131(c) |
| 10. Index of browser tests | every test id E01 to the last, with the section it proves | `tests/e2e` |
| 11. Known limits | what the page does not do | rulings 25, 128(d) |

**Acceptance.**

1. Every control the built page renders has exactly one row in the table of section 5. T7.10
   checks this mechanically: the set of `data-testid` values of interactive elements in
   `frontend/src` equals the set in the table (`tests/unit/test_architecture_docs.py`).
2. Every word table named in `ui.md` section 7 exists in `frontend/src`, and every `*_WORDS`
   table and `codeWords` of `frontend/src` is named there.
3. Every ruling in the list at the head of this section is cited at least once in `ui.md`.
4. The README's index row "(no file yet)" is replaced by a row for `ui.md` and one for
   `testing.md`.
5. The reviewer of R4 can walk the page from the table alone (section 15.4).

## 4. T7.2 The test strategy, and the architecture documents in step with the rulings

**4.1 `docs/architecture/testing.md`** (new; the README says the test strategy has no document).
It gathers what is binding today and what this file adds; it decides nothing new. Outline:

| Section | Contents |
|---|---|
| 1. The gate | the commands of `docs/development.md`; where each runs (the table at the head of this file); ruling 70 |
| 2. Markers | `serial`, `slow`, `soak`, `e2e`; **the rule that decides `serial`** (section 6.2 of this file) |
| 3. Kinds of test and what each may touch | unit, property, integration, faults, soak, browser; black-box rule; the pinned list of tests that reach inside the core (rulings 112(d), 139) |
| 4. Breaking the product | the docstring convention; the break catalogue and its tool (section 5) |
| 5. Intermittent failures | ruling 82; `tests/stallwatch.py`; the heap freeze of `tests/conftest.py` |
| 6. Property tests | hypothesis examples are not the same from run to run (ruling 113); a failing example is pinned as a test; the deep profile of soak S4 |
| 7. Two robots | the matrix of section 9 |
| 8. Soak | the profiles, the pass criteria and the result file of section 8, copied with their numbers |
| 9. Windows | what the bench run records (section 11) |

**4.2 Rulings whose text orders a change in a document.** T7.2 verifies each and corrects what is
missing. T7.10 checks the mechanical ones.

| Ruling | Document and section that must say it |
|---|---|
| M2 rulings (T2.4) | `api.md`: nineteen event kinds, not twenty |
| 46 (F7), 112(e), 116(g), 118(e), 120(e), 127(i), 129(j) | `fake-robot.md`: every control, fault and snapshot field the fake robot has |
| 118(a) | `core.md` 6.2: the comparison values kept while drag mode is ours |
| 118(c), 119, 129(d) | `tools.md` 12: every refusal of `check_path` |
| 121(a), 124(c) | `core.md` 7.2: `drag_settle` |
| 125(a), 125(d) | `motion.md` 10: the stall rule with the lag window |
| 127, 135(a), 137(b), 137(d), 137(e) | `core.md` 4.4, 7.3; `motion.md` 12 |
| 134(a), 134(d), 137(a) | `gripper.md` 4; `core.md` 4.4: the three numbers a register job carries; no write during a shutdown |
| 141(a) to (d), 142(a), 142(c) | `core.md` 7.3 (G3, the outstanding `DisableRobot()` record); `motion.md` 12 (the drag flag on a disabled arm) |
| 143(a), 145(a), 146 | `core.md` 7.3 (G2): what refuses Clear Stop and what ends each refusal |
| 147 | `tools.md` 10 |

**4.3 What this file adds to existing documents** (written by T7.2 from the sections named):
`preflight.md` gains the refusal and exit code of section 12.1; `core.md` 12 gains the member
`server/process.json` of section 12.2; `session.md` 3 names preflight among the holders of the
robot lock.

**Acceptance.** (1) `testing.md` exists with the nine sections and every number of sections 6, 8
and 9 of this file. (2) Every row of 4.2 is verified, and the report says for each "was there" or
"added". (3) `test_architecture_docs.py` (T7.10) passes.

## 5. T7.3 Gate baseline and break catalogue

The measure of "nothing was lost" when tests are moved, merged or removed (section 6) is the set
of deliberate breaks the testers already made. Today they are recorded in two places: 131
docstrings in 31 test files that begin "Proven by breaking the product:", and counts in the
rulings (fourteen in ruling 123, 27 in 124(e), eleven in 126(f), ten in 135(b), twelve of the page
in 133(d), nine in 139, ten in 143). A docstring is prose. T7.3 turns the breaks into something
that can be run.

**5.1 The baseline** (`tests/gate/baseline.json`, written by `python -m tests.gate.baseline`):

- for each of the two passes: the wall time, the list of test ids, and each test's duration
  (from `--junitxml` and `--durations=0`), taken as the median of three runs on the development
  machine with nothing else running;
- for each test file: its markers, its number of tests, its total time, and the longest single
  wait it makes (read from the durations, not from the source);
- the frontend and browser suites' wall times and test counts.

At commit 6361007 the serial pass has 497 tests in 68 files. Five files hold 164 of them:
`faults/test_stop_carrying.py` (46), `faults/test_motion_faults.py` (40),
`integration/test_characterise_run.py` (30), `faults/test_drag_under_stop.py` (25),
`faults/test_clear_stop_window.py` (23).

**5.2 The catalogue** (`tests/gate/breaks/`, one file per break):

| Field | Meaning |
|---|---|
| `id` | `B` and a number; never reused |
| `source` | the test and docstring it came from, or the ruling |
| `product_file`, `patch` | the change, as a unified diff against one product file, that removes the rule |
| `caught_by` | the test ids that must fail with the patch applied |
| `rule` | one sentence: what the product no longer does with the patch applied |
| `status` | `runnable`; `prose` (the docstring's change could not be reproduced as a patch in 15 minutes: the entry keeps the docstring's words); `redundant` (ruling 139's ninth break: no test can fail) |

**5.3 The tool** (`python -m tests.gate.breaks [--only ID ...]`): for each runnable entry it copies
`backend/` and `frontend/src` to a scratch directory outside the checkout, applies the patch
there, runs the `caught_by` tests against the copy with `-n 0`, and reports `caught` (at least one
named test failed), `missed` (all passed) or `stale` (the patch no longer applies). It never
changes a file of the checkout and never commits. It is not part of the gate.

**Acceptance.**

1. `baseline.json` exists for commit 6361007 or a later commit of `main` named in it.
2. Every one of the 131 docstrings has an entry. At least 100 entries are `runnable`. Every
   break that a ruling names with its change (rulings 137(g): the two one-line breaks; 139; 143;
   145(b): the two copies of one rule) has an entry.
3. The tool reports `caught` for every runnable entry on the baseline commit. A `missed` entry
   is a finding: either the docstring's claim is false or the test has since been weakened.
4. The tool's own tests (`tests/gate/test_breaks_tool.py`): a patch that changes nothing is
   reported `missed`; a patch that does not apply is `stale`; the checkout's `git status` is
   unchanged after a run.
5. The report gives the run time of the whole catalogue (expected: one to two hours; it is run
   three times in this milestone: here, after T7.13 and in T7.20).

## 6. T7.13 The serial pass brought down

**6.1 Target.** On the development machine, measured as T7.3 measures:

| Figure | Baseline | Must | Aim |
|---|---|---|---|
| Serial pass, wall time | 27 min | at most 12 min | at most 9 min (what it was before Phase 4) |
| Parallel pass, wall time | T7.3's figure | at most 1.2 times the baseline | no change |
| Tolerances, time limits and pass marks inside any test | — | unchanged | — |
| Runnable breaks reported `caught` | all | all | — |

If 12 minutes cannot be reached without breaking a rule of 6.3, T7.13 stops at what it reached
and reports the remaining cost by file; the orchestrator rules.

**6.2 The rule that decides `serial`.** A test is rightly `serial` only if at least one holds:

| # | Reason |
|---|---|
| a | it asserts a bound in seconds on the product's reaction (M6 13.1), or a rate |
| b | it measures a duration and reports it as a result |
| c | it runs four or more cores or fake robots in real time at once (ruling 79) |
| d | it suspends, kills or signals a process, or holds the interpreter lock on purpose |
| e | it failed in the parallel pass and the failure's stall section showed a stall |

Every other `serial` test moves to the parallel pass. The reason letter is written beside each
remaining marker (`@pytest.mark.serial  # a: reset within 0.035 s`), and
`tests/unit/test_conventions.py` fails a `serial` marker with no reason.

**6.3 Methods, in the order of their expected yield.**

| Method | How | Limits |
|---|---|---|
| 1. Waiting scenarios run in batches | the pattern of `tests/faults/test_stop_carrying.py`: scenarios whose cost is waiting run up to four at a time, each on its own fake robot and core; each result is kept for every criterion that reads it; a batch is run by the first test that needs it | never for a scenario that stops its core, kills or suspends a process, or asserts a bound below 50 ms; tolerances unchanged; every batch reports its own stalls |
| 2. Tests wrongly marked `serial` | rule 6.2 | after the moves the full parallel pass is run five times in a row; a moved test that fails once goes back to `serial` only with reason e, otherwise the failure is a finding |
| 3. Repetition counts | a loop that repeats a scenario to catch an intermittent defect (`ORDER_RUNS = 50`, `NOTHING_RUNS = 20`, `PLACED_RUNS = 10` and the like) keeps in the gate the smallest count `n` with `(1 - p)^n <= 0.01`, where `p` is the failure rate recorded before the fix (8 in 40 gives 21; 3 in 40 gives 60); the full count runs under `soak` | where no rate was recorded the count stays |
| 4. Duplicated coverage | two tests are duplicates when they assert the same criterion of the same document through the same interface level (unit, through the core, through the API, through the page) on the same scenario; the stricter one stays, and at equal strictness the one with a runnable break | tests at different levels are never duplicates; a test named in a ruling is never removed |
| 5. Shared set-up | a module-scoped rig where every test of the module leaves the scene as it found it, with a check at the end of each test that it did | never across files (`--dist loadfile` keeps a file on one worker) |

**6.4 What stays out of the gate as `soak`:** the full repetition counts of method 3; the long
randomised Stop run (S2); the 8-hour session (S1); the start-and-exit cycles (S3); the deep
property run (S4). What stays in the gate although it is slow: the four fixed seeds of
`test_stop_random_gate` and the gate seeds of `test_stop_hang.py`; the 61 s plan-expiry test
(`slow`, parallel pass).

**6.5 How it is shown that nothing was lost.** T7.13's report contains all four:

1. **Breaks.** `python -m tests.gate.breaks` reports `caught` for every runnable entry, before
   and after. An entry whose `caught_by` test was merged or renamed names the new id, and the
   diff of the catalogue is part of the report.
2. **Criteria.** A script lists, for every test, the references in its name and docstring to a
   criterion ("M6 8.2 criterion 6"), a ruling or an invariant. The set of references after is a
   superset of the set before.
3. **Ids.** The difference between `pytest --collect-only -q` before and after equals the
   report's table of moves, merges and removals, row for row. Each removal names the test that
   stays, the criterion, and the break the staying test catches.
4. **Assertions.** For a test that only moved (to a batch, to the parallel pass), `git diff`
   shows changes to its marker and its fixture and none to its assertions. The reviewer of R1
   reads a sample of 20.

**Acceptance.** (1) The table of 6.1, measured three times. (2) The four parts of 6.5. (3) The
whole gate green three times in a row on the result. (4) Every `prose` entry's test is unchanged
in its assertions and still present.

## 7. T7.12 Corrections from the sweeps of wave A

Wave A looks; wave B corrects. T7.12 builds what the orchestrator has ruled on from the reports
of T7.4 (the static sweep), T7.7 (two robots), T7.9 (the fixture's first findings on Linux),
T7.10 (the documents' mechanical checks, where the product and not the document is wrong), T7.11
(the chase) and run W1 if it has arrived. It also builds the two changes this file specifies
itself: the timed wait of ruling 142(b) (section 17, C3) and the window below 1280 px (section
12.3, once ruled).

Rules: one commit per finding, naming the finding; each removes the strict expected failure that
T7.4 or T7.10 left for it, and T7.16 adds a test where the finding had none; a finding in
`backend/safety/`, `backend/control/` or the Stop path is built by Opus and proven by breaking
the product; nothing is changed that no finding names.

**Acceptance.** (1) No strict expected failure of T7.4 remains. (2) Every ruled finding of wave A
is closed by a commit and a test. (3) The gate is green, and the break catalogue still reports
`caught` for every runnable entry.

## 8. Soak: T7.8 (harness) and T7.17 (runs)

What runs for hours on the simulator before the first robot day, what each run must show, and how
the result is recorded. Every soak test is marked `soak` and never runs in the gate.

**8.1 The profiles.**

| Id | What | Length | Machine |
|---|---|---|---|
| S1 | one server and one page through a whole working day of use | 8 h | development machine, nothing else running; and 30 min on the bench PC in run W2 |
| S2 | the randomised Stop sequences (`tests/soak/test_stop_random.py`) | 2,000 seeds `full` and 400 seeds `hang` | development machine |
| S3 | the server started and ended 200 times | about 1 h | development machine; 20 cycles on the bench PC in run W2 |
| S4 | every property test at 20 times its number of examples, not derandomised, with the seed printed | as long as it takes | development machine |

**8.2 S1, the session.**

Set-up: the server started as its own process by the entry point `scripts/start` uses, with
`--sim` and two fake robots at real time (`time_scale` 1.0): `cr3` with
`reserve_stop_connection: true`, `cr3b` with `false`, a gripper on both. One page in Chromium
(Playwright), kept open for the whole run with the Plots and the 3D view visible, holding control
of `cr3`. One Python client (`websockets`, `httpx`) holding control of `cr3b`. A sampler in the
test process reads, every 60 s, from outside the server: its resident memory, its thread count,
its open file descriptors and how many of them are sockets (Linux: `/proc/<pid>`; Windows: the
working set and the handle count through `ctypes`), the page's JavaScript heap after a forced
collection and its DOM node count (through the browser's debugging protocol), the size and file
count of every directory under the data directory, and each fake robot's count of open
connections per port.

One cycle lasts about 5 minutes; S1 runs cycles until 8 h have passed (about 96). The page drives
`cr3` and the Python client drives `cr3b`, the same steps half a cycle apart, so that the two
robots are rarely in the same step:

| Step | What |
|---|---|
| 1 | Enable with its confirmation; jog every joint both ways for 5 s (twelve jogs); one jog held 40 s (ruling 79 tested only 10 s of the 30 s of T5.10 criterion 13) |
| 2 | six Cartesian steps, three in each frame |
| 3 | save two points; go-to both ways by the joint path and by the linear path; one go-to released half way and continued |
| 4 | Stop pressed during a jog; Clear Stop |
| 5 | drag mode on; the simulated hand moves the arm for 10 s; a point saved; drag mode off |
| 6 | Connect gripper (in the first cycle and after every lost dashboard link); Home (first cycle); Open, Close, the slider; an object grasped, carried through one go-to, released |
| 7 | a recording of 60 s; in every tenth cycle a diagnostics export and a timing self-test |
| 8 | one disturbance, taken in turn from the list below |
| 9 | Disable; 20 s idle. The sampler's "idle point" is the end of this step |

The disturbances of step 8, in a fixed order that repeats, each followed by the operator actions
that recover from it: the dashboard connection dropped; the feedback connection dropped; the
motion connection dropped during a jog; the feedback silent for 0.5 s during a jog; an alarm; the
E-stop (then Clear errors, Power on, Enable); not in TCP mode for 5 s; the gripper silent; the arm
held back during a jog (a tracking fault, the fault latch, Clear Stop); Take Over by the other
client and back; the control socket closed during a jog; the page reloaded.

**Pass criteria of S1.** The first 30 minutes are warm-up and are left out of every slope.

| # | Figure | Limit |
|---|---|---|
| 1 | Server memory: least-squares slope of the 60 s samples from 0.5 h to 8 h | at most 2.0 MB per hour |
| 2 | Server memory: median of the last 30 min minus median of minutes 30 to 60 | at most 20 MB |
| 3 | Threads: the set of thread names at every idle point | equal to the first cycle's |
| 4 | Open file descriptors (Windows: handles) at idle points: largest of the last hour minus largest of the first hour | at most 2 (Windows: at most 20) |
| 5 | Sockets at every idle point: the server's count, and each fake robot's open connections per port | equal to the first cycle's |
| 6 | Page: JavaScript heap after a forced collection, slope from 0.5 h to 8 h | at most 1.0 MB per hour, and last minus first at most 10 MB |
| 7 | Page: DOM nodes at the last idle point, the whole document in three parts: (a) everything outside the Recording panel (`panel-record`) and the self-test panel (`panel-selftest`); (b) the Recording panel; (c) the self-test panel | (a) at most 1.10 times the first cycle's; (b) never more than 50 rows in the list at any idle point, and from the first idle point with 50 rows on, at most 1.10 times that point's count; (c) at most 1.10 times its count at the first idle point after its first result |
| 8 | Page: console errors; reloads the run did not ask for | 0; 0 |
| 9 | `ServoJ` arrival intervals at each fake robot, per hour: median | 30.0 ms within 0.5 ms |
| 10 | the same: share above 35 ms; largest | at most 0.001; at most 45.0 ms |
| 11 | Drift of the loop's timing: median of each hour minus median of hour 1; 99.9th percentile of hour 8 minus that of hour 1 | within 0.1 ms; at most 2.0 ms |
| 12 | Every jog of `n` sends: time from its first to its last `ServoJ` | `(n - 1) x 30 ms` within 5 ms |
| 13 | Every timing self-test of step 7 | `PASS`; `tick_late_fraction` of the last at most that of the first plus 0.001 |
| 14 | Feedback: packet rate at every sample outside a disturbance; `timestamp_regressions`; `recorder_dropped_rows` | 125 per second within 2; 0; 0 |
| 15 | `backlog_events`, `resync_events`: increases | only within 2 s of a disturbance that drops or silences a link |
| 16 | Every disturbance | ends in the state and with the cause the specification gives, within the specified time; after the operator actions the robot is `enabled_idle` within 30 s |
| 17 | Stop latches, faults and notices of level `error` that no step asked for | 0 |
| 18 | The other robot during a disturbance of one | no fault, no latch, no event of its own, no gap above 45 ms in its `ServoJ` arrivals (section 9.3) |
| 19 | Each fake robot: `unmodelled_commands`; `gripper_forbidden_writes`; Modbus masters held at an idle point; `ServoJ` received while `drag_status == 1` | empty; 0; at most 1; 0 |
| 20 | Server log: lines of level `ERROR` whose code is not on the run's list of expected codes; tracebacks on the server's error output | 0; 0 |
| 21 | `data/logs/`: total size at every sample | at most 61 MB (six files of 10 MB, `core.md` 11) |
| 22 | each motion-records file | at most 4 MiB plus one record |
| 23 | `data/backups/<kind>/` | at most ten files per kind |
| 24 | `data/recordings/`, `data/diagnostics/`, `data/selftest/` | reported per hour, not judged: they are the operator's files, and no document gives the last two a retention rule (section 17, D6) |
| 25 | The run | reaches 8 h; the harness itself raised nothing |

A criterion that cannot be measured makes the verdict `INCOMPLETE`, never `PASS`.

**8.3 S2, the randomised Stop sequences.** The generator of `tests/stoprandutil.py` gains the
events the reviews of Phase 2 and 3 found defects around and the script does not reach today
(T7.8 builds them before the review, R1 may ask for more): an operation pending when the latch
comes (`enable`, `power_on`, `clear_error`: rulings 1, 2, 11, 13); the idle timer's disable
firing during a sequence (ruling 26); the shutdown beginning during a sequence (rulings 101,
129(a)); a second robot in the same process that is jogging and must not be touched. Pass: no
violation of an invariant in any seed; Clear Stop accepted within 3.0 s of the heal in every run
(ruling 144 measured 2.8 s) or within the hold of ruling 145(a) where it applies. The seeds run
with `-n 0`. If the whole run would take more than 12 h it may be split over up to four processes
with separate seed ranges on a machine with eight idle cores; then every failing seed is run
again alone ten times: failing alone is a finding; passing ten of ten with a stall shown at the
first failure is recorded as the environment.

**8.4 S3, start and exit.** 200 cycles: start with `--sim`; Enable; one scene in turn (nothing;
a jog running; drag mode ours; a gripper holding an object); end the server by one way in turn
(Ctrl+C; the termination signal; on Windows also Ctrl+Break and the console window closed).
Pass, in every cycle: the process is gone at most 4.5 s after the request (`session.md` 10.1 and
10.2); the fake arm reads disabled and not in drag mode; with a gripper connected exactly one
`ModbusClose` and no register write arrived; no `server.json`, no held lock, no child process
remains; the next start listens within 10 s. And over the run: the fake robot holds no Modbus
master after any orderly exit.

**8.5 S4, the deep property run.** With `SOAK_PROPERTY=1` every property test runs 20 times its
own number of examples, not derandomised, with the seed printed. Pass: no failure. A failing example is
a finding and is pinned as an ordinary test with its fix (ruling 113).

**8.6 How a run is started and how its result is recorded.** One command per profile, so that
`scripts/pc_tests.py --soak` (section 11.2, row 7) and the harness agree without either reading
the other: `python -m pytest tests/soak/test_session.py -m soak -n 0` with `SOAK_MINUTES`
(default 480); `tests/soak/test_start_exit.py` with `SOAK_CYCLES` (default 200);
`tests/soak/test_stop_random.py` as today (`STOP_RANDOM_N`, `STOP_RANDOM_BASE`,
`STOP_RANDOM_OUT`); S4 as `SOAK_PROPERTY=1 python -m pytest tests/property -n 0`, read by
`tests/property/conftest.py`. `SOAK_OUT` names
the directory of the result (default `data/soak/`). The harness writes `data/soak/soak-<profile>-<UTC time>.json`
(`format_version` 1) and a `.txt` beside it:

- the machine (as `scripts/pc_tests.py` reports it), the commit, whether the checkout was clean,
  the configuration, the start and end times;
- every sample;
- one line per criterion: number, figure, limit, measured value, `PASS` or `FAIL`;
- every disturbance with its time, the state reached and the time to recover;
- everything unexpected, with the 200 log lines before it;
- the verdict: `PASS`, `FAIL` or `INCOMPLETE`.

A failing criterion does not stop the run: the run goes on to its end so that one run shows every
failure. The files are untracked. The orchestrator copies the criteria table of each run into
BOARD.md with the ruling that accepts it.

**8.7 Which run counts.** A soak result counts for the milestone only if no file under
`backend/` or `frontend/src` changed between its commit and the commit of the final gate (T7.20).
After a change: S1 is run again for 1 h (criterion 2 judged over that hour, the slopes not
judged), and if the change touched `backend/safety/`, `backend/control/`, `backend/core/robot_core.py`
or `backend/robot/dashboard.py`, S2 is run again at 500 seeds.

**Acceptance of T7.8.** (1) Each profile runs for 2 minutes in a test of its own that is marked
`slow`, not `soak`, and is in the gate, so that the harness cannot rot. (2) Each criterion of S1
is proven by one deliberate break, made in a scratch copy and named in the harness's docstring:
for example a list in the server that grows by one entry per jog fails criterion 1; a socket left
open at a reconnect fails criterion 5; a ticker paced by a relative sleep fails criterion 12.
(3) The sampler's own cost is under 1 % of one core. (4) The result file of a 2-minute run has
every field of 8.6.

**Acceptance of T7.17.** S1 to S4 each end `PASS` on the commit of wave C, or their findings are
ruled, fixed and the run repeated as 8.7 says.

## 9. T7.7 Two robots end to end

`PLAN.md` promises a second arm later (decision 35) and requires the proof now (item 47). Today a
fixture runs sixteen test files once with one and once with two fake robots, and one browser test
(E17) shows the selector. That proves two robots can be served. It does not prove that one can
fault without touching the other. These tests are in the local gate, not in CI.

**9.1 The two robots.** `cr3`: `reserve_stop_connection: true`, payload 1.3 kg, joint speed cap
18 deg/s, a gripper. `cr3b`: `reserve_stop_connection: false`, payload 0.5 kg, joint speed cap
9 deg/s, a gripper. The values differ on purpose: a command that carries the other robot's value
is then visible in the fake robot's record. Two clients: client 1 holds `cr3`, client 2 holds
`cr3b`, except where a row says one client holds both.

**9.2 Every phase's capability on both at once** (`tests/integration/test_two_robots.py`).

| # | Scenario | Must hold |
|---|---|---|
| 1 | Phase 1: both stream; a recording on each at the same time for 20 s | 125 rows per second within 2 on each; 0 dropped; each file holds only its robot's angles |
| 2 | Phase 2: Enable both at the same moment from two clients | both `enabled_idle`; each `EnableRobot` carries its own payload; each robot's operation result names its own robot |
| 3 | Phase 3: a jog on both at once for 10 s (`serial`) | each fake's `ServoJ` intervals: share above 35 ms at most 0.001, none above 45 ms; each arm's speed within its own cap; no fault |
| 4 | Phase 3: a Cartesian step on each | each plan is made with its own robot's kinematics queries; a plan id of one robot is refused on the other |
| 5 | Phase 4: a joint go-to on `cr3` while a linear go-to runs on `cr3b` | both arrive; the points of one robot are never listed for the other; the same point name on both is allowed |
| 6 | Phase 4: drag mode on `cr3` while `cr3b` jogs | `cr3` receives no `ServoJ`; `cr3b` is not disturbed |
| 7 | Phase 4: Connect gripper, Home, a move and a grasp on both | every Modbus command reaches only its own robot; the master index of one is never used on the other |
| 8 | One client holds both locks and jogs `cr3`; its control socket closes | the jog ends as `connection_closed`; both locks are kept 5.0 s and then freed (`session.md` 5) |
| 9 | The operator's Stop while both move | both latch (`PLAN.md` decision 35: Stop stops every robot); Clear Stop is per robot: clearing `cr3` leaves `cr3b` latched |
| 10 | Shutdown while `cr3` is in drag mode and `cr3b` holds an object | both disabled inside 4.0 s; `StopDrag()` only to `cr3`; one `ModbusClose` each; no register write |

**9.3 One robot never touches the other** (`tests/faults/test_two_robots_isolation.py`). For each
event on `cr3` below, `cr3b` is put in turn in each of four scenes: enabled and idle; jogging;
in drag mode of ours; a gripper holding an object. "Untouched" means all of: `cr3b` receives no
command but its polls and its own stream (its record is compared with a run in which the event
did not happen); its motion goes on with no gap above 45 ms between `ServoJ` arrivals; its state,
its Stop latch number and its session epoch do not change; no event is published for it.

| # | Event on `cr3` | `cr3b` |
|---|---|---|
| 1 | an alarm; the E-stop (the arm powered off) | untouched |
| 2 | the feedback link lost; the dashboard link lost; the motion link lost during a jog; not in TCP mode; the wrong robot type | untouched |
| 3 | a motion fault (the arm held back: `tracking_error`), with its fault latch and `ResetRobot()` | untouched: **a fault latch belongs to its robot** (the latch, its number and its sequence live in that robot's core, `motion.md` 12); `ResetRobot()` reaches `cr3` only |
| 4 | a Stop sequence that escalates to its disable rung | untouched |
| 5 | external control (the arm disabled from outside; moved from outside) | untouched |
| 6 | the gripper silent, which costs `cr3` its dashboard link (`gripper.md` 4) | untouched |
| 7 | the idle timer disables `cr3` (nobody holds it); `cr3b` is attended | untouched |
| 8 | Take Over of `cr3` by a third client | untouched |
| 9 | `cr3` is a robot that is not simulated, with only Phase 1 passed (the fake robot passed to the runtime as a real one, as the phase-lock tests do); `cr3b` has every phase | every Phase 2 to 4 route of `cr3` answers `phase_locked` and sends nothing; every route of `cr3b` works |
| 10 | `cr3` has no joint limits configured; `cr3`'s calibration is refused | `cr3`'s motion is unavailable with its reason; `cr3b` untouched |
| 11 | the fake robot process of `cr3` is killed | untouched; `cr3` reads `disconnected` and reconnects when the process returns |
| 12 | a `StopDrag()` to `cr3` that is never answered, at shutdown | `cr3b` is disabled on time (ruling 126(b) measured 0.50 s) |

Row 3 pins something no specification states in so many words. If a document or the code says
that a fault on one robot latches the other, the tester stops and reports it (section 17, D4).

**9.4 The page with two robots** (`tests/e2e/phase7-two-robots.spec.ts`).

| Id | Scenario | Expected |
|---|---|---|
| E56 | the selector on `cr3b`; `cr3` gets an alarm | the page shows `cr3b`'s state unchanged; the selector marks `cr3` as needing attention, or the top bar says so (as `ui.md` section 8 will specify; T7.1 and T7.7 agree the words before either is merged) |
| E57 | a jog held on `cr3`; the selector cannot be changed during the hold, or changing it releases the jog | never a jog that continues for a robot the page no longer shows |
| E58 | Stop pressed while `cr3b` is shown | both robots latch; switching to `cr3` shows its latch |
| E59 | every Phase 4 panel after switching robots | points, plan, drag toggle and gripper values are the shown robot's; a plan made for `cr3` cannot be run after switching to `cr3b` |
| E60 | two tabs, each in control of one robot, both jogging | both arms move; each tab's Log shows only what it should |

**Acceptance.** (1) Every row of 9.2, 9.3 and 9.4 has a test. (2) Rows 3, 4, 9 and 12 of 9.3 and
rows 9 and 10 of 9.2 are each proven by breaking the product. (3) The tests of 9.3 are `serial`
(reason a); the four scenes of one event run as one batch (section 6.3, method 1). (4) The new
serial tests add at most 3 minutes before T7.13 and are inside its 12 minutes after.

## 10. T7.16 Tests of M7's product changes

Written by the tester from this file and the specifications, without reading the implementer's
code first, as in every milestone.

| File | Proves |
|---|---|
| `unit/tools/test_preflight_lock.py`, and a case in `integration/` against a fake robot passed as a real one | section 12.1, criteria 1 to 4 and 6 |
| `unit/core/test_procstat.py`; a case in the diagnostics tests | section 12.2, criteria 1 to 4 |
| `unit/test_pc_tests_report.py` | section 11.2: the stand-in suite of three tests and every section of the report |
| `e2e/phase7-window.spec.ts` | section 12.3 |
| `integration/test_route_table.py` (wave D) | review R3: every route and message of the application appears in the reviewer's table with the checks the table gives it, read from the running application |
| one file per finding of T7.12 and T7.19 that had no test | the finding, proven by breaking the product where it is safety-relevant |

**Acceptance.** Each file exists and passes; the tests of section 12.1 criterion 1 and of every
safety-relevant finding name their break in the docstring and gain a catalogue entry (section 5).

## 11. Windows

The code is written on Linux and runs on Windows. Nothing since `phase-2` has run there: all of
Phase 3 and Phase 4 (the Python suite alone grew by more than 3,500 tests since the Phase 3 gate),
five new operator tools and the test tool itself. The bench PC's inbound connections are
blocked and nobody from the team is present when the owner runs the tests. So the run must
explain itself in one uploaded file.

### 11.1 T7.4 What can be checked on Linux now

Static tests over the source (`ast` and plain text), in the gate. Each has a list of allowed
exceptions, every exception with its reason, and a self-test that shows the checker finds a
planted case (as `test_timed_waits.py` and `test_time_sources.py` do today).

| # | Forbidden or required | Over | Why |
|---|---|---|---|
| 1 | `time.monotonic`, `time.time` used for an interval | `backend/`, `scripts/` (today: `backend/` only) | `CLAUDE.md` |
| 2 | a timed `Event.wait`, `Condition.wait`, `queue.get(timeout=)`, `JobQueue.get` or a socket timeout that paces periodic work | all of `backend/` (today: `robot_core.py` only, eight pinned waits) | `CLAUDE.md`; rulings 142(b), 145(b). The recording figures' refresh every 0.25 s is periodic by its own description: section 17, C3 |
| 3 | `open(`, `read_text(`, `write_text(` on a text file without `encoding="utf-8"` (or `utf-8-sig` where a ruling says so) | `backend/`, `scripts/`, `tests/` | `CLAUDE.md` |
| 4 | `fastapi.testclient` | `tests/` | `CLAUDE.md` |
| 5 | `os.kill(`, `signal.SIGKILL`, `SIGSTOP`, `SIGCONT`, `SIGHUP`, `os.fork`, `os.getpgid`, `os.killpg` outside a branch that is taken only off Windows | `backend/`, `scripts/` | on Windows `os.kill(pid, 0)` ends the process it was meant to look at |
| 6 | imports of `fcntl`, `pty`, `termios`, `resource`, `pwd`, `grp`; `socket.AF_UNIX`; `loop.add_signal_handler`, `loop.add_reader` outside such a branch | `backend/`, `scripts/` | not on Windows |
| 7 | `os.rename`, `Path.rename` onto a name that may exist | `backend/`, `scripts/` | on Windows it fails where `os.replace` succeeds |
| 8 | `SO_REUSEADDR` set on a listening socket on Windows | `backend/` | on Windows it lets a second process take the port |
| 9 | a literal path beginning `/tmp`, `/dev/`, `/proc/`, `~/` or containing a backslash outside a `.bat` file or a documented Windows-only branch | `backend/`, `scripts/` | paths |
| 10 | a file name the product or a tool builds from a time, a robot id or a point name: characters `< > : " / \ | ? *`, a trailing dot or blank, the reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1` to `COM9`, `LPT1` to `LPT9`) | every place a name is built: recordings, diagnostics, backups, results, set-aside files | not allowed in a Windows file name |
| 11 | tracked files: two names that differ only in case; a path longer than 180 characters; a reserved name; a symbolic link (ruling 148) | `git ls-files` | the checkout itself |
| 12 | every text a tool or script prints is ASCII, or the tool sets its output to replace what the console cannot show | `backend/tools/`, `scripts/` | a console in code page 437 or 1252 raises on other characters |
| 13 | a program started by name: `npm`, `npx`, `node`, `git` resolved with `shutil.which` or run through the tools' runner | `backend/tools/`, `scripts/` | `npm` is `npm.cmd` on Windows |
| 14 | a CSV or text file written by the product: its line ending is stated and tested (`newline=` given) | `backend/` | `\r\n` doubling |
| 15 | every `scripts/*.bat` has its `.sh` twin and the other way round; every `.bat` has CRLF line endings and no character outside ASCII | `scripts/` | the wrappers |
| 16 | a temporary file that is opened a second time while still open; a directory handed to `os.fsync` | `backend/`, `scripts/` | fails on Windows |
| 17 | `@pytest.mark.serial` without its reason letter (section 6.2); a test that imports an underscore name of `backend.core` and is not on the pinned list of rulings 112(d) and 139 | `tests/` | the rules of the suite |

**Acceptance.** (1) Each row is a test with a planted-case self-test. (2) The report lists every
case found on `main`, by file and line, each as "exception, because …" or "finding". (3) The
tests are merged green: a finding not yet fixed is a strict expected failure naming the finding,
which T7.12 removes when it fixes it. (4) No exception list entry is without a reason.

### 11.2 T7.6 What `scripts\test.bat` runs and writes

**Today** (`scripts/pc_tests.py`, 771 lines, standard library only): it refuses while the server
runs (exit 5); builds `.venv-test` from `requirements-dev.lock` with hashes; runs the parallel
pass and then the serial pass; with `--browser` the frontend checks and both Playwright suites;
runs every test under the network guard; writes `data/test-results/test-results-<time>.txt` with
a summary, each failure's whole output (up to 60,000 characters), the machine (system, CPU,
cores, Python, Node, priority, commit, clean or not), the commands, notes and the skipped tests.

**What is missing to diagnose a failure from the file alone**, and what T7.6 adds:

| # | The report gains | Why |
|---|---|---|
| 1 | For each pass: its wall time and the 50 slowest tests with their times | the gate's cost on Windows is not known; a test near its 60 s limit there is the next failure |
| 2 | For each failed test: its duration; the stall section (already in its output); the exact command that runs it again alone | ruling 82 |
| 3 | For each failed test that started a server or a fake robot: the last 200 lines of that process's log and the last 100 entries of the fake robot's record (T7.9 attaches them through a fixture; T7.6 prints them) | the failure's own output shows the assertion, not what the product did |
| 4 | **Each failed test is run once more alone** (`-n 0`) at the end, and the report says "failed again alone" or "passed alone" beside it. The exit code stays non-zero | separates what Windows breaks from what a busy machine breaks, without calling anything load |
| 5 | A section "Measurements": every property a test recorded (`record_property`), as `name = value unit`, grouped by test | the Windows probes of 11.3 report numbers, not only pass or fail |
| 6 | The machine, measured before the first test: Windows version and build; the timer resolution in force; `time.sleep(0.001)` and `Event.wait(0.001)` as really slept (median, 99th percentile, largest of 1,000); the resolution of `perf_counter`; the power plan and whether on battery; memory total and free; free disk space; the console host and code page; the locale; the display's size and scale; whether the checkout path has a blank or a character outside ASCII, and its length; the Chromium version Playwright uses and the GPU's renderer name | every Windows-only behaviour of 11.3 depends on one of these |
| 7 | With `--soak MINUTES`: S1 for that long and S3 for 20 cycles (section 8), their criteria tables in the report | memory and handles on Windows |
| 8 | A zip beside the report when anything failed: the junit files, the Playwright traces and screenshots of failed browser tests, the attached logs; at most 50 MB; the report names it | the page's failures cannot be read from text |
| 9 | Paths are written relative to the checkout, and the home directory as `~`: the user's name does not appear in the file | the file is uploaded by hand to cloud storage |
| 10 | The first line of the report: the commit, the run's options, the verdict, and the counts of passed, failed, "failed again alone", "passed alone" and skipped | read first |

Unchanged: the exit codes; the network guard; `.venv` is never touched; nothing in `data/` but
`test-results/` and, with `--soak`, a data directory of the run's own under it.

**Acceptance.** (1) Each row is tested on Linux with a stand-in suite of three tests (one passes,
one fails always, one fails only in parallel): the report has every section and the right label
on each failure. (2) The report of a run with 200 failures stays under 15 MB. (3)
`tests/unit/test_stdlib_only.py` still holds for the tool. (4) `docs/development.md` describes
the report as built.

### 11.3 T7.9 The Windows-only behaviours that have never been exercised

Each row is a test under `tests/windows/` that is skipped off Windows and that records its
measurements with `record_property`, so that they reach the report (11.2 row 5) whether the test
passes or fails. Where a row says "also on Linux", the same test runs in the gate with the Linux
expectation.

| # | Behaviour | The probe | What the bench run must record | Pass |
|---|---|---|---|---|
| WP1 | **Closing the console window.** Windows ends a process about 5 s after its window is closed; the shutdown has 4.0 s and the handler blocks at most 4.5 s (`session.md` 10.1, 10.2). Phase 3 and 4 added steps (halt, `StopDrag()`, `ModbusClose`) that have never met the real limit | the server started with `--sim` in a console of its own; the fake arm in each of five scenes (enabled and idle; a jog running; drag mode ours; a gripper holding an object; `StopDrag()` never answered); the console window closed as an operator closes it (the close message posted to the console's window) | per scene: seconds from the close to the process's end; the process's exit code; whether the log's last line is the end of the shutdown sequence; from the fake robot: when `DisableRobot()` arrived, whether the arm reads disabled, the `ModbusClose` count | the arm disabled in the first four scenes; the log complete; at most 4.5 s. The fifth scene: the documented known limit, recorded, not judged |
| WP2 | The same through `scripts\start.bat`, whose launcher restarts a crashed server after 2 s (ruling 136(b)) | the launcher's window closed with the fake arm enabled | whether a second server appeared; whether the arm was disabled | no second server; the arm disabled |
| WP3 | Ctrl+C and Ctrl+Break in the five scenes | the console events sent to the server's process group | as WP1 | as WP1 |
| WP4 | **Timer rounding.** A timed wait rounds to about 15 ms; a sleep to an absolute `perf_counter` deadline does not | the ticker alone for 60 s; then the motion loop jogging a fake robot for 60 s with the browser suite's page open | intervals: median, 99.9th percentile, largest, share more than 5 ms late; the same for the fake robot's `ServoJ` arrivals; the supervisor cycle's intervals; the reserved Stop worker's reconnect time (ruling 142(b) measured 0.2195 s and 0.2003 s on Linux) | the limits of `core.md` 13.3: late share at most 0.001, largest at most 45 ms; the reconnect within 0.03 s of the Linux figure |
| WP5 | The timing self-test under a real browser on this PC's GPU (its limits are provisional "until the first run on the bench PC") | one 60 s self-test with Plots and the 3D view visible (`--browser`) | all twelve figures of `core.md` 13.3 and the verdict | `PASS`. A `FAIL` here is known before Phase 1 check 6 instead of at it |
| WP6 | **`os.replace` retries.** Five retries 50 ms apart when another program holds the target (`core.md` 9) | (a) the target held open without sharing for 120 ms: the write succeeds; (b) held for 400 ms: `StorageError`, the old file whole, no temporary file left; (c) 1,000 atomic writes of a points file with nothing holding it | the attempts used in (a); in (c) how many writes needed a retry and the most retries one needed | (a) and (b) as stated; (c) none fails. A write in (c) that needed retries is recorded: something on this PC (an antivirus or indexing service) opens new files |
| WP7 | **Priority classes** (ruling 31) | the server started with `normal`, `above_normal` and `high`; with `--sim` | the class in force of the server and of the simulator child, as `doctor` and the health route report them | each equals the setting |
| WP8 | **Connecting to a closed port** can take about 2 s and end as a timeout instead of a refusal (`CLAUDE.md`) | five connections to a closed port on 127.0.0.1; then the server started against a fake robot that is not there | the seconds and the outcome (`refused` or `timeout`) of each; the link reason and message the server shows; how long the first connection after the fake robot appears takes | the message is one of `core.md` 4.2's; the server connects within its retry schedule plus 2.5 s. Also on Linux |
| WP9 | The locks: one server per data directory and per robot (`session.md` 3) | a second server; `setup`, `update`, `preflight` (section 12.1), `reset_check`, `suspend_server` and `test.bat` while a server runs; then the server ended with `taskkill /F` and a new one started | each refusal's exit code and words; whether the start after the kill succeeds without a manual step | every refusal as specified; the start succeeds |
| WP10 | `suspend_server` on Windows (rulings 106, 115(a), 116(a)): its POSIX path is tested, its Windows path through a stand-in library | a server frozen for 2 s and released; Ctrl+C during the freeze; a second Ctrl+C during the release | the lines printed, with `FROZEN` and `RUNNING AGAIN`; the fake robot's longest gap between `ServoJ` arrivals; whether the server ran again in every case | the server always runs again; the lines as `tools.md` 10 |
| WP11 | The PC kept awake while an arm is enabled (ruling on T4.9) | Enable and Disable on a fake robot | the execution-state flags requested and released | as specified |
| WP12 | A checkout and a data directory whose path has a blank and a character outside ASCII, and a data directory under a path 200 characters long | `setup --check`, start with `--sim`, one recording, one diagnostics export, one saved point, `doctor`, in such a directory | each step's exit code; the names of the files written | all succeed. Also on Linux |
| WP13 | A console in code page 437 | every tool run with `--help` and with one refusal, its output captured as the console would encode it | any character that could not be encoded | none |
| WP14 | The fake robot under the network guard on Windows: connections to 127.0.0.1 take another path there than on Linux | the fake robot's three ports opened and closed 200 times | the longest accept and the longest close | none above 1.0 s |

The existing Windows-only tests (the console-event handler, the keep-awake thread, the priority
class reported) stay where they are. A probe that cannot be automated on the bench PC (WP1 and WP2
depend on how the console window is hosted) is reported as skipped with the reason, and its
manual form is then the first item of "Before the first day" in the runbook (section 13.2): the
owner closes the window of `scripts\start.bat --sim` with the simulated arm enabled and in drag
mode, starts it again, and the Log's first lines say whether the arm was disabled.

**Acceptance.** (1) Every row is a test; on Linux each is collected and skipped with a reason
that names Windows, or runs with its Linux expectation. (2) Each records the figures of its
column. (3) The fixture of 11.2 row 3 attaches the logs of a failing test's processes and is
itself tested by a test that fails on purpose inside a sub-run. (4) No probe opens a connection
outside 127.0.0.1.

### 11.4 T7.21 The two bench runs

| Run | When | Command | The owner uploads | Then |
|---|---|---|---|---|
| W1 | as soon as T7.6 and T7.9 are merged and pushed | `scripts\test.bat --browser` | `test-results-<time>.txt`, and the zip if the report names one | the orchestrator reads it; every failure is ruled as a product defect on Windows, a test's assumption, or the machine; the fixes go to T7.12 or T7.19 |
| W2 | on the commit of the final gate (T7.20) | `scripts\test.bat --browser --soak 30` | the same | M7 closes only when W2 has no failure that "failed again alone", every "passed alone" failure is explained with its stall section or ruled, and every probe of 11.3 has a recorded result |

Each run takes the owner two commands and one upload: `scripts\update.bat` (or `git pull` and
`scripts\setup.bat`), then the command above. Expected length: unknown until W1; the report of W1
says it. If the bench PC cannot be used, the fallback is one manual run of the workflow on
Windows (`gh workflow run ci.yml -f os=windows`), which only the owner may order (section 17,
O3); the probes WP1 to WP3, WP5, WP12 and WP13 cannot run there in the same way.

The tags `phase-3` and `phase-4` are set by the orchestrator when W2 is accepted (rulings 37
and 70).

## 12. Small product changes

### 12.1 T7.5 Preflight and the robot lock (F1)

Today `backend/tools/preflight.py` opens its connections whether or not a server on this PC
holds the robot. `CLAUDE.md` rule 2 says only one machine talks to the robot at a time; on one
machine the robot lock enforces it for every other tool (`reset_check`, `characterise apply`).

Rule: before it opens any socket, preflight takes the robot lock (`session.md` 3, the lock the
server takes when it has a robot that is not simulated), the way `reset_check` does. If the lock
is held it prints the tools' common message for a running server, opens nothing, writes no
diagnostics file and exits with code 5. It holds the lock until it has closed its last socket,
on every way out (pass, fail, Ctrl+C, an internal error). A server started while preflight runs
is refused by the same lock. With `--host` on a loopback address (`127.0.0.0/8`, `localhost`, `::1`) the lock is not
taken (a fake robot is not the robot). Preflight does not take the checkout lock: it changes nothing
in the checkout, and it may be run from another clone.

The lock is per machine. It cannot see a server on the other machine; rule 2 remains the
operator's, and the runbook says so at Phase 0.

**Acceptance.** (1) With the lock held by another process: exit 5, the message, no connection
attempt reaches a listening fake robot passed as a real one, no file written. (2) The lock is
released on each of the four ways out; a server starts right after each. (3) A server started
during a preflight run exits with its own "already running" refusal. (4) A loopback `--host`
takes no lock. (5) `preflight.md` (T7.2) lists exit code 5 and the refusal; troubleshooting
section 7 gains its row (T7.14). (6) The tool still imports with the standard library only; the
layering test allows preflight exactly the two imports it allows `setup` and `update`.

### 12.2 T7.6 Process figures in the diagnostics file

A robot day's only channel is the diagnostics file. Today it cannot show that the server's
memory, threads or handles grew during the day. The server samples its own process every 60 s on
a thread of its own (`cr3-procstat`, sleeping to an absolute `perf_counter` deadline, never a
control thread): resident memory, thread count, open handles (Windows) or file descriptors
(elsewhere), collector counts, uptime. It keeps the last 1,440 samples (24 h) in a preallocated
ring and writes them into the diagnostics zip as `server/process.json` (`format_version` 1). A
figure the system cannot give is null. Nothing is published, nothing is shown on the page, no
route is added.

**Acceptance.** (1) The member exists in every export, with one sample at least. (2) The thread
does no work when the sample is not due and costs under 1 ms per sample. (3) A failure to read a
figure is a null and one warning in the log, once. (4) The ring never grows. (5) Soak S1 compares
the server's own figures with the sampler's from outside: within 5 %.

### 12.3 The window below 1280 px (ruling 128(d), first half; part of T7.12, once ruled)

Three rulings speak of it: 25 (a known limit: the page scrolls sideways and the Stop region
covers part of the top bar), 128(d) (open: is the page usable under 1280 px) and 131(c) (the page
needs 1280 px; the setup guide says so). Proposed (section 17, C2): 131(c) stands and the
question of 128(d) is closed as "not supported", with two things the page must still do:

1. At every window size from 800 by 500 px up, the Stop button is wholly inside the window and
   can be pressed without scrolling.
2. In a window narrower than 1280 px or lower than 720 px the page shows one line at the top:
   "This window is smaller than 1280 by 720. Parts of the dashboard are off the screen. Make the
   window larger." It hides nothing and disables nothing.

**Acceptance.** Browser tests at 800 by 500, 1024 by 600, 1279 by 720 and 1280 by 720: Stop's
box is inside the viewport and a press latches; the line is shown in the first three and not in
the fourth; E52 still passes.

### 12.4 T7.11 The tab that never held control (ruling 128(d), second half)

Seen once in about twelve runs of one browser test: on a fresh server a tab showed "Controlled by
tab-…" and never held control. Not captured.

T7.11 writes one browser test that opens a fresh server and one tab 300 times (in batches, each
on a new server process), and after 2 s asserts that the tab holds control of every robot whose
lock was free (`session.md` 5: the first tab gets control automatically). Every run keeps the
server's log and the control socket's frames; a failing run keeps the Playwright trace too.

| Outcome | Then |
|---|---|
| it fails at least once | the capture is the finding; the orchestrator rules; T7.12 or T7.19 fixes; the test stays in the suite with the count that method 3 of section 6.3 gives |
| 0 failures in 300 | recorded as not reproduced; the browser suite's fixture keeps the control socket's frames for every test from now on, so that the next occurrence anywhere is captured; ruling 128(d)'s second half is closed with that |

## 13. T7.15 The runbook as one document

`docs/robot-day.md` has 2,686 lines in five phase sections written at five different times. The
results sheets of Phases 2 to 4 are paragraphs. The questions only the robot can answer are
spread over the rulings. T7.15 makes it one document. **It changes no check's procedure and adds
no command the robot receives** (the two proposed additions of 13.6 wait for the owner).

### 13.1 The standard, and why the model is Opus

Rulings 131(a) and 136(a): no sentence may put a hand between the jaws or under an enabled arm;
before any jog, step or go-to the hand comes off the arm, the person steps out of its reach, and
that hand is at the E-stop. Two reviews in a row found a blocker of exactly this kind in text a
Sonnet package had written and corrected. By `PLAN.md` section 11 a task moves up a tier after
the cheaper model has failed its criteria; this one has.

**Every check in which anything can move** gets one line in a fixed form, directly under its
heading:

```
**Where everyone is:** operator: <hand> on the mouse, <hand> <place>; second person: <place or "not needed">; <who> is inside the arm's reach: <"nobody" or the one stated exception>.
```

"Anything can move" means: the check sends, or can cause, `PowerOn`, `EnableRobot` (the arm
settles when its brakes release), `DisableRobot` (the arm drops a few millimetres, `PLAN.md`
section 3), a jog, a step, a go-to, drag mode, a gripper Home, Open, Close or move, or the
release of the E-stop. The places are from a fixed list: "on the E-stop"; "on the arm at the
forearm or wrist" (drag mode only); "away from the arm and the gripper"; "at the keyboard". A
check where a hand is on the arm and a motion follows says in its own line when the hand comes
off.

### 13.2 The parts of the document

| Part | Contents | New or existing |
|---|---|---|
| General rules | as today, plus: the hands rule above; the list of every tool the runbook uses | existing, extended |
| **Before the first day** | the table of 13.3 | new |
| **The order of the days** | the table of 13.4 | new |
| Phase 0 to Phase 4 | as today. Each phase gains at its head: what must be true before it starts, how long it takes, which checks need a second person (derived from the lines of 13.1), where the day may end | existing, each with a new head |
| The results sheet of each phase | **a table**, one row per "Write down" item: check number; what is written; unit; the pass mark, if the item has one; a blank for the value; a blank for pass, fail or not done; the name of the zip or recording | existing headings, new form |
| **The summary sheet** | one page for all phases: per phase the date, the commit and tag, the operator and the second person, the configuration in force (the twelve limits, payload, reach, `reserve_stop_connection`, priority), the verdict, when `phase pass N` was typed, what stayed open | new |
| **Questions only this robot can answer** | appendix B of this file as a table with a blank for the answer, each row naming the check that answers it or "no check: write down if seen" | new; replaces the list at the end of Phase 4's results sheet |

The phase headings stay `## Phase N` in order, and the third-level headings a motion phase must
have stay as they are (`tests/unit/test_robot_day_structure.py`). The new parts are second-level
sections that are not phases.

### 13.3 What must be decided or measured before the first day

| # | What | Who | How | Needed before | Recorded |
|---|---|---|---|---|---|
| 1 | Run W2 is accepted on the commit that will be tested | orchestrator | section 11.4 | everything | summary sheet: the tag |
| 2 | **The gripper's mass**: 1.3 kg (`PLAN.md`, decision 25) or 1.2 kg (the maker's manual) | **the owner** | by the manual, or by weighing the gripper with its fingers and cable | **Phase 2**, not Phase 4. The payload is sent with every Enable from Phase 2 on, and the Phase 3 calibration is bound to it (ruling 117(c)): a mass changed in Phase 4, where the runbook asks for it today, makes the 48 jogs of Phase 3 check 22 a calibration of another setup, and they are repeated | summary sheet; Phase 2 Prepare |
| 3 | The tool's reach (`reach_mm`) | the owner, with a ruler | Phase 3 Prepare step 5, as today | Phase 3 check 22 | Phase 3 sheet |
| 4 | **The six joint limits** from DobotStudio Pro: twelve numbers, each read back a second time | the owner | Phase 0 Prepare step 4, and again on the day of Phase 3 (its Prepare step 4 says "today's values") | Phase 3 | Phase 0 sheet; Phase 3 sheet |
| 5 | The controller's version; the Jog and Playback speed settings | the owner | Phase 0 Prepare step 4 | Phase 0 | Phase 0 sheet |
| 6 | **The reserved Stop connection**: `reserve_stop_connection: true` if and only if the Phase 0 preflight reports `multi.dashboard.both_work` (check C10) | the owner sets it; Phase 0 decides it | `config.yaml`; setup guide section 4 step 6 | **Phase 2** (proposed, section 17, C4). Today the runbook sets it in Phase 4 Prepare step 7, so Phases 2 and 3 would test every Stop with one connection and Phase 4 with two | summary sheet |
| 7 | A second person for the checks that need one | the owner | the list at the head of each phase | the day of that phase | summary sheet |
| 8 | The bench PC: a display of at least 1280 by 720 px; a mouse (with a touchscreen a second person is at the E-stop throughout, ruling 136(b)); Windows updates paused for the day (a forced restart is the power-loss case of `PLAN.md` item 21: the arm is left enabled); the laptop not connected to the robot | the owner | by eye | every day | summary sheet |
| 9 | The bench: the arm's whole reach clear; the box, the soft pad and the ruler (ruling 133(c)); the E-stop within reach of the PC | the owner | by eye | Phase 2 | — |
| 10 | The data directory of the bench PC: the phase lock reads "none"; no calibration applied; `joint_limits_deg: null` | the owner | `scripts\phase.bat status`; `scripts\doctor.bat` | Phase 0 | Phase 0 sheet |
| 11 | If probe WP1 or WP2 of section 11.3 was skipped on this PC: its manual form on the simulator | the owner | section 11.3, last paragraph | Phase 2 | summary sheet |

### 13.4 The order of the days

The five phases do not fit one day. Between two phases the results are uploaded and reviewed
before `phase pass N` is typed (each phase's last section says so), so a day also ends where a
review is waited for. The lengths below are estimates; T7.20's walk on the simulator replaces
them with measured times for everything but the arm's own motion.

| Day | Phases | Estimate | The day may end | The next day begins with |
|---|---|---|---|---|
| 1 | Phase 0 (30 min) and Phase 1 (1 h); upload; review; then Phase 2 (2 h to 3 h) if the review came back and a second person is there for check 11 | 4 h to 5 h | after Phase 1, or after Phase 2. The arm reads disabled on the page; the dashboard is closed by its window | — |
| 2 | Phase 3: "Before the first motion", checks 1 to 21, then the characterisation run (check 22, 48 jogs), checks 23 to 25 | 5 h to 6 h | after check 21, or after check 25. Never between the two parts of "Before the first motion", never during check 22 (a restart during it is allowed for, but a night is not) | the limits read again in DobotStudio Pro; the robot switched to TCP/IP mode; **write down whether the robot was still in TCP/IP mode after its power was cycled** (`PLAN.md` open question 1, which no check answers today) |
| 3 | Phase 4: checks 1 to 9 (points and go-to), 10 to 14 (drag mode), 15 to 23 (gripper), 26; 24 and 25 only with the go-ahead | 5 h to 6 h | after check 9, after check 14, or at the end | as day 2; the payload and the reach checked against the summary sheet; the calibration notice read (Phase 4 Prepare step 5) |

Rules for every day's end: the arm is disabled from the dashboard and seen `disabled` before the
dashboard is closed; nothing is left held in the gripper; the diagnostics of the day are saved
and uploaded before anything is switched off.

### 13.5 What T7.10 checks mechanically (`tests/unit/test_runbook_whole.py`)

1. Every check of Phases 2 to 4 whose text names a control or tool that can move something
   (the list of 13.1, matched by the product's own button labels and command names) has a
   "Where everyone is" line in the fixed form, with places from the fixed list.
2. No such line puts a hand "on the arm" in a check that names a jog, a step or a go-to unless
   the same check has a sentence with "comes off" or "takes the hand off" before the motion.
3. Every "Write down" in a check has a row with that check's number in the phase's results
   sheet, and every row names a check that exists.
4. Every row of appendix B is in the questions table of the runbook, with the same check
   numbers; every check number named exists.
5. Every command a phase's "Commands the robot receives" table names is one the product can send
   in that phase (extending `test_guides_phase4.py`'s comparison to Phases 2 and 3), and nothing
   the product can send in that phase is missing.
6. Every command line parses with the tool's own parser; every script named exists with its
   twin; every cross-reference to a check, a Prepare step or a section resolves, in all five
   phases.
7. Every quoted page text exists in the product, in all five phases.
8. The forbidden sentences of the whole document: the software Stop as a safety function; "Stop
   always works"; the arm "held" in drag mode; a hand "between the jaws" or "under" the object or
   the arm except in a sentence that forbids it; "dead-man".
9. The numbers of the "Before the first day" and "order of the days" tables that are product
   constants equal the constants.

T7.10 writes these against the runbook as it is, with a strict expected failure for each rule
the present text does not meet; T7.15 removes each as it meets it.

### 13.6 Additions that need the owner's word

Appendix B flags the questions no check answers. For most the proposal is one more "write down"
in an existing check, which sends nothing new. Two would need a new action at the robot, and are
therefore only proposed:

| # | Question | Proposed check | What is new at the robot |
|---|---|---|---|
| 1 | Does the physical E-stop cut the gripper's power, and does a held object stay held (ruling 131(f))? | Phase 4, optional, after check 22: the soft object held 2 cm above the pad, hands away, the E-stop pressed; then the recovery of Phase 2 check 11 | an E-stop press with the gripper connected |
| 2 | Can the button on the arm turn drag mode on under a latched Stop on an enabled arm (ruling 137(h))? The vendor guide says the buttons do not work in TCP/IP mode | Phase 4, optional, after check 13: Stop latched, the arm enabled, a second person at the E-stop, the button pressed once | a press of the arm's own button |

**Acceptance of T7.15.** (1) Every rule of 13.5 holds and no expected failure remains. (2) The
parts of 13.2 exist. (3) No check's steps, pass marks or commands differ from before except where
this section orders it (the mass and the reserved connection moved to Phase 2's Prepare, once
ruled; the new "write down" lines of appendix B); the report lists every other difference, and
there must be none. (4) The reviewer of R5 finds no blocker (section 15.5). (5) The orchestrator
walks all five phases against the fake robot in a real browser (T7.20) and every step can be
carried out as written.

## 14. T7.14 The three guides read whole

`docs/operator-guide.md` (756 lines), `docs/setup-guide.md` (276) and `docs/troubleshooting.md`
(739) were extended phase by phase. Rulings 125 to 147 changed what the operator sees in many
places after the Phase 4 sections were first written.

### 14.1 What rulings 125 to 147 changed for the operator

T7.14 reads each guide against this table and reports, for every row, the section that says it.

| Ruling | What the operator now sees | Guide section that must say it |
|---|---|---|
| 125(e) | a motion that ended with a fault never reads "Arrived" or "Released" | operator 19, 21; troubleshooting 9 |
| 127(d), 124(b) | a Stop command can wait up to 1.3 s behind a gripper exchange with one connection; the reserved Stop connection removes the wait | operator 10, 23; setup 4 |
| 127(f), 137(i), 143(a) | Clear Stop is refused "stop in progress" while a Stop command is queued or in flight, while drag mode is still on, and until fresh data follows an interrupted command | operator 10; troubleshooting 8 |
| 145(a), 146 | after a `StartDrag()` that was interrupted and not answered, Clear Stop is refused for up to 3.0 s | troubleshooting 10 |
| 127(g), 141(d) | Disable is refused "stop in progress" for up to 1.5 s while the Stop sequence's own disable is outstanding | troubleshooting 8 |
| 141(c), 142(a) | Enable and Power on are refused while a Stop sequence is in progress; at rest under the latch Enable is allowed | operator 9, 10 |
| 129(a) | a command sent while the dashboard is closing is refused | troubleshooting 8 |
| 129(e), 133(b) | a points file written by a newer version: Points and go-to unavailable with their reason; everything else works | troubleshooting 10; setup "Updating" |
| 129(g), 128(b) | point names: 40 characters after trimming; no format characters; names compared without case | operator 20 |
| 130(b), 134(f) | Enable and Power on answer "busy" while the gripper is connecting | troubleshooting 10 |
| 130(e), 136(f) | "The gripper refused the move to {n} per mille. Look at the jaws before you press again." | troubleshooting 10 |
| 131(b), 132(b), 136(e) | "Drag mode: unknown (no fresh data)."; the alert when drag mode is on in another state | operator 22 |
| 131(c), 133(a) | the window: at least 1280 by 720 px; the list of points scrolls | setup 8; operator 4 |
| 134(b) | drag mode that comes on under a latched Stop: the dashboard tries three times, then names the E-stop | operator 22; troubleshooting 10 |
| 136(c), 138(a) | the press that brings the browser window to the front commands nothing; Stop, Disable and Cancel are exempt | operator 4 or 15 |
| 136(d), 138(c) | a dialog whose action is no longer possible stays, with its confirm button disabled and the reason | operator 9, 20, 22, 23 |
| 136(a), 131(a) | the hands rule in every sentence about drag mode and the gripper | operator 22, 23 |
| 147 | `suspend_server`'s words at Ctrl+C | troubleshooting 9 |
| section 12.1 | preflight refuses while the dashboard runs (exit 5) | troubleshooting 7; setup 7 |

### 14.2 What T7.10 checks mechanically (`tests/unit/test_guides_whole.py`)

`tests/unit/test_guides_phase4.py` already does this for the Phase 4 sections. The new file does
it for the whole of the three guides. The product's side of every comparison is read from the
product, never typed into the test.

| # | Rule | The product's side |
|---|---|---|
| 1 | every code, cause, reason and notice has a row in `troubleshooting.md`: the code in backticks, or the page's words for it quoted | the keys of every `*_WORDS` table and of `codeWords` in `frontend/src`; `ErrorCode`; the Stop causes; the motion faults; the end reasons; the void reasons; the link reasons of `core.md` 4.2; every notice code the backend publishes (collected from the source) |
| 2 | every state the top bar can show is explained in the operator guide or in troubleshooting section 2 | the state names of the state machine |
| 3 | every tool's every exit code and refusal has a row | each tool's exit-code table and message constants |
| 4 | every quoted page label or message exists in the product | `frontend/src` (with the allowances of `test_guides_phase4.py` and no others) |
| 5 | every number with a unit is either equal to a named product constant or on a short list of prose numbers, each with its reason | the constants (4.0 s, 10 min, 1.3 s, 30 s, 60 s, 18 deg/s, 250 mm/s, 3 deg, 1280 px, 25 %, 5.0 s and the rest) |
| 6 | every configuration key the guides name exists, and every key of `config.example.yaml` is described in setup guide section 4 | the configuration model |
| 7 | every command line parses with the tool's own parser; every script named exists with its twin; every cross-reference resolves | the tools' parsers; `scripts/` |
| 8 | the forbidden sentences of 13.5 rule 8, over the three guides and over every word table of the page | — |
| 9 | none of the stale phrases below occurs | — |

Stale phrases, each with the ruling that made it false: a dialog that "closes by itself" (136(d));
"the jaws were not moved" (136(f)); flipping `open_at_1000` as a remedy (131(e)); "Stop always
works" (131(e)); a Stop delay of "1.1 s" (124(b): 1.3 s); the gripper "reconnects" or its master
is "re-created" by the dashboard (117(a)); "hand-over" of a Stop command between connections
(127(a)); the arm "held" in drag mode (131(e)); CI as the gate (70).

**Acceptance of T7.14.** (1) Every rule of 14.2 holds and no expected failure remains. (2) The
report has the table of 14.1 with the section and line for each row. (3) Each guide was read
whole once against the product running with `--sim`; the report lists what was found beyond the
rules. (4) The reviewer of R5 finds no blocker.

## 15. T7.18 The final review

### 15.1 What Phase 4's reviews taught

Three reviews of Phase 4 each found a blocker. The last one found a hang by a method the earlier
ones had not used: it wrote the machine down as a table (every field, who sets it, who ends it,
what ends each refusal) and ran randomised sequences against the invariants; the hang came from
walking the table, not from the sequences (ruling 141). The findings that reading alone produced
were mostly in the documents. So in M7 every review delivers a table, and the kind of table is
fixed below.

### 15.2 What every reviewer delivers

1. **The table** of its part, complete, in a form the architect can put into the specification.
2. **Findings**, each with a severity (blocker, major, minor) and evidence: a measurement on the
   fake robot, a sequence that fails, or the lines of the document. A finding without evidence
   is a question.
3. **What it tried and failed to break**, so that the next reader does not repeat it.
4. **Items "to check"**: allowed in the report, but each is ruled before the milestone closes
   (section 2).
5. **Questions only the robot can answer**, for appendix B.

The reviewer changes nothing. Opus reviews. R1 and R2 cover code that Opus wrote; `PLAN.md`
section 11 asks for another model where it can be had. For those two a second pass by Sonnet
checks one thing only: that every row of the reviewer's table cites a line of code and that the
line says what the row says (section 17, D5).

### 15.3 R1: the Stop path as one machine, all phases (T7.18a)

Scope: everything that sets, advances, holds or clears a Stop latch on a robot, in one table:
the operator's Stop and Clear Stop (Phase 2); a pending operation at the latch (rulings 1, 2, 11,
13, 17); the reserved connection and the one Stop queue (rulings 3, 8, 19, 85, 86, 127); the idle
timer and the exit path; every motion fault and the fence (Phase 3: rulings 73 to 78, 83, 84,
89, 114); `halt_failed` at Take Over and at shutdown; the watch from outside (114(e)); drag mode
under the latch and the restarts (130(f), 134(b), 135, 137, 141 to 146); the gripper's jobs at
a latch (123, 130, 134); two robots (section 9.3). The table of ruling 141 covered Phase 4's
additions; this one covers the whole.

Method: (a) the table: every field of the Stop machine (latch number, cause, phase of the
sequence, the owed reset, the outstanding-`DisableRobot()` record, the restart count, the fence,
the claims, the hold after an interrupted command, the drag flags, the stopping flag), and for
each: every place that sets it, every place that ends it, every reader; and for each refusal of
Clear Stop, Disable and Enable: what ends it, and the longest it can last. (b) S2 as extended
(section 8.3), with the reviewer's own invariants added. (c) Every row of the lateness table of
`motion.md` 12 measured again on the fake robot with one and with two connections.

Delivers also: for every refusal, the proof that it ends; and a sample of 20 tests T7.13 moved
(section 6.5, part 4).

### 15.4 R2 to R5

| Review | Scope | The table | Method beyond reading |
|---|---|---|---|
| R2 motion loop and guard (T7.18b) | `backend/control/`, `backend/safety/`, the motion sink, admission in the core, the calibration loader | one tick as rows: each step, what it reads, what can raise there, what is sent; and the invariants I1 to I12 of `motion.md` 19, each with the code that keeps it and the test that would fail without it | twenty single-line changes of the reviewer's choice in those modules (a sign, a `>=`, an index, a constant), each run through `tests.gate.breaks`: every one must be caught; one that is not is a finding and a new catalogue entry. The property tests' generators read for whether they can produce the case of ruling 113 |
| R3 the API's authorisation (T7.18c) | every REST route and every WebSocket message type, including the simulator routes and the static files | one row per route and message: the origin, host and token checks; the robot id; the control lock, and its second check after the body (129(c)); the phase capability; the confirmation token; the state guard; the Stop latch; the shutting-down flag; strict parsing; and the answer when each fails | the rows that can be derived are derived by a test that walks the application's routes (T7.16 writes it from the reviewer's table). The rest tried by hand against `--sim` from a page of another origin: no token, a wrong host, a socket from another origin, a confirmation used twice, a token of one robot on the other, a client without the lock, a fake robot passed as a real one with each phase mark |
| R4 the page (T7.18d) | every control | the table of `ui.md` section 5 (T7.1) is the checklist: per control, when it is enabled, what it sends, pointer-only, the focus rule, its keys, what a refusal shows, what stale data does | walked in a real browser at 1280 by 720 and 1920 by 1080, with one and with two robots, every row; then each state of the top bar entered through the Simulator panel and every control tried in it |
| R5 the documents (T7.18e) | the three guides, the runbook, `docs/development.md` | per check of the runbook: where both hands and the second person are at every step where anything can move (rulings 131(a), 136(a)); per promise a document makes about Stop: whether the product keeps it in every state | read as the person at the bench with one mouse and one E-stop. Every sentence that says "always", "never", "at once" or "cannot" checked against the specification |

### 15.5 The exit condition of the review

The review is done when all of these hold on one commit:

1. R1, R2 and R3 each report **no blocker and no major finding**, and R4 and R5 each report no
   blocker, in a round made **after the last change** to the files in that review's scope. A
   change to those files after a round is reviewed again: the changed functions and everything
   in the reviewer's table that reads or sets what they touch.
2. Every finding of every round is ruled; every ruled correction is built and has a test; every
   minor finding is fixed or dropped with its reason in a ruling.
3. No "to check" item is open.
4. S2 on that commit: no violation.

If a third round of one review still finds a blocker, the orchestrator stops and tells the owner
before a fourth: three rounds without convergence say the part needs redesign, not review.

## 16. Definition of done

Milestone 7 is **built** when, on one commit of `main`:

1. every package's acceptance criteria are met and each has a test or a recorded result;
2. the gate is green three times in a row: `python scripts/run_tests.py` with the serial pass at
   most 12 minutes (or the figure ruled under 6.1), the frontend checks, the browser suite, with
   one and with two fake robots;
3. `python -m tests.gate.breaks` reports `caught` for every runnable entry;
4. S1 to S4 are `PASS` and count for this commit by rule 8.7;
5. the review's exit condition (15.5) holds;
6. the orchestrator has walked all five phases of the runbook against the fake robot in a real
   browser, with the Simulator panel for the hand, the object and the faults (M5 10.4 and M6 13.4
   asked for such walks; no ruling records them done), and has written the time each phase took
   into the table of 13.4;
7. appendix A has no row whose disposition is a package of M7 that is not done.

Milestone 7 is **closed**, and the software is ready for the first robot day, when also:

8. run W2 is accepted (section 11.4), and `phase-3` and `phase-4` are tagged;
9. the owner has settled the items of section 17 marked "before the first day".

## 17. For the orchestrator and the owner

### Contradictions found, and which side is proposed to stand

| # | The two sides | Proposed |
|---|---|---|
| C1 | `PLAN.md` section 4 ("CI: GitHub Actions runs … after every push"), item 47 ("two simulated robots in CI … on every push") and section 11 ("a phase is ready for the robot only when … CI is green on Windows and Linux") against ruling 70 (CI runs only by hand; the gate is local; Windows is verified on the bench PC) | ruling 70 stands. `PLAN.md` is the orchestrator's: the three sentences are changed to say "the local gate" and "`scripts\test.bat` on the bench PC" |
| C2 | Ruling 25 (below 1280 px is a known limit), ruling 128(d) (open: is the page usable below 1280 px) and ruling 131(c) (the page needs 1280 px) | 131(c) stands; 128(d) is closed by section 12.3 |
| C3 | Ruling 142(b) (the recording figures' refresh every 0.25 s goes on the M7 list of conventions to sweep) against ruling 145(b) (eight timed waits remain, "none pacing periodic work") | 142(b) stands for that one wait: a refresh every 0.25 s is periodic work by its own description. T7.4 examines all eight; T7.12 changes that one to a sleep to an absolute deadline in short slices, as the reserved worker's waits were changed, unless the examination shows its timeout only bounds how late a stop is seen |
| C4 | `PLAN.md` item 3 (a Stop connection is reserved if Phase 0 shows a second connection is accepted) against the runbook, which sets `reserve_stop_connection` only in Phase 4 Prepare step 7 | the setting is made in Phase 2's Prepare, right after Phase 0 decides it, so that every Stop check of Phases 2 and 3 tests the configuration the robot will keep (section 13.3, row 6) |
| C5 | Ruling 137(h) says "nine questions" and lists six clauses, which split into eight questions | appendix B has the eight in rows B36 and B38 to B43; T7.15 asks the orchestrator for the reviewer's report in case a ninth exists |
| C6 | The task table of BOARD.md shows F2 "in progress" and F3 "todo"; commit 8b74381 is "F3 review-gap tests", and the M1 row says its findings are closed | the rows are stale; the orchestrator closes them or names what is open |

### Decisions made in this file that the orchestrator may reverse

| # | Decision | Where |
|---|---|---|
| D1 | The serial pass must reach 12 minutes; 9 is the aim | 6.1 |
| D2 | The numbers of the S1 criteria (2.0 MB per hour, 20 MB, 61 MB, 45 ms and the rest) | 8.2 |
| D3 | The server samples its own process into the diagnostics file (a small product addition) | 12.2 |
| D4 | A fault latch belongs to its robot: one robot's fault does not stop the other. Only the operator's Stop stops every robot. To be looked at again when a second arm shares a workspace with the first | 9.3 row 3 |
| D5 | R1 and R2: Opus, with a second pass by Sonnet limited to the table's citations | 15.2 |
| D6 | `data/diagnostics/` and `data/selftest/` get no retention rule in M7; S1 reports their growth and the operator guide says they may be deleted while the dashboard is closed | 8.2 row 24 |
| D7 | The runbook is given to Opus | 13.1 |

### What the owner must decide or do

| # | What | When |
|---|---|---|
| O1 | Run W1 and run W2 on the bench PC and upload the files (two commands and one upload each) | W1 after wave A; W2 at the end. **M7 cannot close without W2** |
| O2 | Leave the development machine alone for the 8 hours of S1 (one night) | wave C |
| O3 | Whether one manual CI run on Windows may be used if the bench PC is not available | only if needed |
| O4 | The gripper's mass, 1.3 kg or 1.2 kg | before the first day; before Phase 2 |
| O5 | Whether the two optional checks of 13.6 are added to Phase 4 | before the first day |
| O6 | A second person, and three days | before the first day |
| O7 | Whether the page below 1280 px is "not supported, with a notice" (12.3) | wave B |

## 18. What is out of M7

| Out | Why |
|---|---|
| Cameras, demonstration recording, policy execution, sequences, the workspace box, the client SDK | `PLAN.md` section 6, "later"; not designed |
| A real second arm | `PLAN.md` decision 35: later. M7 proves two fake robots |
| The straight-line fallback through queue moves | `PLAN.md` decision 39: not built unless the Phase 0 probe fails on the robot |
| Pairing `ServoJ` replies by their echo (F18) | waits for Phase 3 on the robot to show whether this controller answers `ServoJ` at all |
| One retry of the gripper's first read (F19) | waits for Phase 4 check 15 on the robot; "not before" (the follow-up's own words) |
| A dead band in the stall monitor (F20) | waits for the joint noise measured on the robot |
| Any change of a *provisional* number of `motion.md`, `gripper.md`, `session.md` or `core.md` 13.3 | each is settled by a robot check or by run W2; changing one before is guessing |
| Another orientation verifier if the quaternion is not populated | waits for Phase 0 check C13 |
| Real captures as test fixtures (`PLAN.md` item 40) | need the Phase 0 diagnostics file; `tests/integration/test_real_captures.py` skips until then |
| Guided recovery from a joint-limit alarm (`PLAN.md` open question 3) | to be looked at again only if limit alarms turn out to be common |
| Cartesian steps made hold-to-run; Cartesian hold-to-move (`PLAN.md` section 10, the two consequences the user did not rule on) | the owner's, not raised by any finding |
| The unit of joint current (ruling 24) | no check can establish it; it stays "the controller's raw value" |
| A shorter reply timeout for the Stop commands (ruling 127(e)) | "to be decided again when the robot test has measured the answer times" |
| Moving the core into its own process (`PLAN.md` item 15) | only if the timing gate fails on the PC |
| New features of any kind | this milestone hardens |

## Appendix A. Everything the rulings deferred

Every follow-up F1 to F20, and every ruling, task file and section of `PLAN.md` that defers
something to M7, to "hardening", to "later" or to "after the robot test", or that records a known
limit or an open question. "Robot" means the item waits for a robot day; the row of appendix B
that answers it is named. 66 rows.

| # | Source | What was deferred, left open or recorded | Where it goes |
|---:|---|---|---|
| A1 | F1 | preflight refuses to run while the server holds the robot lock | **T7.5** (section 12.1) |
| A2 | F2 | the M1 review's fixes in the product; the board says "in progress" | orchestrator (C6): close the row or name what is open; anything open goes to T7.12 |
| A3 | F3 | the M1 review's test gaps; the board says "todo"; commit 8b74381 is "F3 review-gap tests" | orchestrator (C6) |
| A4 | F4, F5 | the idle notice on success; the base window kept after a late reader | closed (ruling 66) |
| A5 | F6, F16 | the speed comparison as a tested tool | closed (rulings 107 to 111, 116(c)) |
| A6 | F7, ruling 46 | `fake-robot.md` lists every control, fault and snapshot field | looks done; **T7.10** checks it mechanically, **T7.2** corrects (section 4.2) |
| A7 | F8 to F15 | calibration reasons, the heartbeat timeout in the welcome, fault wording, per-joint speeds, calibration source, records on disk, the stale-feedback numbers, the lingering mode | closed (rulings 69, 71, 93; commits ff2f6de, 1e61c43) |
| A8 | F17, rulings 110(c), 117(e) | a page specification `ui.md`; the Points and Gripper panels move into it | **T7.1** (section 3) |
| A9 | F18, ruling 114(f) | pair `ServoJ` replies by their echo | out: Robot, B32 |
| A10 | F19 | one retry of the gripper's first read | out: Robot, B45 |
| A11 | F20, ruling 130(g) | a dead band in the stall monitor, from the real joint noise | out: Robot, B46 |
| A12 | rulings on M4-M6 | `reach_mm` 200 and the acceleration and threshold defaults are provisional | out: Robot, B27 |
| A13 | rulings on M4-M6 | another orientation verifier if the quaternion is not populated | out: Robot, B21 |
| A14 | rulings on M4 packages (T4.9) | known limit: Windows may not deliver log-off and shutdown events; the operator guide must say to disable first | **T7.10** (section 14.2 rule 1 has its row), **T7.14**; Robot, B59 |
| A15 | ruling 24 | the unit of joint current | out: no check can establish it (B26) |
| A16 | rulings 25, 128(d), 131(c) | the page in a window below 1280 px | **T7.1** (`ui.md` section 2), **T7.12** (section 12.3); owner O7; contradiction C2 |
| A17 | ruling 47 | everything the fake robot's `ServoJ` follower assumes about the real controller | out: Robot, B28 |
| A18 | ruling 70 | CI is manual; `PLAN.md` still says CI is the gate in three places | orchestrator (C1) |
| A19 | ruling 72 | checks an operator working alone may mark "not done" | **T7.15**: the list of checks that need a second person at the head of each phase (13.2) |
| A20 | ruling 79 | the 30 s jog of T5.10 criterion 13 is tested for 10 s | **T7.8**: S1 step 1 holds one jog 40 s in every cycle |
| A21 | ruling 82 | an intermittent failure is not called load without a measurement | section 2; **T7.2** (`testing.md` section 5); **T7.6** (11.2 rows 2 and 4) |
| A22 | ruling 87; `PLAN.md` open question 7 | known limit: the order of `ServoJ` and `ResetRobot()` on the wire | out: Robot, B19 |
| A23 | rulings 112(d), 139 | tests that reach inside the core: an allowance for named tests only | **T7.4** (11.1 row 17 pins the list) |
| A24 | ruling 113 | hypothesis examples differ from run to run | **T7.2** (`testing.md` section 6); **T7.8** and **T7.17** (S4) |
| A25 | ruling 115(c) | `check_speeds`' difference limit, "to be revisited with the first real recordings" | out: Robot, B31 |
| A26 | ruling 117(e) | the gripper's mass, 1.3 kg or 1.2 kg | **owner** (O4); **T7.15** moves the decision before Phase 2 (13.3 row 2) |
| A27 | ruling 117(e) | whether a Modbus master survives the connection that made it (tagged *assumed*) | out: Robot, B54 |
| A28 | rulings 118(a), 118(c), 119, 125, 127, 134, 137, 141 to 147 | changes the rulings order in the architecture documents | **T7.2** (section 4.2) |
| A29 | rulings 120(a), 120(e) | what the real gripper reads at power-up and does with writes the dashboard never makes | out: Robot, B44, B53 |
| A30 | ruling 123, "accepted as built" | a home that ends `not_started` although the gripper may have homed; one redundant close | **T7.14**: troubleshooting says to press Home again |
| A31 | rulings 124(b), 126(c), 127(d) | the reserved Stop connection is recommended where a gripper or drag mode is used | **T7.14** (14.1); **T7.15** (13.3 row 6); contradiction C4 |
| A32 | ruling 126(c) | whether `DisableRobot()` ends drag mode on the real controller | out: Robot, B49 (no check) |
| A33 | rulings 127(c), 127(e) | `STOP_ORDER_WAIT_S` and the Stop commands' reply timeout of 2.0 s, "to be decided again" | out: Robot, B33 |
| A34 | ruling 127(i) | known limits: a connection that stays open and answers nothing; the order of writes on two connections | recorded in `motion.md` 12; read again by **T7.18a** |
| A35 | ruling 128(d) | a tab that showed "Controlled by tab-…" and never held control | **T7.11** (section 12.4) |
| A36 | rulings 128(e), 148 | the serial pass: 19, then 27 minutes | **T7.3**, **T7.13** (sections 5, 6) |
| A37 | ruling 130(g) | whether `drag_status` reads 0 for a single packet in drag mode | out: Robot, B47 |
| A38 | ruling 131(f) | the robot's questions go into the runbook and its results sheet | **T7.15** (13.2; appendix B) |
| A39 | ruling 137(g) | two test gaps and the reviewer's list for two test files; no later ruling says they were closed | **T7.3**: the two one-line breaks are catalogue entries that must be `caught` (section 5, criterion 2); a `missed` one goes to **T7.16** |
| A40 | ruling 137(h) | "nine" questions for the runbook; the runbook does not have them | **T7.15**; B38 to B43; contradiction C5 |
| A41 | ruling 138(a) | whether Chrome on the bench PC passes the window-activating click to the page | out: Robot, B52 |
| A42 | ruling 139 | a deliberate break that no test can catch, because the clause is redundant | **T7.3**: an entry with status `redundant` |
| A43 | rulings 141(f), 145(b) | the long randomised Stop run is opt-in | **T7.8**, **T7.17** (S2) |
| A44 | rulings 142(b), 145(b) | the conventions sweep; the timed waits left in the core | **T7.4** (11.1 row 2), **T7.12**; contradiction C3 |
| A45 | rulings 141(b), 143(a) | whether the drag flag can read 1 on a disabled arm; whether it shows in the first packet after `StartDrag()` is answered | out: Robot, B43, B51 |
| A46 | ruling 148 | an agent never links a dependency folder into its worktree | section 2; **T7.4** (11.1 row 11 fails a tracked link) |
| A47 | M6 section 18, decision 2 | no Modbus exchange during a stream, "to be revisited" with the real exchange times | out: Robot, B55, B57 |
| A48 | M6 section 17, last paragraph | not provoked at the robot: `ResetRobot()` and `DisableRobot()` on an arm in drag mode; an alarm in drag mode; the reserved connection during a Modbus exchange | out: by decision no check provokes them (B56) |
| A49 | M5 section 10.4, M6 section 13.4 | the checklist walked against the fake robot in a real browser; no ruling records a walk | **T7.20** (section 16, item 6) |
| A50 | M6 section 16; rulings 70, 148 | `scripts\test.bat` on the bench PC; the tags `phase-3` and `phase-4` | **T7.21** (section 11.4); owner O1 |
| A51 | M2 section 10 | a `slow` test of ten minutes on two fake robots: no thread or handle growth, memory growth under 20 MB. Not found under that description; `test_core_monitor.py` counts threads and descriptors over a shorter run | **T7.8** says what exists; S1 covers it |
| A52 | M5 browser test E40 | ten minutes of jogging in the browser; exists, is not part of the normal run, and no ruling records a run since Phase 4 | **T7.17** runs it once with S1 |
| A53 | `PLAN.md` item 42 | a multi-hour soak test | **T7.8**, **T7.17** (section 8) |
| A54 | `PLAN.md` item 47, decision 35 | two simulated robots, proven and not assumed | **T7.7** (section 9) |
| A55 | `PLAN.md` item 40 | real captures as fixtures | out: needs the Phase 0 diagnostics file |
| A56 | `PLAN.md` open questions 1, 2, 5, 6 | TCP/IP mode after a controller restart; the gripper's centre of mass; `InverseSolution` on an impossible pose; `ResetRobot()` | out: Robot, B16, B14, B17, B18 |
| A57 | `PLAN.md` open question 3 | guided recovery from a joint-limit alarm | out (section 18) |
| A58 | `PLAN.md` section 10, last paragraphs | steps complete on one click; Cartesian hold-to-move | out: the owner's (section 18) |
| A59 | `PLAN.md` item 15; `core.md` 13.3 | the timing self-test's limits are provisional until the first run on the bench PC; the remedies if it fails | **T7.9** (probe WP5), **T7.21**; the remedies stay out until a failure is seen |
| A60 | `session.md` 5 to 7 | provisional: 5.0 s lock keep, 150 ms start age, 30 s and 60 s lifetimes, 0.5 and 0.1 deg tolerances | out: judged from the diagnostics of Phases 2 and 3 |
| A61 | `motion.md` 2, `gripper.md` 2 | every *provisional* threshold and time limit | out: Robot, B27, B33, B55 |
| A62 | architecture `README.md` | no document for the test strategy | **T7.2** (section 4.1) |
| A63 | BOARD.md, task T3.0 | "done when CI is green" | orchestrator, with C1 |
| A64 | `PLAN.md` item 21 | known limit: a hard crash or power loss leaves the robot enabled | recorded; **T7.15** (13.3 row 8: Windows updates paused); **T7.18e** reads what the guides say |
| A65 | rulings 72, 106 | thresholds chosen where the specification gives none ("the reviewer checks them") | **T7.18e** reads every pass mark of the runbook against its source |
| A66 | `data/diagnostics/`, `data/selftest/` (found while writing this file) | no retention rule is specified for either | **T7.8** reports their growth (8.2 row 24); decision D6 |

**Rows the architect was unsure where to put:** A2 and A3 (the board's status may simply be
stale); A39 (the gaps may have been closed inside T6.28's tests without a ruling saying so: the
catalogue will show); A51 (the test may exist under another name); A60 (nothing in M7 can judge
these numbers, and no robot check names them either: they are read from diagnostics if someone
looks); A66 (a new observation, not a deferral).

## Appendix B. Every question only the robot can answer

From `PLAN.md` (the *reported* tags and the open questions), the rulings, M6 sections 17 and
19.9, the reviews and the follow-ups. "P3.17" is check 17 of Phase 3 in `docs/robot-day.md` as
it stands; "C10" is a check of the preflight tool; "RC" is the `reset_check` section "Before the
first motion" of Phase 3. T7.15 copies this table into the runbook (section 13.2) and T7.10
checks that the two agree. 59 rows. The fourth column says **no check** or **partly** where
today's runbook does not answer the question: 22 rows.

| # | Question | Source | Answered by | If no check answers it |
|---:|---|---|---|---|
| B1 | The controller's version (reported: 3.5.8, protocol V3) | `PLAN.md` 2 | Phase 0 Prepare step 4; C15 | — |
| B2 | Out of TCP/IP mode: does the controller close the connection or answer `-2,{not tcp mode…}` | `PLAN.md` 3 | P1.3 shows the banner | **partly**: add to P1.3's sheet which of the two the Log showed |
| B3 | Does DobotStudio Pro hold a feedback connection, and do two readers cause resets | `PLAN.md` 2 | C11 | — |
| B4 | Does `DisableRobot()` drop the dashboard connection without a reply | `PLAN.md` 3; M6 19.9 (3) | P2.8; P4.20, P4.21 | — |
| B5 | Does this controller answer `ServoJ` | `PLAN.md` 3; ruling 47 | P3.24 (`servoj_replies`) | — |
| B6 | Are `t` 0.10, lookahead 50, gain 500 at 30 ms smooth on this arm | `PLAN.md` 3 | P3.5, P3.6, P3.15, P3.22 | — |
| B7 | Does the arm ring when a stream ends abruptly | `PLAN.md` 3 | P3.6, P3.16, P3.17 | — |
| B8 | Does the arm coast on release | `PLAN.md` 3 | P3.6, P3.8 | — |
| B9 | Is motion ignored unless the queue is running, and does `Continue()` restart it | `PLAN.md` 3 | the queue flag in the diagnostics of P2.2 and P2.4 | **partly**: no check stops the queue on purpose, and the gate refuses motion either way; add to P2.3's sheet whether `Continue()` appeared in the Log at Enable |
| B10 | The controller's own joint limits (reported: J4 at +178.42 deg) | `PLAN.md` 3; decision 12 | before the first day (13.3 row 4); P3.14 | — |
| B11 | Does a joint-limit alarm come back at every Enable until the joint is moved | `PLAN.md` 3 | — | **no check**, by design: the dashboard stops 3 deg inside the limits. Write down if it is ever seen |
| B12 | The status bytes at offsets 1025 to 1030, disabled against enabled | `PLAN.md` 3 | C07; P2.2 against P2.4 | — |
| B13 | Is 1000 the open end of the gripper | `PLAN.md` 3 | P4.17, P4.18 | — |
| B14 | The payload's mass and centre of mass (drift in drag mode) | `PLAN.md` open question 2; decision 25 | before the first day (13.3 row 2); P4.11 | — |
| B15 | How far the arm drops at Disable (verified once: 4.2 mm, "worth watching") | `PLAN.md` 3 | P2.8 | **partly**: add to P2.8's sheet the tool's Z before and after |
| B16 | Does TCP/IP mode survive a restart of the controller | `PLAN.md` open question 1 | — | **no check**: add the line at the start of day 2 (13.4) |
| B17 | `InverseSolution` for an impossible pose: an error or an alarm | `PLAN.md` open question 5 | P3.25 | — |
| B18 | What `ResetRobot()` does at rest (disabled, then enabled) and during a stream | `PLAN.md` open question 6; rulings 74, 80 | RC parts A and B; P3.17 | — |
| B19 | Does a target survive the reset (the order on the wire) | `PLAN.md` open question 7; ruling 87 | P3.17 (J6 before, after 1, after 2) | — |
| B20 | Is a second dashboard connection accepted | `PLAN.md` item 3 | C10 | — |
| B21 | Is the feedback's quaternion populated; does it verify the orientation convention | rulings on M4-M6; M6 17 (13) | C13; P3.19; P4.8 | — |
| B22 | The flange's RS485 settings | `PLAN.md` 6 | C14 | — |
| B23 | Do the kinematics commands agree with the feedback within 0.05 mm and 0.01 deg, median under 10 ms | `PLAN.md` 6; decision 32 | C12 | — |
| B24 | The feedback: rate, packet size, test value, robot type | `PLAN.md` 6 | C05, C06; P1.5 | — |
| B25 | Do the reported joint speeds agree with the measured motion; by how much do they trail | rulings 4, 10, 109 | P2.10; P3.3, P3.7 | — |
| B26 | The unit of joint current | ruling 24 | — | **no check** and none proposed: it stays "raw value" |
| B27 | The following lag, the stop distance, the settle time: the calibration | `PLAN.md` item 10; rulings on M4-M6 | P3.22, P3.23 | — |
| B28 | What the controller does when `ServoJ` stops arriving; its own overspeed and limit alarms and their numbers | ruling 47 | P3.16, P3.17 for the first | **partly**: no check provokes the controller's own alarms, by design |
| B29 | The time from release to "Ready." for each joint | ruling 102(d) | P3.8 | — |
| B30 | The E-stop during a jog: the latch, the reset, nothing moving at release | ruling 102(b) | P3.18 | — |
| B31 | Is `check_speeds`' difference limit right for a real controller | ruling 115(c) | the outputs of P3.3 and P3.7, read by the review of Phase 3 | — |
| B32 | Late `ServoJ` replies: do they occur (decides F18) | ruling 114(f) | P3.24 (`motion_port.late_replies`) | — |
| B33 | How long `StopDrag()`, `ResetRobot()` and `DisableRobot()` take to be answered | M6 19.9 (1); ruling 127(e) | P4.13, P4.20, P4.21; RC | — |
| B34 | Can the controller stay silent on one command and answer the next, on the same and on a second connection | M6 19.9 (2) | — | **no check**; it would show as an outcome `timeout` beside a later `reply` in P4.13 or P4.20: add that to their sheets |
| B35 | How long after `DisableRobot()` `enable_status` reads 0 | M6 19.9 (3) | P2.8; P4.20 | — |
| B36 | What the controller answers to `ResetRobot()` on a disabled arm; to `StopDrag()` on a disabled arm; to a second `DisableRobot()`; does any raise an alarm | M6 19.9 (4) | RC part A for the first | **partly**: no check for the other two; the dashboard never sends them in those states |
| B37 | How long a new dashboard connection takes until `RobotMode()` is answered | M6 19.9 (5) | the reconnects of P1.3 and P1.4 | **partly**: add to P1.4's sheet the reconnect time from the diagnostics |
| B38 | Can `StopDrag()` go unanswered while drag mode ends anyway | ruling 137(h) | the outcome field of P4.13 | **partly**: seen only if it happens |
| B39 | Can the arm's own button turn drag mode on under a latched Stop on an enabled arm | ruling 137(h) | — | **no check**; proposed in 13.6 (2), owner O5 |
| B40 | Does `DisableRobot()` close every dashboard connection or only its own | ruling 137(h) | — | **no check** writes it down: add to P4.20's sheet the count of dashboard connections before and after Disable |
| B41 | What `StopDrag()` answers on an arm that is not in drag mode, and whether it raises an alarm | ruling 137(h) | — | **no check**: the dashboard sends `StopDrag()` only when the drag flag is on |
| B42 | How long `EnableRobot()` takes to confirm | ruling 137(h) | the operation's times in the diagnostics of P2.3 | **partly**: add the figure to P2.3's sheet |
| B43 | Can `drag_status` read 1 with `enable_status` 0 | rulings 137(h), 141(b) | — | **no check**: Disable is refused in drag mode; write down if a recording ever shows it |
| B44 | The gripper's values at power-up: registers 257, 259, 514 | rulings 120(a), 131(f) | P4.15 | — |
| B45 | The Log lines of a failed first exchange after `ModbusCreate` (decides F19) | F19 | P4.15 | — |
| B46 | The joint readings' noise at rest, per packet (decides F20) | ruling 130(g) | P4.10; the still parts of the recording of P3.3 | — |
| B47 | Does `drag_status` read 0 for a single packet in drag mode | ruling 130(g) | P4.10 | — |
| B48 | Does the E-stop cut the gripper's power; does a held object stay held | ruling 131(f) | — | **no check**; proposed in 13.6 (1), owner O5 |
| B49 | Does `DisableRobot()` end drag mode | rulings 126(c), 131(f) | — | **no check**: Disable is refused in drag mode and no check sends it then |
| B50 | Does `StartDrag()` need an enabled arm | ruling 131(f); M6 17 (9) | — | **no check**: the dashboard sends it only to an enabled arm |
| B51 | Does the drag flag show in the first packet after `StartDrag()` is answered, or later (decides `EFFECT_ALLOWANCE_MS`, `core.md` 4.3; the same for `StopDrag()`) | rulings 143(a) and 181 | the recording and the diagnostics of P4.10 | **partly**: add to P4.10's sheet the time from the reply to the first row with `drag_status` 1 |
| B52 | Does Chrome on the bench PC pass the click that activates the window to the page | ruling 138(a) | P3.9; P4.7 | — |
| B53 | What the real gripper does with a write of several registers, and at addresses the dashboard never uses | ruling 120(e) | — | **no check**, by design: the dashboard never does either |
| B54 | Do a Modbus master, the gripper's initialisation and its grip survive a reconnect, Disable, the exit and a restart | ruling 117(e); M6 17 (1), (4) | P4.15, P4.20, P4.21 | — |
| B55 | The gripper's times: an exchange; register 256 during homing; how long a home takes | M6 17 (2), (5) | P4.15, P4.17 | — |
| B56 | `ResetRobot()` and `DisableRobot()` on an arm in drag mode; an alarm in drag mode; the reserved connection during a Modbus exchange | M6 17, last paragraph | — | **no check**, by decision: not provoked at the robot |
| B57 | What the controller answers, and when, if the gripper does not respond | M6 17 (3); M6 decision 2 | P4.25 (optional) | — |
| B58 | What the feedback reports in drag mode; whether the arm jumps at either toggle; what it does with no server | M6 17 (8), (9), (11) | P4.10, P4.24 | — |
| B59 | Does Windows deliver log-off and shutdown to the server in time to disable the arm | rulings on M4 packages (T4.9) | P2.17 | — |

**The 22 rows, by what they need.**

| Kind | Rows | What T7.15 does |
|---|---|---|
| **No check at all** (12) | B11, B16, B26, B34, B39, B40, B41, B43, B48, B49, B50, B53 | see the next three lines |
| of these: one more line on an existing sheet, nothing new sent | B16, B34, B40 | adds the line |
| of these: a new action at the robot, which needs the owner's word | B39, B48 | nothing until O5 is answered (section 13.6) |
| of these: stay unanswered, because the dashboard never puts the robot in that situation and the product's rules hold either way | B11, B26, B41, B43, B49, B50, B53 | lists them as "write down if seen" |
| **Not provoked, by decision** (1) | B56 | lists it as such |
| **Answered in part** (9) | B2, B9, B15, B28, B36, B37, B38, B42, B51 | adds one line to the sheet named, except B28, B36 and B38, which stay partial |
