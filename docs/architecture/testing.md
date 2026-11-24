# Test strategy

How the product is tested, where each kind of test runs, and what a green result means. Until
Milestone 7 these rules lived in the task files, in `docs/development.md` and in the rulings of
`docs/tasks/BOARD.md`; this document states them once. **It decides nothing new**: every rule
names the ruling or the task-file section it comes from, and where a number is given it is that
source's number. The numbers of sections 2, 7, 8 and 9 are those of
`docs/tasks/M7-hardening.md` sections 6, 9, 8 and 11, accepted by BOARD.md ruling 149.

The tests are the tester's (`tests/`, `backend/sim/`); the implementer does not edit them. Tests
are written from the specification, without reading the implementer's code first, so that a
passing test shows two independent readings of a specification agree (`README.md`).

| Section | Contents |
|---|---|
| 1 | The gate: the commands, where each runs, what "green" means |
| 2 | Markers, the rule that decides `serial`, and the cost of the serial pass |
| 3 | Kinds of test and what each may touch |
| 4 | Breaking the product: the docstring convention, the baseline, the break catalogue and its tool |
| 5 | Intermittent failures |
| 6 | Property tests |
| 7 | Two robots |
| 8 | Soak |
| 9 | Windows |

## 1. The gate

**The gate is local** (BOARD.md ruling 70). The gate for merging and pushing is the suite on the
development machine. GitHub Actions is not the gate: its workflow runs only when it is started by
hand (`gh workflow run ci.yml -f os=linux|windows|both`), never on a push or a tag, and no
package of work may depend on a CI run. Windows is verified on the bench PC itself (section 9).

**The commands** (`docs/development.md`), each run from the root of the checkout with the
environment built from `requirements-dev.lock`:

| Part | Command | What it runs |
|---|---|---|
| Lint and format | `ruff check .` and `ruff format --check .` | the whole checkout but `third_party/` |
| Python suite | `python scripts/run_tests.py` | two pytest processes: the **parallel pass** (`-m "not soak and not serial"`, 8 workers, `--dist loadfile`), then the **serial pass** (`-n 0 -m "serial and not soak"`) |
| Frontend checks | in `frontend/`: `npm run typecheck`, `npm run lint`, `npm run format:check`, `npm run test`, `npm run build` | type check, lint, format, the Vitest suite, the build |
| Browser tests | in `tests/e2e`: `npx playwright test` (and the frontend's own gallery suite, `npm run e2e` in `frontend/`) | the page in Chromium against a real server and fake robots; each test's server on a port of its own (below) |
| Break catalogue, patches | `python -m tests.gate.breaks --check` | that every patch of the catalogue still applies (no entry `stale`); part of the gate after every merge (BOARD.md ruling 159). Its `--coverage` lists the "Proven by breaking the product" sentences that have no entry, and each is entered (section 4.3) |

**Where each runs** (`docs/tasks/M7-hardening.md`, head; ruling 70):

| Where | What runs there | Who starts it |
|---|---|---|
| Development machine (Linux, not on the robot network) | the gate; the soak runs (section 8); the break catalogue (section 4) | the orchestrator |
| Bench PC (Windows) | `scripts\test.bat --browser`, which runs the same gate there and writes one report file (section 9); the result is a file the owner uploads by hand | the owner |
| GitHub Actions | nothing by itself; one manual run only as the fallback of section 9.4 | nobody, unless the owner orders it |
| The robot | no test of this document. The robot checks are the runbook's (`docs/robot-day.md`) | nobody |

**What "green" means.** Every command above exits 0 on one commit, with the suite run with one
and with two fake robots (section 7). The rules that hold for every run:

- every warning raised during a test is an error (`filterwarnings = ["error"]`);
- every test has a limit of 60 s unless it sets its own with `@pytest.mark.timeout`;
- every test file stays on one worker (`--dist loadfile`), so module-level state and fixtures are
  never shared between workers;
- no test opens a connection outside localhost: `tests/netguard.py` is installed in the pytest
  process, in every worker and in every Python process a test starts, and refuses anything but
  loopback before a packet is sent; a refusal that the code under test swallowed still fails the
  run (`docs/development.md`). This machine is not on the robot network, and no test ever names
  `192.168.5.x` as a place to connect to;
- a test is never weakened, and a tolerance, a time limit or the phase lock never loosened, to
  make the gate shorter or a failure go away (`docs/tasks/M7-hardening.md`, head);
- **every browser test's server has a port no other server has** (BOARD.md ruling 166(a)). The
  fixture (`tests/e2e/fixtures.ts`, `pickPort`) takes a port in 8200 to 8299 that is free at that
  moment, counting from a random place in the range in each worker, and a server counts as
  started only when its OWN child process has logged that it is up ("Application startup
  complete") and the health route answers. Before, every worker counted from 8200 and a server
  counted as started when any server answered on its port: two workers of one run, or two
  checkouts' runs, could pick the same port, the second server failed to bind, and its test's
  page was served by the first server, where another tab held control (the "tab that never held
  control" of rulings 128(d) and 154(a), and the "port in use" of ruling 164(b)). Still owed
  (T7.16c): the choice is made collision-free by construction (each worker its own slice of the
  range; a start that fails because the port is taken moves to the next port a bounded number of
  times and says so in the test's attachments; a test that two workers never get the same
  port).

A phase's tag is set by the orchestrator when the gate is green and the bench PC's run of the
same commit is accepted (rulings 37 and 70): the tags `phase-3` and `phase-4` wait for run W2 of
section 9.4.

The gate at BOARD.md ruling 148 (commit 6361007), the baseline of section 2.3: Python 9,383
passed and 3 skipped in the parallel pass, 492 passed and 5 skipped in the serial pass (27
minutes); frontend 597 tests; browser suite 88 passed and 1 skipped.

## 2. Markers

### 2.1 The four markers

Declared in `pyproject.toml`; `--strict-markers` makes any other marker an error.

| Marker | Means | Runs in |
|---|---|---|
| `serial` | the test measures timing or needs the machine to itself (the rule of 2.2) | the serial pass: one process, no workers, after the parallel pass |
| `slow` | takes more than a few seconds | the pass its other markers give it; it is a label, not a selection |
| `soak` | runs for minutes to hours (section 8) | never in the gate: deselected by default (`-m "not soak"` in `addopts`); run with `-m soak` |
| `e2e` | needs a browser | the browser suite |

### 2.2 The rule that decides `serial`

(`docs/tasks/M7-hardening.md` 6.2.) A test is rightly `serial` only if at least one holds:

| # | Reason |
|---|---|
| a | it asserts a bound in seconds on the product's reaction (M6 13.1), or a rate |
| b | it measures a duration and reports it as a result |
| c | it runs four or more cores or fake robots in real time at once (ruling 79) |
| d | it suspends, kills or signals a process, or holds the interpreter lock on purpose |
| e | it failed in the parallel pass and the failure's stall section showed a stall |

Every other test runs in the parallel pass. The reason letter is written beside each marker
(`@pytest.mark.serial  # a: reset within 0.035 s`), and `tests/unit/test_conventions.py` fails a
`serial` marker with no reason. Reason c is BOARD.md ruling 79 (four robots jogging at once is
real-time work); reason e is ruling 82 (section 5): a test goes back to `serial` for load only
with the stall shown.

### 2.3 The cost of the serial pass

(`docs/tasks/M7-hardening.md` 6.1; BOARD.md rulings 128(e), 148 and 149(b), decision D1.) The
serial pass took 9 minutes before Phase 4, 19 minutes at ruling 128(e) and 27 minutes at ruling
148. Measured on the development machine with nothing else running, as the median of three runs:

| Figure | Baseline | Must | Aim |
|---|---|---|---|
| Serial pass, wall time | 27 min | at most 12 min | at most 9 min (what it was before Phase 4) |
| Parallel pass, wall time | the baseline's figure (section 4.1) | at most 1.2 times the baseline | no change |
| Tolerances, time limits and pass marks inside any test | — | unchanged | — |
| Runnable breaks reported `caught` | all | all | — |

At commit 6361007 the serial pass has 497 tests in 68 files, and five files hold 164 of them:
`faults/test_stop_carrying.py` (46), `faults/test_motion_faults.py` (40),
`integration/test_characterise_run.py` (30), `faults/test_drag_under_stop.py` (25),
`faults/test_clear_stop_window.py` (23). If 12 minutes cannot be reached without breaking a limit
of 2.4, the work stops at what it reached and the remaining cost is reported by file; the
orchestrator rules.

### 2.4 How the serial pass is made shorter, and the limits of each method

(`docs/tasks/M7-hardening.md` 6.3.) In the order of their expected yield:

| Method | How | Limits |
|---|---|---|
| 1. Waiting scenarios run in batches | the pattern of `tests/faults/test_stop_carrying.py`: scenarios whose cost is waiting run up to four at a time, each on its own fake robot and core; each result is kept for every criterion that reads it; a batch is run by the first test that needs it | never for a scenario that stops its core, kills or suspends a process, or asserts a bound below 50 ms; tolerances unchanged; every batch reports its own stalls |
| 2. Tests wrongly marked `serial` | the rule of section 2.2 | after the moves the full parallel pass is run five times in a row; a moved test that fails once goes back to `serial` only with reason e, otherwise the failure is a finding |
| 3. Repetition counts | a loop that repeats a scenario to catch an intermittent defect (`ORDER_RUNS = 50`, `NOTHING_RUNS = 20`, `PLACED_RUNS = 10` and the like) keeps in the gate the smallest count `n` with `(1 - p)^n <= 0.01`, where `p` is the failure rate recorded before the fix (8 in 40 gives 21; 3 in 40 gives 60); the full count runs under `soak` | where no rate was recorded the count stays |
| 4. Duplicated coverage | two tests are duplicates when they assert the same criterion of the same document through the same interface level (unit, through the core, through the API, through the page) on the same scenario; the stricter one stays, and at equal strictness the one with a runnable break | tests at different levels are never duplicates; a test named in a ruling is never removed |
| 5. Shared set-up | a module-scoped rig where every test of the module leaves the scene as it found it, with a check at the end of each test that it did | never across files (`--dist loadfile` keeps a file on one worker) |

### 2.5 What stays out of the gate, and what stays in although it is slow

(`docs/tasks/M7-hardening.md` 6.4.) Out, as `soak`: the full repetition counts of method 3; the
long randomised Stop run (S2); the 8-hour session (S1); the start-and-exit cycles (S3); the deep
property run (S4). In, although slow: the four fixed seeds of `test_stop_random_gate` and the
gate seeds of `test_stop_hang.py` (BOARD.md rulings 141(f) and 145(b)); the 61 s plan-expiry test
(`slow`, parallel pass: a go-to plan's 60 s lifetime cannot be scaled in tests, ruling 122(c)).

### 2.6 How it is shown that nothing was lost when tests are moved, merged or removed

(`docs/tasks/M7-hardening.md` 6.5.) All four:

1. **Breaks.** `python -m tests.gate.breaks` (section 4) reports `caught` for every runnable
   entry, before and after. An entry whose `caught_by` test was merged or renamed names the new
   id, and the diff of the catalogue is part of the report.
2. **Criteria.** A script lists, for every test, the references in its name and docstring to a
   criterion ("M6 8.2 criterion 6"), a ruling or an invariant. The set of references after is a
   superset of the set before.
3. **Ids.** The difference between `pytest --collect-only -q` before and after equals the
   report's table of moves, merges and removals, row for row. Each removal names the test that
   stays, the criterion, and the break the staying test catches.
4. **Assertions.** For a test that only moved (to a batch, to the parallel pass), `git diff`
   shows changes to its marker and its fixture and none to its assertions. A reviewer reads a
   sample of 20.

## 3. Kinds of test and what each may touch

| Kind | Where | Tests | May touch | Must not |
|---|---|---|---|---|
| unit | `tests/unit/` | one module's contract: parsers, the state machine's table, the Stop stepper, the guard, tools as functions; and the static checks over the source and the documents (layering, forbidden commands, timed waits, time sources, conventions, the guides, the runbook, the architecture documents) | the module's public names; plain files; the source as text or as a syntax tree | start a server, open a socket other than a stand-in's, depend on timing |
| property | `tests/property/` | invariants over generated inputs (section 6; `motion.md` 19) | pure functions and small rigs with a stand-in client | measure timing; freeze the heap (section 5) |
| integration | `tests/integration/` | a capability end to end against the fake robot: through the core's public interface, through REST (`httpx.AsyncClient` with `httpx.ASGITransport`), through WebSockets against a real server on localhost (the `websockets` client), and the tools as processes | the fake robot's control API (`fake-robot.md` 2) to set the scene and to read what the robot received | reach inside the core (below); use `fastapi.testclient.TestClient` |
| faults | `tests/faults/` | what the product does when something goes wrong: every failure the fake robot can inject (`fake-robot.md` 6), lost links, a frozen or killed process, the Stop path under every one of them | as integration; and the three allowances below | add a hook to the product |
| soak | `tests/soak/` | hours of use, thousands of randomised sequences, hundreds of starts (section 8) | as integration; a sampler that reads the server from outside | run in the gate |
| browser | `tests/e2e/` (Playwright), and the frontend's own tests in `frontend/` (Vitest; the component gallery) | the page as an operator uses it, against a real server started with `--sim` | the page through the browser; the Simulator panel and the simulator routes to set the scene | read the server's memory; depend on a key press or a focus the page forbids (`ui.md` 4) |
| gate tools | `tests/gate/` | the baseline and the break catalogue (section 4): tools that measure the suite, with tests of their own | a scratch copy of the product outside the checkout | change a file of the checkout; be part of the gate |
| Windows probes | `tests/windows/` | behaviours that exist only on Windows (section 9.3) | as integration | run off Windows, unless the row says "also on Linux" |

**Black box.** A test reads the product through what an operator, a client or the robot can
see: the page, the API, the core's public interface, the files the product writes, and the fake
robot's record of every command it received. The fake robot never imports the client and the
client never imports the fake robot (`README.md` 3), so a passing test is two readings of one
specification agreeing.

**No test hook, debug route or back door is ever added to the product** (BOARD.md rulings 80 and
112(d)): a hidden "test fault" in the server was rejected for the same reason a tool
(`reset_check`) was chosen over it. A test that believes it needs one stops and reports it.

**Reaching inside the core: three allowances and two extensions, for named tests only** (BOARD.md
rulings 112(d), 139 and 198). Three things cannot be reached from outside, and for these, and only
these, a test may use an underscore name of `backend.core`:

| # | What cannot be reached from outside | How the test reaches it | Ruling |
|---:|---|---|---|
| 1 | a motion thread stalled in the middle of a tick while a fault latches | the motion sink tested as a unit with a stand-in client | 83, 112(d) |
| 2 | an exception in the supervisor's cycle not holding back the Stop escalation | a core method replaced by one that raises | 89 (A7), 112(d) |
| 3 | the reconciliation of the core's record of a motion with the loop | a core method replaced by one that hides the stream | 89 (A8), 112(d) |
| 4 | a Stop latched just after the dashboard worker has taken a job from the queue and before it writes it | a wrapper that holds the dashboard worker at that one point | 139 (the allowance of 112(d), extended to that one wrapper) |
| 5 | the moment the gripper's manager reads its facts (an idle manager reads them once a second and nothing public shows the read) | a wrapper around the manager's reader of the facts that passes them through unchanged and counts or holds a read | 198 (as used since T6.18 and T6.25 in the gripper tests) |

Each such test says in its docstring why it reaches inside. The list of test files that may do so
is pinned in `tests/unit/test_conventions.py`, which fails any other test that imports an
underscore name of `backend.core` (section 9.1, row 17). The alternative, test hooks built into
the product, is worse.

**Rules for every test** (`CLAUDE.md`; the rules of M2, M4, M5 and M6, kept by
`docs/tasks/M7-hardening.md` section 2):

- tests against a robot use the fake robot on localhost, in real time unless the test scales it;
- every safety-relevant test is proven by breaking the product (section 4);
- a test that asserts a bound in seconds, or a rate, is `serial` (section 2.2);
- REST is tested through `httpx.AsyncClient` with `httpx.ASGITransport`, WebSockets against a real
  server on localhost with the `websockets` client; never `fastapi.testclient.TestClient` (it is
  deprecated with the pinned versions, and warnings are errors);
- timing is measured with `time.perf_counter` or `time.perf_counter_ns`; a test never paces
  periodic work with a timed wait (`Event.wait(timeout)` and its kin round to about 15 ms on
  Windows);
- a connection to a closed port may be refused at once or may time out after about 2 s (Windows):
  a test accepts both;
- every text file is opened with `encoding="utf-8"`;
- a test never links a dependency folder into its checkout; dependencies are installed from the
  lock file there (BOARD.md ruling 148).

## 4. Breaking the product

A test that has only ever passed proves little. **Every safety-relevant test is proven by
breaking the product:** the tester removes the rule the test is about from a scratch copy of the
product, sees the test fail, and names the change in the test's docstring in the words
**"Proven by breaking the product:"**. The reviews count them: fourteen in BOARD.md ruling 123,
27 in 124(e), eleven in 126(f), ten in 135(b), twelve of the page in 133(d), nine in 139, ten in
143. At commit 6361007 there are 131 such docstrings in 31 test files.

A docstring is prose, and prose cannot be run again after the tests have been moved. So the
breaks are also kept as a catalogue that a tool can run (`docs/tasks/M7-hardening.md` section 5).
The catalogue is the measure of "nothing was lost" (section 2.6).

### 4.1 The baseline

(`docs/tasks/M7-hardening.md` 5.1.) `tests/gate/baseline.json`, written by
`python -m tests.gate.baseline`:

- for each of the two passes: the wall time, the list of test ids, and each test's duration
  (from `--junitxml` and `--durations=0`), taken as the median of three runs on the development
  machine with nothing else running;
- for each test file: its markers, its number of tests, its total time, and the longest single
  wait it makes (read from the durations, not from the source);
- the frontend and browser suites' wall times and test counts.

### 4.2 The catalogue

(`docs/tasks/M7-hardening.md` 5.2.) `tests/gate/breaks/`, one file per break:

| Field | Meaning |
|---|---|
| `id` | `B` and a number; never reused |
| `source` | the test and docstring it came from, or the ruling |
| `product_file`, `patch` | the change, as a unified diff against one product file, that removes the rule |
| `caught_by` | the test ids that must fail with the patch applied |
| `rule` | one sentence: what the product no longer does with the patch applied |
| `status` | `runnable`; `prose` (the docstring's change could not be reproduced as a patch in 15 minutes: the entry keeps the docstring's words); `redundant` (ruling 139's ninth break: no test can fail) |

Every one of the 131 docstrings has an entry, and at least 100 entries are `runnable`. Every
break that a ruling names with its change has an entry: the two one-line breaks of ruling 137(g);
the nine of ruling 139, the ninth with status `redundant` (only the latch clause of the operation
command's check removed: no test can fail, because a latch already ends every pending operation
but a disable); the ten of ruling 143; and the two copies of one rule of ruling 145(b) (removing
either alone changes nothing observable, removing both brings the hang back).

### 4.3 The tool

(`docs/tasks/M7-hardening.md` 5.3; BOARD.md ruling 159.)
`python -m tests.gate.breaks [--only ID ...]`. For each runnable entry it copies the checkout (everything but `.git`, the dependency
folders, caches and the data and log folders: `copy_checkout`, which the Windows probe WP9 shares,
ruling 163(f)) to a scratch directory outside the checkout once per run, applies the patch there
with its own applier (no `patch` program is needed, also on Windows), runs the `caught_by` tests
against the copy with `-n 0`, and reports:

| Verdict | Means |
|---|---|
| `caught` | at least one named test failed with the patch applied |
| `missed` | all named tests passed: a finding. Either the docstring's claim is false or the test has since been weakened |
| `stale` | the patch no longer applies |
| `error` | the tests could not run (nothing collected, a collection error, the time limit) |

It never changes a file of the checkout and never commits. **Running the catalogue is not part of
the gate**: the whole catalogue takes about 15 minutes alone on the development machine (ruling
159: two streams of 468 s and 435 s). It is run when tests have been moved, merged or removed, and
before a milestone's final gate. **Its `--check` is part of the gate** after every merge (section
1): every patch must still apply, so that no entry goes `stale` unnoticed; and `--coverage` lists
the "Proven by breaking the product" sentences that no entry names, each of which is entered.

**The tool runs only Python tests** (BOARD.md ruling 166(d)). An entry whose `caught_by` names a
browser test (the seven breaks of the page, B180 to B186) is kept as a patch that `--check`
applies, but the tool cannot run it, so every statement of the catalogue's size counts those
entries as not run: at ruling 166(d), 163 patches apply and 147 are run, all caught. Still owed
(T7.16c): the tool runs a browser test for such an entry (it builds the page in the scratch copy
and runs that one test), so that every entry with a patch is run. Its own tests
(`tests/gate/test_breaks_tool.py`): a patch that changes nothing is reported `missed`; a patch
that does not apply is `stale`; the checkout's `git status` is unchanged after a run.

A reviewer may add breaks of its own choice (in the final review of the motion loop and the
guard: twenty single-line changes, a sign, a `>=`, an index, a constant); each must be `caught`,
and one that is not is a finding and a new catalogue entry.

## 5. Intermittent failures

**An intermittent failure is never called load without a measurement that shows the stall**
(BOARD.md ruling 82). The rule holds for the gate, for the soak runs and for the bench PC runs.
It was made when more than half of the parallel passes failed in one jog test or another and the
cause turned out to be a defect of the fake robot (a peek at a socket under its state lock), not
the machine.

**`tests/stallwatch.py`.** Many tests run a fake robot, a core and a motion loop as threads of
the pytest process and expect them to keep real time: feedback every 8 ms, a motion command every
30 ms. Anything that stops the whole process for tens of milliseconds looks to the product like a
robot that went silent, and it rightly reports a fault. So the process watches itself: a thread
sleeps 5 ms at a time and notes every time it woke more than 40 ms late, and a collector callback
notes every garbage collection longer than 20 ms. When a test fails, what was noted during that
test is added to its report as the section "process stalls during this test"
(`tests/conftest.py`).

| The failing test's stall section says | Then |
|---|---|
| a stall or a long collection during the test | the failure is the environment. It may be recorded as such, with the section quoted |
| "none" | the failure is not load. It is investigated as a defect of the product, of the fake robot or of the test's own assumption, until it is explained |

**The heap freeze of `tests/conftest.py`.** A pytest process that has run thousands of tests has a
large heap, and a full garbage collection stops every thread in it for 60 to 320 ms (measured).
The server freezes its heap once it listens (`gc.freeze()`); the test process does the same while
a test has a fake robot or a server, and unfreezes it afterwards. A property test is left alone:
a frozen heap hides referrers from hypothesis, and a property test measures no timing.

**What is done with an intermittent test** (the practice of rulings 134(g), 139, 143(b) and
145(c)): it is run alone many times (30, 40 or 60 runs are on record) with the fake robot's
record and the server's log kept; the failure is explained from that capture; and the ruling
that closes it says which of three it was: a product defect (fixed, with a test proven by
breaking the product), a defect of the fake robot, or the test's own assumption (the test then
waits for the event it needs instead of reading too early, and its tolerance is not widened).
A failure rate that was recorded before a fix decides how often the test repeats its scenario in
the gate (section 2.4, method 3).

For a failure on the bench PC the report does this by itself: each failed test is run once more
alone at the end, and the report says "failed again alone" or "passed alone" beside it, with its
stall section (section 9.2, rows 2 and 4). Nothing is called load there either.

## 6. Property tests

The property tests (`tests/property/`) prove invariants over generated inputs: the invariants I1
to I12 of `motion.md` 19, the command table, the locks, the parsers, the origin checks, the
planner, the drag rules and the end-effector manager (`PLAN.md` item 42).

**Hypothesis's examples are not the same from run to run** (BOARD.md ruling 113). The suite's
profile sets `derandomize`, and it was believed that this fixed the examples; a property test
then failed once in the full run on a case that replayed on every commit back to the one pushed
as green. Hypothesis had simply never generated it before. So:

- a green property test is evidence for the examples of that run, not a proof;
- **a failing example is a finding, and it is pinned**: the example becomes an ordinary test of
  its own, with the fix, so that it runs at every gate whatever hypothesis generates (the case of
  ruling 113 is pinned so);
- a checker is read for what it leaves out: the case of ruling 113 was real and old, and the gap
  was in the checker, which left out motions with a `guard_violation` although the loop reports
  only a motion's first fault;
- a property test whose rig carries state from one example to the next is a defect of the test
  (ruling 124(e): a test that seemed to show `clear_stop` sending `StopDrag()` had read the
  commands of an earlier example).

**The deep profile.** With `SOAK_PROPERTY=1` (read by `tests/property/conftest.py`) every
property test runs 20 times its own number of examples, not derandomised, with the seed printed.
This is soak run S4 (section 8.5): `SOAK_PROPERTY=1 python -m pytest tests/property -n 0`. A
failure there is pinned as above.

## 7. Two robots

`PLAN.md` promises a second arm later (decision 35) and requires the proof now (item 47): the
suite runs with two fake robots at once, in the local gate, not in CI (ruling 70). A fixture runs
sixteen test files once with one and once with two fake robots, and one browser test (E17) shows
the selector. That proves two robots can be served. The matrix below
(`docs/tasks/M7-hardening.md` section 9) proves that each phase's capability works on both at
once, and that one robot can fault without touching the other.

**A fault latch belongs to its robot** (BOARD.md ruling 149(b), decision D4): one robot's fault
does not stop the other. Only the operator's Stop stops every robot, every robot whose `power`
is available (`PLAN.md` decision 35; `api.md` 1 and 5.4; BOARD.md ruling 167: a robot without
`power` has no latch and is left alone). To be looked at again when a second arm shares a
workspace with the first.

### 7.1 The two robots

`cr3`: `reserve_stop_connection: true`, payload 1.3 kg, a gripper, jogged at 18 deg/s. `cr3b`:
`reserve_stop_connection: false`, payload 0.5 kg, a gripper, jogged at 9 deg/s. The values differ
on purpose: a command that carries the other robot's value is then visible in the fake robot's
record. **The two speeds are made with the operator's speed fraction, not with two caps**
(BOARD.md rulings 156(a) and 158(d)): the speed caps are the server's, one for all robots
(`limits` in the configuration, `core.md` 2.1), so both robots have the cap 18 deg/s and the
fraction is 1.0 on `cr3` and 0.5 on `cr3b` (`PUT .../speed`, `api.md` 5.4). Limits per robot
belong to the day a second arm of another kind is configured (`PLAN.md` decision D, appendix A
of the M7 task file); nothing is built for it now. Two clients: client 1 holds `cr3`, client 2
holds `cr3b`, except where a row says one client holds both.

### 7.2 Every phase's capability on both at once

`tests/integration/test_two_robots.py`.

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

### 7.3 One robot never touches the other

`tests/faults/test_two_robots_isolation.py`.

For each event on `cr3` below, `cr3b` is put in turn in each of four scenes: enabled and idle; jogging;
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
| 9 | `cr3` is a robot that is not simulated, with Phase 0 passed, and again with Phase 1 passed (the fake robot passed to the runtime as a real one, as the phase-lock tests do); `cr3b` has every phase | every command of a capability that `cr3`'s level does not unlock (`session.md` 8.2: at "Phase 1 passed" the capability `power`, introduced by Phase 2, is unlocked) answers `phase_locked` and sends nothing; every route of `cr3b` works (BOARD.md ruling 158(c)) |
| 10 | `cr3` has no joint limits configured; `cr3`'s calibration is refused | `cr3`'s motion is unavailable with its reason; `cr3b` untouched |
| 11 | the fake robot process of `cr3` is killed | untouched; `cr3` reads `disconnected` and reconnects when the process returns |
| 12 | a `StopDrag()` to `cr3` that is never answered, at shutdown | `cr3b` is disabled on time (ruling 126(b) measured 0.50 s) |

Row 3 pins something no specification stated in so many words before ruling 149(b). If a document
or the code says that a fault on one robot latches the other, the tester stops and reports it.

### 7.4 The page with two robots

`tests/e2e/phase7-two-robots.spec.ts`.

| Id | Scenario | Expected |
|---|---|---|
| E56 | the selector on `cr3b`; `cr3` gets an alarm | the page shows `cr3b`'s state unchanged; the selector marks `cr3` as needing attention, or the top bar says so (the words are those of `ui.md` section 8) |
| E57 | a jog held on `cr3`; the selector cannot be changed during the hold, or changing it releases the jog | never a jog that continues for a robot the page no longer shows |
| E58 | Stop pressed while `cr3b` is shown | both robots latch; switching to `cr3` shows its latch |
| E59 | every Phase 4 panel after switching robots | points, plan, drag toggle and gripper values are the shown robot's; a plan made for `cr3` cannot be run after switching to `cr3b` |
| E60 | two tabs, each in control of one robot, both jogging | both arms move; each tab's Log shows only what it should |

### 7.5 What must hold for the matrix itself

Every row of 7.2, 7.3 and 7.4 has a test. Rows 3, 4, 9 and 12 of 7.3 and rows 9 and 10 of 7.2 are
each proven by breaking the product (section 4). The tests of 7.3 are `serial` (reason a of
section 2.2); the four scenes of one event run as one batch (section 2.4, method 1). The new
serial tests add at most 3 minutes before the serial pass is brought down and are inside its 12
minutes after.

## 8. Soak

(`docs/tasks/M7-hardening.md` section 8; `PLAN.md` item 42; BOARD.md ruling 149(b), decision D2
for the numbers.) What runs for hours on the simulator before the first robot day, what each run
must show, and how the result is recorded. Every soak test is marked `soak` and never runs in the
gate. So that the harness cannot rot, each profile also runs for 2 minutes in a test of its own
that is marked `slow`, not `soak`, and is in the gate.

### 8.1 The profiles

| Id | What | Length | Machine |
|---|---|---|---|
| S1 | one server and one page through a whole working day of use | 8 h | development machine, nothing else running; and 30 min on the bench PC in run W2 |
| S2 | the randomised Stop sequences (`tests/soak/test_stop_random.py`) | 2,000 seeds `full` and 400 seeds `hang`: about 4.5 h | development machine |
| S3 | the server started and ended 200 times | about 12 min | development machine; 20 cycles on the bench PC in run W2 |
| S4 | every property test at 20 times its number of examples, not derandomised, with the seed printed | hours; not measured whole | development machine |
| S5 | a diagnostics export and a timing self-test beside a jog (`tests/soak/test_export_profile.py`; BOARD.md rulings 174, 175 and 177) | 30 rounds of each of five kinds: about 25 min | development machine |

The lengths are those measured when the harness was proven (BOARD.md ruling 160): S1 runs for its
8 h by its own clock; S2 took about 4.5 h for its 2,000 seeds plus the 400 of the hang profile;
S3 took about 12 minutes for 200 cycles, not the hour this table gave before; S4 takes hours and
has not been run whole. No soak has yet been run at full length (T7.17).

### 8.2 S1, the session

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

The twelve disturbances of step 8 (twelve kinds, the task file's number; BOARD.md ruling 160(b):
the brief's "15" was a slip), in a fixed order that repeats, each followed by the operator actions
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
| 18 | The other robot during a disturbance of one | no fault, no latch, no event of its own, no gap above 45 ms in its `ServoJ` arrivals (section 7.3) |
| 19 | Each fake robot: `unmodelled_commands`; `gripper_forbidden_writes`; Modbus masters held at an idle point; `ServoJ` received while `drag_status == 1` | empty; 0; at most 1; 0 |
| 20 | Server log: lines of level `ERROR` whose code is not on the run's list of expected codes; tracebacks on the server's error output | 0; 0 |
| 21 | `data/logs/`: total size at every sample | at most 61 MB (six files of 10 MB, `core.md` 11) |
| 22 | each motion-records file | at most 4 MiB plus one record |
| 23 | `data/backups/<kind>/` | at most ten files per kind |
| 24 | `data/recordings/`, `data/diagnostics/`, `data/selftest/` | reported per hour, not judged: they are the operator's files, and no document gives the last two a retention rule (decision D6 of the M7 task file, BOARD.md ruling 149(b)) |
| 25 | The run | reaches 8 h; the harness itself raised nothing |

A criterion that cannot be measured makes the verdict `INCOMPLETE`, never `PASS`. **A criterion
that needs a length the run does not have is `TOO SHORT`**, and the run's verdict is then
`INCOMPLETE`: never `PASS` and never `FAIL` for that reason (BOARD.md ruling 160(b)); the value
it measured stays in its line, so the number is still reported. The minimum lengths are the
harness's (`tests/soakutil.py`): for a slope (criteria 1 and 6), an hour after the 30-minute
warm-up with at least 30 samples in it; for criterion 2's two half-hour windows, an hour after
the warm-up; for the hourly figures (criteria 4 and 11), two hours of run with hours of 3,600 s;
for the share of late intervals (criterion 10), 1,000 intervals. A run's verdict is `FAIL` if any
criterion failed, else `INCOMPLETE` if any is incomplete or too short, else `PASS`.

**Criterion 7 and the page's two bounded panels** (rulings 160(d) and 176(a)). Two panels of
the page grow by design until they reach a bound: the list of recordings fills to its newest 50
rows and then adds one line that counts the rest (`ui.md` 6.10; measured, in elements, which is
what the probe counts for the three parts: 1,553 in the document with no recording, 2,101 with
50, 2,102 with 53, and 1,497 outside the two panels throughout), and the self-test panel shows
its latest result once there is one (from 10 elements to 96, once). A comparison of the whole document with
the first cycle would call that growth a leak, so criterion 7 judges the whole document in three
parts, each against the reference that is right for it: the rest of the document against the
first cycle; the Recording panel against its bound, and against itself from the idle point at
which the list is full; the self-test panel against itself from its first result. A part whose
reference point the run never reached is judged by what can be judged (the list's bound of 50
rows holds at every length); it is not `TOO SHORT`. No part of the document is left out of the
count, and the criterion's line gives the three figures.

Criteria 9 to 12 read the arrival time that the fake robot's `received` reply gives each
command (`time_ns`, `fake-robot.md` 1; BOARD.md ruling 160(a)), so nothing is polled through the
server under test. Criterion 10 holds the tick limits of `core.md` 13.3 (0.001 and 45.0 ms) over hours; criteria 21
to 23 are the retention rules of `core.md` 11 (logs), `motion.md` 18 (motion records) and
`core.md` 9 (backups). The server's own
process figures (`core.md` 12, `server/process.json`) are compared with the sampler's from
outside: within 5 %. The sampler's own cost is under 1 % of one core. Each criterion of S1 is
proven by one deliberate break, made in a scratch copy and named in the harness's docstring: for
example a list in the server that grows by one entry per jog fails criterion 1; a socket left
open at a reconnect fails criterion 5; a ticker paced by a relative sleep fails criterion 12.

### 8.3 S2, the randomised Stop sequences

The generator of `tests/stoprandutil.py` gains the
events the reviews of Phase 2 and 3 found defects around and the script does not reach today
(built with the soak harness before the final review, whose first part may ask for more): an operation pending when the latch
comes (`enable`, `power_on`, `clear_error`: rulings 1, 2, 11, 13); the idle timer's disable
firing during a sequence (ruling 26); the shutdown beginning during a sequence (rulings 101,
129(a)); a second robot in the same process that is jogging and must not be touched. Pass: no
violation of an invariant in any seed; Clear Stop accepted within 3.0 s of the heal in every run
(ruling 144 measured 2.8 s) or within the hold of ruling 145(a) where it applies. The seeds run
with `-n 0`. If the whole run would take more than 12 h it may be split over up to four processes
with separate seed ranges on a machine with eight idle cores; then every failing seed is run
again alone ten times: failing alone is a finding; passing ten of ten with a stall shown at the
first failure is recorded as the environment.

The script is `tests/soak/test_stop_random.py` (BOARD.md rulings 141(f) and 145(b)): four fixed
seeds run in the gate; the long run is this profile. On record before M7: 112 sequences with no
violation (ruling 141); 300 seeds, 513 latches, 414 restarts, 70 give-ups and 158 motions with no
violation, Clear Stop accepted within 2.1 s of the heal in every run (ruling 145(b)).

### 8.4 S3, start and exit

200 cycles: start with `--sim`; Enable; one scene in turn (nothing;
a jog running; drag mode ours; a gripper holding an object); end the server by one way in turn
(Ctrl+C; the termination signal; on Windows also Ctrl+Break and the console window closed).
Pass, in every cycle: the process is gone at most 4.5 s after the request (`session.md` 10.1 and
10.2); the fake arm reads disabled and not in drag mode; with a gripper connected exactly one
`ModbusClose` and no register write arrived; no `server.json`, no held lock, no child process
remains; the next start listens within 10 s. And over the run: the fake robot holds no Modbus
master after any orderly exit.

### 8.5 S4, the deep property run

With `SOAK_PROPERTY=1` every property test runs 20 times its
own number of examples, not derandomised, with the seed printed. Pass: no failure. A failing example is
a finding and is pinned as an ordinary test with its fix (ruling 113).

### 8.5a S5, an export and a self-test beside a jog

The rig (`tests/exportrig.py`): the server as a child process with `--sim`, two fake robots, a
data directory seeded with a full day of logs, motion records and recordings, both robots jogging
and recording. Five kinds of trial, interleaved, `EXPORT_ROUNDS` (default 30) of each: control (a
jog alone); an export during the jog; a self-test of 10 s during the jog; both started together;
handoff (the other robot's jog ends and its record makes the store trim a motion-record file just
under 4 MiB inside the first robot's jog). Every figure is compared with the same run's control,
never with an absolute count:

| # | Figure | Limit |
|---|---|---|
| 1 | increase of `backlog_events` in any trial | 0 |
| 2 | `ServoJ` arrival intervals above 35 ms, per kind | at most the control's count plus 0.1 % of that kind's intervals |
| 3 | the longest interval | at most 45 ms |
| 4 | a self-test beside an export | fails no check other than `tick_late_fraction` |
| 5 | `publish_gap_max_ms` of every self-test | at most 30 ms |
| 6 | the trials ran as planned | no error, every action done |
| 7 | the manifest's `environment.interpreter.switch_interval_s` | 0.0005 |

A self-test of 10 s has about 335 ticks, so a single tick that wakes more than 5 ms late fails
its `tick_late_fraction` (limit 0.001) by the run's length alone; the 60 s run of the gate has
room for one. Such failures are therefore reported with their fractions and not judged here
(ruling 177(b)); what an export does to the motion loop itself is criteria 1 to 3.

The same rig at one round of four kinds is a gate test (`tests/integration/test_export_beside_jog.py`,
`serial`, about 40 s), proven by putting the switch interval back to 5 ms. The per-thread stall
watcher (`tests/soak/threadstalls.py`, `SOAK_STALLS=1`, Linux only) reports the longest stall
charged to each thread of the server during any soak; it is off by default because it changes
what is measured, it sets no limit and it fails nothing (ruling 175(c)).

### 8.6 How a run is started and how its result is recorded

One command per profile, so that
`scripts/pc_tests.py --soak` (section 9.2, row 7) and the harness agree without either reading
the other: `python -m pytest tests/soak/test_session.py -m soak -n 0` with `SOAK_MINUTES`
(default 480); `tests/soak/test_start_exit.py` with `SOAK_CYCLES` (default 200);
`tests/soak/test_stop_random.py` as today (`STOP_RANDOM_N`, `STOP_RANDOM_BASE`,
`STOP_RANDOM_OUT`); S5 as `python -m pytest tests/soak/test_export_profile.py -m soak -n 0`
with `EXPORT_ROUNDS` (default 30); S4 as `SOAK_PROPERTY=1 python -m pytest tests/property -n 0`, read by
`tests/property/conftest.py`. `SOAK_OUT` names
the directory of the result (default `data/soak/`). The harness writes `data/soak/soak-<profile>-<UTC time>.json`
(`format_version` 1) and a `.txt` beside it:

- the machine (as `scripts/pc_tests.py` reports it), the commit, whether the checkout was clean,
  the configuration, the start and end times;
- every sample;
- one line per criterion: number, figure, limit, measured value, and `PASS`, `FAIL`, `INCOMPLETE` (not measurable) or `TOO SHORT` (section 8.2; ruling 160(b));
- every disturbance with its time, the state reached and the time to recover;
- everything unexpected, with the 200 log lines before it;
- the verdict: `PASS`, `FAIL` or `INCOMPLETE`.

A failing criterion does not stop the run: the run goes on to its end so that one run shows every
failure. The files are untracked. The orchestrator copies the criteria table of each run into
BOARD.md with the ruling that accepts it.

### 8.7 Which run counts

A soak result counts for the milestone only if no file under
`backend/` or `frontend/src` changed between its commit and the commit of the milestone's final gate.
After a change: S1 is run again for 1 h (criterion 2 judged over that hour, the slopes not
judged), and if the change touched `backend/safety/`, `backend/control/`, `backend/core/robot_core.py`
or `backend/robot/dashboard.py`, S2 is run again at 500 seeds.

## 9. Windows

(`docs/tasks/M7-hardening.md` section 11; BOARD.md ruling 70.) The code is written on Linux and
runs on Windows. The bench PC's inbound connections are blocked, and nobody from the team is
present when the owner runs the tests there. So the run must explain itself in one uploaded
file: the tests are run by `scripts\test.bat` (`scripts/pc_tests.py`, standard library only),
and what it writes is all the team sees.

### 9.1 What is checked on Linux, in the gate

(`docs/tasks/M7-hardening.md` 11.1.) Static tests over the source (`ast` and plain text):
`tests/unit/test_conventions.py`,
`tests/unit/test_windows_static.py`, `tests/unit/test_timed_waits.py`,
`tests/unit/test_time_sources.py`. Each has a list of allowed exceptions, every exception with
its reason, and a self-test that shows the checker finds a planted case.

| # | Forbidden or required | Over | Why |
|---|---|---|---|
| 1 | `time.monotonic`, `time.time` used for an interval | `backend/`, `scripts/` (today: `backend/` only) | `CLAUDE.md` |
| 2 | a timed `Event.wait`, `Condition.wait`, `queue.get(timeout=)`, `JobQueue.get` or a socket timeout that paces periodic work | all of `backend/` (today: `robot_core.py` only, eight pinned waits) | `CLAUDE.md`; rulings 142(b), 145(b). The recording figures' refresh every 0.25 s is periodic by its own description: BOARD.md ruling 149(a) settled it so |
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
| 17 | `@pytest.mark.serial` without its reason letter (section 2.2); a test that imports an underscore name of `backend.core` and is not on the pinned list of rulings 112(d) and 139 | `tests/` | the rules of the suite |

A case found and not yet fixed is a strict expected failure that names the finding, removed by
the tester in the same merge as the correction.

### 9.2 What `scripts\test.bat` runs and writes

(`docs/tasks/M7-hardening.md` 11.2; `docs/development.md`.) It refuses while the server runs
(exit 5); builds `.venv-test` from `requirements-dev.lock` with
hashes and never touches `.venv`; runs the parallel pass and then the serial pass; with
`--browser` the frontend checks and both Playwright suites; runs every test under the network
guard; and writes `data/test-results/test-results-<time>.txt` with a summary, each failure's
whole output (up to 60,000 characters), the machine (system, CPU, cores, Python, Node, priority,
commit, clean or not), the commands, notes and the skipped tests. So that a failure can be
diagnosed from the file alone, the report also holds:

| # | The report gains | Why |
|---|---|---|
| 1 | For each pass: its wall time and the 50 slowest tests with their times | the gate's cost on Windows is not known; a test near its 60 s limit there is the next failure |
| 2 | For each failed test: its duration; the stall section (already in its output); the exact command that runs it again alone | ruling 82 |
| 3 | For each failed test that started a server or a fake robot: the last 200 lines of that process's log and the last 100 entries of the fake robot's record (a fixture of `tests/conftest.py` attaches them; the tool prints them) | the failure's own output shows the assertion, not what the product did |
| 4 | **Each failed test is run once more alone** (`-n 0`) at the end, and the report says "failed again alone" or "passed alone" beside it. The exit code stays non-zero | separates what Windows breaks from what a busy machine breaks, without calling anything load |
| 5 | A section "Measurements": every property a test recorded (`record_property`), as `name = value unit`, grouped by test | the Windows probes of 9.3 report numbers, not only pass or fail |
| 6 | The machine, measured before the first test: Windows version and build; the timer resolution in force; `time.sleep(0.001)` and `Event.wait(0.001)` as really slept (median, 99th percentile, largest of 1,000); the resolution of `perf_counter`; the power plan and whether on battery; memory total and free; free disk space; the console host and code page; the locale; the display's size and scale; whether the checkout path has a blank or a character outside ASCII, and its length; the Chromium version Playwright uses and the GPU's renderer name. **Every fact has its line on every system: one that cannot be read says `unknown (why)`**, with the reason, never nothing (BOARD.md rulings 154(b) and 162(b); on Linux, for example, "Windows version and build: unknown (not Windows (linux); only Windows reports it)", and so the timer resolution in force, the power plan and the battery) | every Windows-only behaviour of 9.3 depends on one of these |
| 7 | With `--soak MINUTES`: S1 for that long and S3 for 20 cycles (section 8), their criteria tables in the report | memory and handles on Windows |
| 8 | A zip beside the report when anything failed: the junit files, the Playwright traces and screenshots of failed browser tests, the attached logs; at most 50 MB; the report names it | the page's failures cannot be read from text |
| 9 | Paths are written relative to the checkout, and the home directory as `~`: the user's name does not appear in the file | the file is uploaded by hand to cloud storage |
| 10 | The first line of the report: the commit, the run's options, the verdict, and the counts of passed, failed, "failed again alone", "passed alone" and skipped | read first |

Unchanged by these additions: the exit codes; the network guard; `.venv` is never touched;
nothing in `data/` but `test-results/` and, with `--soak`, a data directory of the run's own
under it. The report of a run with 200 failures stays under 15 MB.

**The tool's own tests skip its set-up through one variable, for those tests only** (BOARD.md
rulings 154(b) and 162(b)). With `CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV` set to
the folder of an existing environment, the tool neither creates `.venv-test` nor installs anything,
and runs the tests with that environment's Python; the environment is not checked against
`requirements-dev.lock`, so such a run proves nothing about the lock file, and the report says so
in three places: its first line, its options (`[SET-UP SKIPPED: ... is set; not a real run]`)
and its notes (`SET-UP SKIPPED: ...`). It is never set for a real run.

### 9.3 The Windows-only behaviours, and what the bench run must record for each

(`docs/tasks/M7-hardening.md` 11.3.) Nothing since the tag `phase-2` had run on Windows when
these probes were specified: all of Phase 3 and Phase 4, five operator tools and the test tool
itself.
Each row is a test under `tests/windows/` that is skipped off Windows and that records its
measurements with `record_property`, so that they reach the report (9.2 row 5) whether the test
passes or fails. Where a row says "also on Linux", the same test runs in the gate with the Linux
expectation. No probe opens a connection outside 127.0.0.1.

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
| WP9 | The locks: one server per data directory and per robot (`session.md` 3) | a second server; `setup`, `update`, `preflight` (`preflight.md` 1), `reset_check`, `suspend_server` and `test.bat` while a server runs; then the server ended with `taskkill /F` and a new one started | each refusal's exit code and words; whether the start after the kill succeeds without a manual step | every refusal as specified; the start succeeds |
| WP10 | `suspend_server` on Windows (rulings 106, 115(a), 116(a)): its POSIX path is tested, its Windows path through a stand-in library | a server frozen for 2 s and released; Ctrl+C during the freeze; a second Ctrl+C during the release | the lines printed, with `FROZEN` and `RUNNING AGAIN`; the fake robot's longest gap between `ServoJ` arrivals; whether the server ran again in every case | the server always runs again; the lines as `tools.md` 10 |
| WP11 | The PC kept awake while an arm is enabled (ruling on T4.9) | Enable and Disable on a fake robot | the execution-state flags requested and released | as specified |
| WP12 | A checkout and a data directory whose path has a blank and a character outside ASCII, and a data directory under a path 200 characters long | `setup --check`, start with `--sim`, one recording, one diagnostics export, one saved point, `doctor`, in such a directory | each step's exit code; the names of the files written | all succeed. Also on Linux |
| WP13 | A console in code page 437 | every tool run with `--help` and with one refusal, its output captured as the console would encode it | any character that could not be encoded | none |
| WP14 | The fake robot under the network guard on Windows: connections to 127.0.0.1 take another path there than on Linux | the fake robot's three ports opened and closed 200 times | the longest accept and the longest close | none above 1.0 s |

The existing Windows-only tests (the console-event handler, the keep-awake thread, the priority
class reported) stay where they are. A probe that cannot be automated on the bench PC (WP1 and WP2
depend on how the console window is hosted) is reported as skipped with the reason, and its
manual form is then the first item of "Before the first day" in the runbook (`docs/robot-day.md`): the
owner closes the window of `scripts\start.bat --sim` with the simulated arm enabled and in drag
mode, starts it again, and the Log's first lines say whether the arm was disabled.

### 9.4 The two bench runs

(`docs/tasks/M7-hardening.md` 11.4.)

| Run | When | Command | The owner uploads | Then |
|---|---|---|---|---|
| W1 | as soon as the report tool and the probes are merged and pushed | `scripts\test.bat --browser` | `test-results-<time>.txt`, and the zip if the report names one | the orchestrator reads it; every failure is ruled as a product defect on Windows, a test's assumption, or the machine; the fixes are ruled and built before the milestone closes |
| W2 | on the commit of the milestone's final gate | `scripts\test.bat --browser --soak 30` | the same | Milestone 7 closes only when W2 has no failure that "failed again alone", every "passed alone" failure is explained with its stall section or ruled, and every probe of 9.3 has a recorded result |

Each run takes the owner two commands and one upload: `scripts\update.bat` (or `git pull` and
`scripts\setup.bat`), then the command above. Expected length: unknown until W1; the report of W1
says it. If the bench PC cannot be used, the fallback is one manual run of the workflow on
Windows (`gh workflow run ci.yml -f os=windows`), which only the owner may order; the probes WP1 to WP3, WP5, WP12 and WP13 cannot run there in the same way.

The tags `phase-3` and `phase-4` are set by the orchestrator when W2 is accepted (rulings 37
and 70). Robot test results are never part of this: they arrive as a diagnostics file the owner
uploads by hand (`CLAUDE.md`).
