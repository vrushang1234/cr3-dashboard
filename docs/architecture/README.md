# Architecture specifications

These documents are the exact specifications the code is built from. `PLAN.md` says what the
system must do and why; these documents say precisely how each part behaves at its boundary.

The implementer (product code) and the tester (fake robot and tests) work from these documents
separately and do not read each other's code first. A passing test therefore shows that two
independent readings of a specification agree. That only works if the specification is exact, so:

- If a document is wrong, ambiguous or silent on something you need, **stop and report it**. Do
  not guess and do not quietly work around it.
- Names, signatures, units, formats and numbers written here are binding. Internal structure that
  a document does not mention is yours to choose.

## 1. Index

| Document | Covers | Needed from |
|---|---|---|
| `README.md` (this file) | Layering, conventions, errors, logging, evidence tags, glossary | M1 |
| `protocol.md` | The Dobot V3 TCP protocol as this project uses it: framing, command catalogue, 1440-byte feedback layout, modes, alarms, Modbus and gripper registers | M1 |
| `fake-robot.md` | The simulator: ports, state, behaviour of every command, failure injection, control API | M1 (read-only part), M4–M6 (rest) |
| `preflight.md` | The Phase 0 tool: checks, pass marks, messages, diagnostics zip | M1 |
| `../tasks/kinematics-interface.md` | Interface of `backend/sim/kinematics.py` (fixed by the orchestrator) | M1 |
| `../tasks/M1-phase0.md` | Milestone 1 work packages, file ownership, acceptance criteria, test list | M1 |
| `core.md`, `api.md`, `session.md`, `motion.md`, `tools.md` | Server core and state machine, API contract, sessions and locks, motion, command-line tools | written for M2 onward |
| `testing.md` | The test strategy: the gate and where it runs, the markers and the rule that decides `serial`, the kinds of test and what each may touch, deliberate breaks of the product, intermittent failures, property tests, two robots, the soak runs, the Windows bench run | M7 |
| `gripper.md` | The gripper over the controller's Modbus commands, the payload, and drag mode | M6 |
| `ui.md` | The web page: the window, the data on it, the rules every control follows, the table of every control, each panel's states and words, the word tables, two robots, the index of browser tests. Replaces the page sections of `docs/tasks/T3.0-frontend-foundation.md`, `M3-phase1-ui.md` and the UI sections of `M4`, `M5` and `M6` (follow-up F17) | M7 |
| `testing.md` | The test strategy: where each kind of test runs, the gate, the rules every test follows (written by T7.2 of `../tasks/M7-hardening.md`) | M7 |

## 2. Sources and evidence tags

Everything here comes from `PLAN.md` and the public vendor documents in `PLAN.md` section 9. Local
copies for reading are in `.vendor_docs/` at the repository root of the main checkout
(`v3_guide_en.txt` is the Dobot guide, `ag145.txt` the gripper manual). "The guide" below always
means the Dobot *TCP_IP Remote Control Interface Guide (V3)*, 2025-05-08.

Every statement about how the robot behaves carries one of these tags:

| Tag | Meaning |
|---|---|
| **verified** | Measured by us on this robot (2026-11-16). |
| **vendor** | Stated in the guide, the vendor SDK or the gripper manual. |
| **reported** | Learned from prior work on this arm, not yet checked by us. The phase that checks it is named. |
| **decision** | The vendor documents leave it open; this specification decides it. It must be checked on the robot in the phase named. |

Code must be correct for every behaviour the tags leave open. Where two behaviours are possible
(for example whether `ServoJ` is answered), the specification gives a rule that is safe under both,
and the fake robot can be switched to either.

## 3. Packages and layering

```
backend/
  robot/     the wire: framing, parsing, sockets, command clients, alarm lookup      (M1)
  sim/       the fake robot                                                         (M1, tester)
  tools/     command-line tools: preflight (M1); setup, update, start, doctor, phase (M2)
  safety/    limits, readiness gate, last-line guard, latch                         (M5)
  control/   30 ms motion loop, paths, planner                                      (M5)
  session/   control lock, heartbeats, tokens, origin protection, phase lock        (M2, M4)
  core/      config, device registry, per-robot core, state machine, storage        (M2)
  api/       REST and WebSocket                                                     (M2)
frontend/    the web UI                                                             (M3)
tests/       all tests (tester)
```

Calls go downward only. The import rules below are checked by a test.

| Package | May import | Must never import |
|---|---|---|
| `backend.robot` | the Python standard library, `backend.robot.*` | anything else in `backend`, any third-party package |
| `backend.sim` | the standard library, `numpy`, `backend.sim.*` | `backend.robot`, `backend.tools`, any other `backend` package |
| `backend.tools.preflight*`, `backend.tools.rotation` | the standard library, `backend` (for `__version__`), `backend.robot.*`, each other | `backend.sim`, any third-party package |
| `backend.safety` | the standard library | everything above it |
| `backend.control` | standard library, `ruckig`, `backend.robot`, `backend.safety` | `backend.session`, `backend.core`, `backend.api` |
| `backend.session`, `backend.core` | the layers below them | `backend.api` |
| `backend.api` | everything below it | — |
| `tests` | everything | — |

Two rules carry most of the weight:

- **The fake robot never imports the client, and the client never imports the fake robot.** The
  fake robot builds feedback packets from its own layout table and parses commands with its own
  parser. Only tests see both.
- **`backend.robot` and the preflight tool are standard library only.** The first visit to the
  bench needs nothing but Python.

## 4. Threading model (overview)

Milestone 1 code is single-threaded on the client side: the preflight tool does one thing at a time
on one thread. The classes in `backend.robot` are **not** thread-safe; one thread owns each object.

From M2 the server runs these threads per robot (details in `core.md` and `motion.md`):

| Thread | Owns | Rule |
|---|---|---|
| Feedback reader | the 30004 socket | decodes every packet, publishes an immutable snapshot by reference swap |
| Dashboard worker | the 29999 socket | serialises requests; Stop-class requests jump the queue |
| Motion loop | the 30003 socket | ticks every 30 ms; the heartbeat watchdog lives here |
| Supervisor | nothing | connection management, alarm refresh, idle timer |
| asyncio event loop | HTTP and WebSocket | never blocks on robot I/O |

Rules that hold from M1 on:

- A socket is used by exactly one thread.
- Records passed between threads are immutable (`@dataclass(frozen=True)`), handed over by
  reference or through a bounded queue.
- Control threads do no file, JSON or DNS work.

## 5. Conventions

**Language and platform**

- Python 3.14 exactly. Code runs unchanged on Windows and Linux.
- No use of `fcntl`, `termios`, `signal.SIGALRM`, `select.poll`, `os.fork`, or anything else that
  exists on only one of the two platforms, outside a clearly named platform module.
- Paths are `pathlib.Path`. Files are opened with an explicit `encoding="utf-8"` and, for text
  written by us, `newline="\n"`.
- **Console output is ASCII only.** A Windows console may not be able to print other characters.
  Write `deg`, not the degree sign; `+/-`, not the plus-minus sign.

**Time**

- Intervals, deadlines and timestamps for ordering use `time.perf_counter_ns()` (or
  `time.perf_counter()`). Never `time.monotonic()` or `time.time()` for these: before Python 3.13
  `time.monotonic()` ticks only every 15.6 ms on Windows, and `time.time()` jumps when the clock is
  set.
- Wall-clock time (`datetime.now(timezone.utc)`) is used only to label things for people: file
  names, report headers.
- A timeout is a deadline computed once (`start + timeout`), not a per-call socket timeout repeated
  in a loop.

**Names and types**

- Units go in names: `_deg`, `_deg_s`, `_mm`, `_mm_s`, `_s`, `_ms`, `_ns`, `_kg`, `_hz`.
  A bare `timeout` or `angle` is a defect.
- Joint vectors are `tuple[float, float, float, float, float, float]` in degrees, J1 first. Poses on
  the wire are six floats `(x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg)`.
- Every public function, method and attribute has type hints. Records are frozen dataclasses with
  `slots=True` where they are created at packet rate.
- Modules list their public names in `__all__`.
- No module-level mutable state. Constants are upper-case.
- Library code never calls `print` and never configures logging. Command-line tools do both.

**Numbers on the wire**

- Numbers are sent in fixed notation, never with an exponent. `protocol.md` section 3.4 gives the
  exact rule.
- Received numbers are parsed with `float()`; `nan` and `inf` are rejected as malformed.

## 6. Errors

Each layer has one exception hierarchy with a single base class. `backend.robot` uses the one
below, defined in `backend/robot/errors.py`. The exact attributes are in `docs/tasks/M1-phase0.md`.

```
RobotError
├── TransportError                 a socket-level problem
│   ├── ConnectFailed              could not open the TCP connection
│   ├── ConnectionClosed           the peer closed the connection
│   ├── ReplyTimeout               no complete reply before the deadline
│   └── StreamStalled              the feedback stream sent nothing before the deadline
├── ProtocolError                  the peer sent something this specification does not allow
│   ├── MalformedReply
│   ├── EchoMismatch
│   └── FeedbackFormatError
├── CommandRejected                the controller answered with a non-zero ErrorID
├── NotInTcpMode                   the controller refuses TCP control (either observed form)
├── CommandNotAllowed              the command is outside the client's allow-list; nothing was sent
└── AlarmTableError                the vendor alarm tables could not be read
```

Rules:

- Never `except:` and never `except Exception: pass`. Catch the narrowest class that the code can
  actually handle.
- `OSError` from a socket is caught at the transport boundary and re-raised as a `TransportError`
  subclass with the host, port and the original error chained (`raise ... from exc`).
- An exception message is one sentence a person at the bench can act on. It names the host and
  port, or the command, that failed. It never contains a traceback or a Python type name.
- After any `TransportError` or `ProtocolError` the connection that raised it is closed. The caller
  reconnects; it never continues on a connection whose framing is in doubt.
- Command-line tools turn every expected failure into a message and an exit code. A traceback on
  the console is a defect; unexpected errors are written to the diagnostics file instead.

## 7. Logging

- Standard library `logging`. Logger names are `cr3.<package>.<module>`, for example
  `cr3.robot.transport`.
- Library code logs and never configures handlers. Tools and the server configure them.
- Every exchange on the dashboard port is logged at `DEBUG` with the command, the reply text, and
  the duration in milliseconds. Connection events are `INFO`. Anything a person must act on is
  `WARNING` or above.
- Log calls use lazy formatting (`log.debug("sent %s", command)`), and structured values go in
  `extra=` so the server can later emit JSON lines.
- Log text is ASCII.

## 8. Glossary

| Term | Meaning |
|---|---|
| Controller | The robot's control box at `192.168.5.11`. It is the TCP server for all three ports. |
| Dashboard port | TCP 29999. Text commands for settings and queries. |
| Motion port | TCP 30003. Text commands that move the robot. This project sends only `ServoJ` on it. |
| Feedback port | TCP 30004. The controller pushes one 1440-byte status packet every 8 ms. |
| TCP mode | "TCP/IP secondary development mode", switched on in DobotStudio Pro. Outside it the controller refuses dashboard commands. |
| Immediate / queue command | Vendor terms. An immediate command runs at once and its reply reports the result. A queue command is accepted at once and runs later, in order. |
| Echo | The copy of the request that the controller appends to its reply. |
| Flange | The mounting face at the end of the arm; the last link of the URDF. |
| Tool frame | A coordinate frame fixed to the flange. Index 0 is the flange itself. Ten indices exist (0–9). |
| User frame | A coordinate frame fixed in the workspace. Index 0 is the robot base. Ten indices exist (0–9). |
| TCP (tool centre point) | The origin of the active tool frame. Reported poses are of this point in the active user frame. |
| Pose | Six numbers: `x, y, z` in mm and `rx, ry, rz` in degrees. |
| Fake robot | The simulator in `backend/sim/`. It speaks the real protocol on localhost. |
| Preflight | The Phase 0 command-line tool. It only reads. |
| Allow-list | The set of commands a client is permitted to send. Anything else is refused before the socket is touched. |
| Phase lock | The server-side rule that a real robot only gets the capabilities of phases already passed on it, plus the next one. |
| Diagnostics zip | The single file a tool writes for the user to upload by hand. |
