# The Dobot V3 TCP protocol as this project uses it

This is the single description of the wire that both the client (`backend/robot/`, implementer)
and the fake robot (`backend/sim/`, tester) are built from. Evidence tags are explained in
`README.md` section 2. "The guide" is `.vendor_docs/v3_guide_en.txt`.

Contents: 1 scope · 2 ports · 3 text channels · 4 dashboard commands · 5 motion port ·
6 feedback packet · 7 robot modes · 8 robot types · 9 alarms · 10 gripper · 11 disagreements and rules

## 1. Scope

The controller is a TCP server. This project is always the client. Controller version 3.5.8 is
assumed (reported; Phase 0). The guide requires 3.5.1.19 or later for TCP control, 3.5.2 for the
separate feedback ports and for `GetErrorID`, 3.5.5 for the optional `ServoJ` parameters, and 3.5.7
for `GetTerminal485` (vendor).

Only the commands in sections 4 and 5 are ever sent. Section 4.6 lists commands the controller
knows that this project must never send.

## 2. Ports

| Port | Name | Direction | Content | Used from |
|---|---|---|---|---|
| 29999 | dashboard | request / reply | ASCII text commands | Phase 0 |
| 30003 | motion | request (reply optional) | ASCII text commands; this project sends only `ServoJ` | Phase 3 |
| 30004 | feedback | controller pushes | one 1440-byte binary packet every 8 ms | Phase 0 |
| 30005 | feedback, slow | controller pushes | the same packet every 200 ms | never |
| 30006 | feedback, configurable | controller pushes | the same packet, 50 ms by default | never |
| 22 | controller SSH | — | — | never; do not connect |

All verified open on this robot except 30006 (vendor). How many clients each port accepts at once
is not documented; Phase 0 measures it for 29999 and 30004 (see `preflight.md`, checks C10, C11).

## 3. Text channels (ports 29999 and 30003)

### 3.1 Requests

A request is `Name(arg1,arg2,...,argN)` encoded as ASCII:

- no spaces anywhere, no terminator, no newline. The message is complete at its closing bracket
  (vendor).
- `Name` is sent exactly as spelled in section 4. The controller ignores case (vendor); the client
  never relies on that.
- One request is outstanding per connection. The next request is not sent until the reply to the
  previous one has been read or the connection has been closed.

The controller also accepts a request followed by a newline (verified: earlier manual tests sent
one). The fake robot must therefore ignore ASCII whitespace (space, tab, CR, LF) before a command
name and after a closing bracket. The client sends none.

### 3.2 Replies

A reply is ASCII text terminated by a semicolon:

```
ErrorID,{values},Echo;
```

Verified examples (the complete bytes of each reply, with nothing after the semicolon):

```
0,{4},RobotMode();
0,{[[],[],[],[],[],[],[]]},GetErrorID();
0,{106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039},GetAngle();
0,{209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051},GetPose();
```

A **frame** is everything up to, but not including, the first `;`. The client reads bytes until it
has a frame, decodes it as Latin-1 (every byte maps to one character, so decoding cannot fail and
nothing is lost), and parses it with this algorithm. Any deviation raises `MalformedReply`.

1. Strip ASCII whitespace from both ends of the frame. An empty frame is malformed.
2. Read the **ErrorID**: the longest prefix matching `-?[0-9]+`. Skip whitespace. The next character
   must be `,`.
3. Skip whitespace. The next character must be `{`. Find the matching `}` by counting brace depth
   (a `{` adds one, a `}` removes one; the match is where depth returns to zero). The **body** is the
   text between them with whitespace stripped from both ends. It may be empty.
4. Skip whitespace. If nothing is left, the **echo** is the empty string. Otherwise the next
   character must be `,`, and the echo is the rest with whitespace stripped from both ends.
5. The frame must be at most 65,536 bytes. A connection that sends more without a `;` is malformed.

Brace counting matters because an echo can contain braces: the echo of `InverseSolution` contains
its `{j1,...,j6}` argument.

Bytes that arrive after the `;` belong to the next read. The client skips leading whitespace before
a frame, so a controller that appends CR LF after the semicolon (not observed, not excluded) is
handled.

**Values.** The body is split on commas that are at depth zero of both `{}` and `[]`. Each part has
its whitespace stripped. Numeric parts are parsed with `float()`; `nan`, `inf` and anything
`float()` rejects are malformed. A command's section says how many values it returns; any other
count is malformed.

### 3.3 Echo

The guide says the echo is "the content delivered". All four verified replies echo the request
exactly. Whether the controller ever re-formats numbers or changes case in the echo is not known
(decision; Phase 0 records every echo). The client classifies each echo:

| Class | Condition | Client action |
|---|---|---|
| `EXACT` | echo equals the request after removing all ASCII whitespace from both | accept |
| `NAME_ONLY` | not exact, but the text before the first `(` is equal ignoring case | accept, and record `echo_exact = false` |
| `MISSING` | echo is empty | accept only if ErrorID is non-zero; with ErrorID 0 it is `MalformedReply` |
| `MISMATCH` | anything else | raise `EchoMismatch` and close the connection |

A mismatch means a reply was paired with the wrong request, which can only happen after a lost or
late reply. Closing the connection is the resynchronisation.

### 3.4 Number formatting in requests

| Kind | Format | Examples |
|---|---|---|
| angle (deg), length (mm), mass (kg) | fixed notation, exactly six decimals: `format(v, ".6f")` | `106.075073`, `-0.500000`, `60.000000` |
| integer (index, count, address, flag) | decimal, no sign unless negative | `0`, `1`, `259` |
| `ServoJ` `t` | `format(v, ".3f")` | `0.100` |
| `ServoJ` `lookahead_time`, `gain` | `format(v, ".1f")` | `50.0`, `500.0` |

Rules: never an exponent; a value that formats as `-0.000000` is sent as `0.000000`; a non-finite
value is a programming error (`ValueError`) and nothing is sent.

### 3.5 Error IDs

| ErrorID | Meaning | Tag |
|---|---|---|
| `0` | command received successfully | vendor |
| `-1` | "Fail to get": failed to receive or execute | vendor |
| `-2` with body `not tcp mode or system is starting` | the controller is not in TCP mode | reported |
| `-10000` | the command does not exist | vendor |
| `-20000` | wrong number of parameters | vendor |
| `-3000k` | the type of parameter *k* is wrong (`-30001` first parameter, `-30002` second, ...) | vendor |
| `-4000k` | the range of parameter *k* is wrong | vendor |

ErrorID 0 means the command was **accepted**. For immediate commands the values are the result. For
queue commands it says nothing about whether the motion has happened; that is read from the
feedback stream.

Any non-zero ErrorID raises `CommandRejected(error_id, body, command)`, except the not-in-TCP-mode
case (section 3.7).

### 3.6 Timeouts

| What | Value |
|---|---|
| TCP connect | 3.0 s |
| reply to a read-only query (section 4.1) | 2.0 s |
| reply to `PowerOn()` | 15.0 s (decision; the guide says powering on takes about 10 s and does not say when the reply is sent) |
| reply to `EnableRobot(...)` | 8.0 s (decision, BOARD.md ruling 208; observed on the robot: an arm that was disabled sent no reply within 2.0 s and its enable flag came 3.8 s after the command; an arm already enabled replied after 1.2 s. It stays below the 10 s of the `enable` operation, `core.md` 7.4, so that a robot that never answers still ends the operation `link_lost` and not `timeout`) |
| reply to any other dashboard command | 2.0 s |
| reply to a Modbus command (section 4.4) | 1.0 s |
| feedback: first byte after connecting | 1.0 s |
| feedback: gap between bytes afterwards | 0.25 s is a stall (the nominal gap is 8 ms) |

A timeout is a deadline measured from the moment the request was sent. When it passes, the client
raises `ReplyTimeout`, carrying whatever bytes had arrived, and closes the connection.

### 3.7 "Not in TCP mode": two forms

When the controller has not been switched to TCP/IP mode in DobotStudio Pro, or another program
holds control, the dashboard port has been seen to behave in two ways. The client must recognise
both and raise `NotInTcpMode`.

| Form | What happens on the wire | Tag | How the client recognises it |
|---|---|---|---|
| A, "closed" | the TCP connection is accepted and then closed by the controller without sending anything | verified | `ConnectionClosed` with no bytes received, on the **first** request after connecting |
| B, "error reply" | the controller answers with ErrorID `-2` and the body `not tcp mode or system is starting` | reported | the received text contains `not tcp mode`, ignoring case |

For form B it is not known whether an echo and a terminating `;` follow the body. The client
therefore checks the received text for `not tcp mode` in three places: in a parsed reply's body, in
the bytes carried by a `ReplyTimeout`, and in the bytes carried by a `ConnectionClosed`.

A closed connection on a later request (not the first) is an ordinary `ConnectionClosed`.

## 4. Dashboard commands (port 29999)

"Type" is the guide's classification. "From" is the phase whose code first sends the command.
In the syntax column, `<x>` is a placeholder formatted by the rules of section 3.4.

### 4.1 Read-only queries (Phase 0)

These seven are the whole allow-list of the preflight tool (`preflight.md` section 3). None of them
changes anything on the robot (vendor: all are in the guide's "calculating and obtaining" group or
are plain getters).

| Request | Reply body | Type | Tag |
|---|---|---|---|
| `RobotMode()` | one integer, the robot mode (section 7) | immediate | verified |
| `GetAngle()` | six numbers: J1..J6 in deg | immediate | verified |
| `GetPose()` | six numbers: x, y, z in mm; rx, ry, rz in deg; in the global user and tool frames | immediate | verified |
| `GetErrorID()` | seven bracketed lists (section 9.1) | immediate | verified (empty case) |
| `PositiveSolution(<j1>,<j2>,<j3>,<j4>,<j5>,<j6>,<user>,<tool>)` | six numbers: the pose of tool frame `<tool>` in user frame `<user>` for those joint angles | immediate | vendor |
| `InverseSolution(<x>,<y>,<z>,<rx>,<ry>,<rz>,<user>,<tool>,1,{<j1>,<j2>,<j3>,<j4>,<j5>,<j6>})` | six numbers: the joint angles for that pose that are nearest to the given joint angles | immediate | vendor |
| `GetTerminal485()` | three values: baud rate (integer), parity (a letter, `N` for none), stop bits (integer) | immediate | vendor |

Notes:

- `GetPose` also has the form `GetPose(User=<user>,Tool=<tool>)` (vendor). The preflight sends only
  `GetPose()`.
- `PositiveSolution` and `InverseSolution` only compute; nothing moves (vendor). `<user>` and
  `<tool>` are frame indices 0–9.
- `InverseSolution` has optional ninth and tenth parameters, `isJointNear` and `JointNear`. With
  `isJointNear` absent or 0 the controller picks the solution nearest the arm's current angles; with
  1 it picks the one nearest `JointNear` (vendor). **This project always sends the ten-parameter
  form with `isJointNear` = 1**, so a result never depends on where the arm happens to be.
- What `InverseSolution` does for a pose that has no solution is not documented: a non-zero ErrorID
  is certain, but whether it also raises controller alarm 17 ("Inverse kinematics error with no
  solution") is unknown (`PLAN.md` open question 5). Clients treat any non-zero ErrorID as
  `CommandRejected`. The preflight never asks for a pose that might have no solution.
- `GetTerminal485` needs controller 3.5.7. On an older controller the reply is ErrorID `-10000`.
- The guide writes the `GetTerminal485` body with spaces after the commas (`{baudRate, parityBit,
  stopBit}`). Parsers strip whitespace around every value, so both spellings are accepted.

### 4.2 Power, enable and alarms (Phase 2)

| Request | Reply body | Type | Semantics | Tag |
|---|---|---|---|---|
| `PowerOn()` | empty | immediate | Powers the arm on. Takes about 10 s. Nothing else may be commanded until feedback shows the arm has left modes 3 and 1. | vendor |
| `EnableRobot()` | empty | immediate | Enables without setting a load; the controller keeps the load set in DobotStudio Pro. | vendor |
| `EnableRobot(<load_kg>,<cx_mm>,<cy_mm>,<cz_mm>)` | empty | immediate | Enables and sets the load mass and its centre of mass. Load must not exceed the model's rating (3 kg for a CR3); offsets are within +/-500 mm. | vendor |
| `DisableRobot()` | empty | immediate | Disables; the brakes engage. | vendor |
| `ClearError()` | empty | immediate | Clears alarms. Some alarms return until their cause is removed. `EnableRobot` must be sent again before motion. | vendor |
| `ResetRobot()` | empty | immediate | Stops the robot and clears the command queue. Second rung of the Stop escalation. | vendor |
| `Continue()` | empty | immediate | Resumes a paused queue. Sent when feedback shows the queue is not running. | vendor |

Rules the client follows:

- `EnableRobot` is sent once in every server session before any motion, even if feedback already
  shows the arm enabled (vendor: "each time you enter TCP mode, call this command once even if the
  robot arm is enabled").
- `EnableRobot` during motion stops the motion (vendor). It is never sent while the motion loop is
  streaming.
- `EnableRobot` resets the global speed ratio to the value set in DobotStudio Pro (vendor). This
  project never sets the ratio; it only reads it from feedback.
- The guide also allows a one-parameter form `EnableRobot(<load_kg>)`. This project does not send it.
- `DisableRobot` can make the controller close the connection without replying (reported; Phase 2).
  For this one command a `ConnectionClosed` or `ReplyTimeout` is not a failure by itself: the client
  reconnects and decides from feedback (`enable_status` becomes 0 within 5 s) whether it worked.
  The operator's `disable` is never written a second time for it. The `DisableRobot()` of the
  Stop sequence follows the rule of all Stop commands (`core.md` 4.4, BOARD.md ruling 127): after
  a reply timeout it is not written again; after a closed connection it is written once more.
- The result of every command in this table is confirmed from the feedback stream, never from the
  reply alone.

### 4.3 Drag mode (Phase 4)

| Request | Reply body | Type | Semantics | Tag |
|---|---|---|---|---|
| `StartDrag()` | empty | immediate | Enters drag mode. Refused while there is an alarm. Needs controller 3.5.2. | vendor |
| `StopDrag()` | empty | immediate | Leaves drag mode. Refused while there is an alarm. Needs controller 3.5.2. | vendor |

Drag state is confirmed from feedback: the `drag_status` byte (offset 1027) and robot mode 6
(vendor: mode 6 is "drag mode").

What the guide does not say, and the first drag check of Phase 4 records (`gripper.md` 11):

- whether `StartDrag()` needs an enabled arm (assumed: yes) and what it answers otherwise;
- what `robot_mode`, `enable_status`, `running_status`, the queue flag and the speed ratio read in
  drag mode, at rest and while a hand moves the arm (assumed: mode 6, enabled 1, the rest
  unchanged);
- how long after each command the feedback changes, and whether the arm moves at either;
- what `ResetRobot()`, `DisableRobot()` and an alarm do to an arm in drag mode (not provoked).

`SetCollideDrag(status)` forces drag mode on or off even in the error state (vendor). This project
never sends it (section 4.6).

### 4.4 Modbus (Phase 4, gripper)

The controller acts as a Modbus master towards a device on the arm's flange RS485 port. These
commands are sent on 29999 like any other. Addresses and values are decimal on the wire.

| Request | Reply body | Type | Semantics | Tag |
|---|---|---|---|---|
| `ModbusCreate(127.0.0.1,60000,<slave_id>,1)` | one integer: the master index, 0–4 | immediate | `ModbusCreate(ip,port,slave_id,isRTU)`: creates a master and connects it to a slave. An `ip` of `127.0.0.1` means the controller's local Modbus slave; `isRTU` 1 means Modbus RTU. `ModbusCreate(127.0.0.1,60000,1,1)` is the guide's own example ("port: 60000, slave ID: 1"). ErrorID `-1` if the master cannot be created. At most five masters exist. Needs controller 3.5.2. | vendor |
| `ModbusClose(<index>)` | empty | immediate | "Disconnect with Modbus slave and release the master." | vendor |
| `GetHoldRegs(<index>,<addr>,<count>,U16)` | `<count>` integers | immediate | Reads 1–4 holding registers. The fourth parameter is optional in the guide (absent or `U16`: unsigned 16-bit; also `U32`, `F32`, `F64`). | vendor |
| `SetHoldRegs(<index>,<addr>,<count>,{<v1>,...},U16)` | empty | immediate | Writes 1–4 holding registers. The value list is in braces; the type is optional as above. | vendor |

- The first argument of `ModbusCreate` is sent as the literal text `127.0.0.1`. **This project
  always sends the four-parameter form with `isRTU` 1, and always sends `U16`** (decision), and
  uses none of the controller's other Modbus commands (`GetInBits`, `GetInRegs`, `GetCoils`,
  `SetCoils`).
- A master that is never closed stays allocated in the controller (the guide describes no automatic
  release). A crashed client therefore leaks one of five. That a master outlives the dashboard
  connection that made it is assumed, not stated by the guide (Phase 4 records it).
- The guide does not say that the local port 60000 is the flange RS485 port, nor whether the
  flange's 24 V supply needs switching on; the user has seen this gripper operate on this arm
  (`PLAN.md` section 2). Phase 0 reads the port's settings with `GetTerminal485()`; this project
  never sends `SetTerminal485`.
- What the controller returns when the gripper does not answer, and after how long, is not
  documented (decision: any non-zero ErrorID is a rejected exchange and a reply timeout a timeout,
  `gripper.md` 4; Phase 4 records it).

### 4.5 Commands used only by the fake robot's control API

None. The fake robot is controlled in-process (see `fake-robot.md`), never through extra commands.

### 4.6 Commands this project never sends

The controller knows these. No code path in this project may emit them. A test scans the client
sources for their names.

`EmergencyStop`, `SpeedFactor`, `MoveJog`, `MovJ`, `MovL`, `JointMovJ`, `MovLIO`, `MovJIO`, `Arc`,
`Circle`, `ServoP`, `RelMovJTool`, `RelMovLTool`, `RelMovJUser`, `RelMovLUser`, `RelJointMovJ`,
`StartTrace`, `StartPath`, `Sync`, `Pause`, `BrakeControl`, `SetCollideDrag`, `SetSafeSkin`,
`SetCollisionLevel`, `Wait`, `User`, `Tool`, `SetUser`, `SetTool`, `CalcUser`, `CalcTool`,
`PayLoad`, `LoadSwitch`, `AccJ`, `AccL`, `SpeedJ`, `SpeedL`, `CP`, `SetArmOrientation`, `TCPSpeed`,
`TCPSpeedEnd`, `RunScript`, `StopScript`, `PauseScript`, `ContinueScript`, `DO`, `DOExecute`,
`DOGroup`, `ToolDO`, `ToolDOExecute`, `AO`, `AOExecute`, `SetTerminal485`, `SetCoils`,
`HandleTrajPoints`, `PalletCreate`.

`MovL`, `RelMovLUser` and `RelMovLTool` belong to the straight-line fallback that is not built
(`PLAN.md` decision 32). `EmergencyStop` cuts power and is not this project's Stop.

## 5. Motion port (30003)

The only command sent on 30003 is `ServoJ`. It first appears in Phase 3; its behaviour in the loop
is specified in `motion.md`. The wire format is fixed here.

```
ServoJ(<j1>,<j2>,<j3>,<j4>,<j5>,<j6>,t=<t>,lookahead_time=<lookahead>,gain=<gain>)
```

Example: `ServoJ(106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039,t=0.100,lookahead_time=50.0,gain=500.0)`

| Parameter | Range | Default | Meaning | Tag |
|---|---|---|---|---|
| `j1`..`j6` | — | — | target joint angles, deg | vendor |
| `t` | 0.02 – 3600.0 s | 0.1 | running time of the point | vendor |
| `lookahead_time` | 20.0 – 100.0 | 50 | acts like the D term of a PID loop | vendor |
| `gain` | 200.0 – 1000.0 | 500 | acts like the P term | vendor |

- It is meant to be called every 30 ms (33 Hz); the guide's own example sends `t=0.1` every 30 ms.
- A new `ServoJ` replaces the previous target.
- From controller 3.5.5 it ignores the global speed ratio (vendor).
- A target far from the current position with a small `t` can raise a servo error or shut the arm
  down (vendor). The host must limit how far a target is from the measured position.
- **Reply: disputed.** The guide lists "Return: None". Prior work on this arm read a reply of the
  usual `0,{},ServoJ(...);` form (reported; Phase 3). **Rule: the client never waits for a `ServoJ`
  reply.** After each send it reads whatever bytes are available without blocking, splits them into
  frames, and treats a frame with a non-zero ErrorID as a fault. Silence is not an error.

## 6. Feedback packet (port 30004)

### 6.1 Framing and validity

The controller pushes packets without being asked. Each packet is exactly 1440 bytes, little-endian
(vendor, verified). There is no length prefix beyond the first field and no checksum. A packet is
**valid** if and only if:

- `message_size` (uint16 at offset 0) equals 1440, and
- `test_value` (uint64 at offset 48) equals `0x0123456789ABCDEF`, which on the wire is the byte
  sequence `EF CD AB 89 67 45 23 01`.

A reader must never use the fields of an invalid packet.

### 6.2 Layout

Every byte of the packet appears in exactly one row. "Field" is the attribute name of the decoded
record. Rows in italics are padding that is not decoded. The table was checked against the vendor
SDK's `MyType` (`third_party/dobot/python-sdk-v3/dobot_api.py`): all 75 SDK fields match in offset
and size. The whole packet is described by the `struct` format

```
<H6xQQQQ8xQ8xd8xddd8x8x24x24x24x6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d6d4bBBBBBBBBBBBBBBBBBBBBBBBBBB82x6ddddd6d6dd6d4d4d24x
```

whose size is exactly 1440.

| Offset | Bytes | Type | Count | Field | Guide name | SDK name | Meaning |
|---:|---:|---|---:|---|---|---|---|
| 0 | 2 | uint16 | 1 | `message_size` | MessageSize | `len` (first 2 of its 8 bytes) | bytes; always 1440 |
| 2 | 6 | pad | 6 | *reserved_0002* | N/A (reserved, 3 x unsigned short) | `len` (remaining 6 bytes) | reserved |
| 8 | 8 | uint64 | 1 | `digital_inputs` | DigitalInputs | `digital_input_bits` | bit mask, see 6.3 |
| 16 | 8 | uint64 | 1 | `digital_outputs` | DigitalOutputs | `digital_output_bits` | bit mask, see 6.3 |
| 24 | 8 | uint64 | 1 | `robot_mode` | RobotMode | `robot_mode` | see section 7 |
| 32 | 8 | uint64 | 1 | `timestamp_ms` | TimeStamp | `time_stamp` | controller clock, Unix time in ms |
| 40 | 8 | pad | 8 | *reserved_0040* | N/A (reserved) | `time_stamp_reserve_bit` | reserved |
| 48 | 8 | uint64 | 1 | `test_value` | TestValue | `test_value` | always 0x0123456789ABCDEF |
| 56 | 8 | pad | 8 | *reserved_0056* | N/A (reserved) | `test_value_keep_bit` | reserved |
| 64 | 8 | float64 | 1 | `speed_scaling` | SpeedScaling | `speed_scaling` | global speed ratio, percent |
| 72 | 8 | pad | 8 | *reserved_0072* | (row lost at a page break in the guide) | `linear_momentum_norm` | reserved; not decoded |
| 80 | 8 | float64 | 1 | `v_main` | VMain | `v_main` | control board voltage, V (not supported by CCBOX) |
| 88 | 8 | float64 | 1 | `v_robot` | VRobot | `v_robot` | robot voltage, V (not supported by CCBOX) |
| 96 | 8 | float64 | 1 | `i_robot` | IRobot | `i_robot` | robot current, A (not supported by CCBOX) |
| 104 | 8 | pad | 8 | *reserved_0104* | N/A (reserved) | `i_robot_keep_bit1` | reserved |
| 112 | 8 | pad | 8 | *reserved_0112* | N/A (reserved) | `i_robot_keep_bit2` | reserved |
| 120 | 24 | pad | 24 | *reserved_0120* | N/A (reserved, 3 doubles) | `tool_accelerometer_values` | reserved |
| 144 | 24 | pad | 24 | *reserved_0144* | N/A (reserved, 3 doubles) | `elbow_position` | reserved |
| 168 | 24 | pad | 24 | *reserved_0168* | N/A (reserved, 3 doubles) | `elbow_velocity` | reserved |
| 192 | 48 | float64 | 6 | `q_target_deg` | QTarget | `q_target` | target joint position, deg |
| 240 | 48 | float64 | 6 | `qd_target_deg_s` | QDTarget | `qd_target` | target joint speed, deg/s |
| 288 | 48 | float64 | 6 | `qdd_target_deg_s2` | QDDTarget | `qdd_target` | target joint acceleration, deg/s^2 |
| 336 | 48 | float64 | 6 | `i_target` | ITarget | `i_target` | target joint current (unit not stated) |
| 384 | 48 | float64 | 6 | `m_target` | MTarget | `m_target` | target joint torque (unit not stated) |
| 432 | 48 | float64 | 6 | `q_actual_deg` | QActual | `q_actual` | actual joint position, deg |
| 480 | 48 | float64 | 6 | `qd_actual_deg_s` | QDActual | `qd_actual` | actual joint speed, deg/s |
| 528 | 48 | float64 | 6 | `i_actual` | IActual | `i_actual` | actual joint current (unit not stated) |
| 576 | 48 | float64 | 6 | `tcp_sensor_force` | ActualTCPForce | `actual_TCP_force` | TCP force from a six-axis force sensor, if one is installed |
| 624 | 48 | float64 | 6 | `tool_vector_actual` | ToolVectorActual | `tool_vector_actual` | actual TCP pose: x, y, z in mm; rx, ry, rz in deg |
| 672 | 48 | float64 | 6 | `tcp_speed_actual` | TCPSpeedActual | `TCP_speed_actual` | actual TCP speed: mm/s and deg/s |
| 720 | 48 | float64 | 6 | `tcp_force_estimated` | TCPForce | `TCP_force` | TCP force calculated from joint currents |
| 768 | 48 | float64 | 6 | `tool_vector_target` | ToolVectorTarget | `Tool_vector_target` | target TCP pose: mm and deg |
| 816 | 48 | float64 | 6 | `tcp_speed_target` | TCPSpeedTarget | `TCP_speed_target` | target TCP speed: mm/s and deg/s |
| 864 | 48 | float64 | 6 | `motor_temperatures` | MotorTemperatures | `motor_temperatures` | joint temperature (deg C assumed) |
| 912 | 48 | float64 | 6 | `joint_modes` | JointModes | `joint_modes` | 8 = position mode, 10 = torque mode |
| 960 | 48 | float64 | 6 | `v_actual` | VActual | `v_actual` | joint voltage, V |
| 1008 | 4 | int8 | 4 | `hand_type` | HandType | `hand_type` | arm orientation: four signed values (the guide's `SetArmOrientation`) |
| 1012 | 1 | uint8 | 1 | `user_index` | User | `user` | index of the active (global) user frame |
| 1013 | 1 | uint8 | 1 | `tool_index` | Tool | `tool` | index of the active (global) tool frame |
| 1014 | 1 | uint8 | 1 | `run_queued_cmd` | RunQueuedCmd | `run_queued_cmd` | 1 = the algorithm queue is running |
| 1015 | 1 | uint8 | 1 | `pause_cmd_flag` | PauseCmdFlag | `pause_cmd_flag` | 1 = the algorithm queue is paused |
| 1016 | 1 | uint8 | 1 | `velocity_ratio` | VelocityRatio | `velocity_ratio` | joint speed ratio, 0–100 |
| 1017 | 1 | uint8 | 1 | `acceleration_ratio` | AccelerationRatio | `acceleration_ratio` | joint acceleration ratio, 0–100 |
| 1018 | 1 | uint8 | 1 | `jerk_ratio` | JerkRatio | `jerk_ratio` | joint jerk ratio, 0–100 |
| 1019 | 1 | uint8 | 1 | `xyz_velocity_ratio` | XYZVelocityRatio | `xyz_velocity_ratio` | Cartesian position speed ratio, 0–100 |
| 1020 | 1 | uint8 | 1 | `r_velocity_ratio` | RVelocityRatio | `r_velocity_ratio` | Cartesian posture speed ratio, 0–100 |
| 1021 | 1 | uint8 | 1 | `xyz_acceleration_ratio` | XYZAccelerationRatio | `xyz_acceleration_ratio` | Cartesian position acceleration ratio, 0–100 |
| 1022 | 1 | uint8 | 1 | `r_acceleration_ratio` | (name lost at a page break; described as "Cartesian posture acceleration ratio") | `r_acceleration_ratio` | Cartesian posture acceleration ratio, 0–100 |
| 1023 | 1 | uint8 | 1 | `xyz_jerk_ratio` | XYZJerkRatio | `xyz_jerk_ratio` | Cartesian position jerk ratio, 0–100 |
| 1024 | 1 | uint8 | 1 | `r_jerk_ratio` | RJerkRatio | `r_jerk_ratio` | Cartesian posture jerk ratio, 0–100 |
| 1025 | 1 | uint8 | 1 | `brake_status` | BrakeStatus | `brake_status` | bit mask per joint, see 6.4 |
| 1026 | 1 | uint8 | 1 | `enable_status` | EnableStatus | `enable_status` | 1 = robot enabled |
| 1027 | 1 | uint8 | 1 | `drag_status` | DragStatus | `drag_status` | 1 = robot in drag mode |
| 1028 | 1 | uint8 | 1 | `running_status` | RunningStatus | `running_status` | 1 = robot running (the guide's note says "drag status" again, a misprint) |
| 1029 | 1 | uint8 | 1 | `error_status` | ErrorStatus | `error_status` | 1 = robot has an alarm |
| 1030 | 1 | uint8 | 1 | `jog_status` | JogStatusCR | `jog_status` | 1 = robot jogging |
| 1031 | 1 | uint8 | 1 | `robot_type` | RobotType | `robot_type` | see section 8 |
| 1032 | 1 | uint8 | 1 | `drag_button_signal` | DragButtonSignal | `drag_button_signal` | end button: drag |
| 1033 | 1 | uint8 | 1 | `enable_button_signal` | EnableButtonSignal | `enable_button_signal` | end button: enable |
| 1034 | 1 | uint8 | 1 | `record_button_signal` | RecordButtonSignal | `record_button_signal` | end button: record |
| 1035 | 1 | uint8 | 1 | `reappear_button_signal` | ReappearButtonSignal | `reappear_button_signal` | end button: playback |
| 1036 | 1 | uint8 | 1 | `jaw_button_signal` | JawButtonSignal | `jaw_button_signal` | end button: gripper |
| 1037 | 1 | uint8 | 1 | `six_force_online` | SixForceOnline | `six_force_online` | 1 = six-axis force sensor online |
| 1038 | 82 | pad | 82 | *reserved_1038* | N/A (reserved) | `reserve2` | reserved |
| 1120 | 48 | float64 | 6 | `m_actual` | MActual[6] | `m_actual` | actual joint torque (unit not stated) |
| 1168 | 8 | float64 | 1 | `load_kg` | Load | `load` | end load, kg |
| 1176 | 8 | float64 | 1 | `center_x_mm` | CenterX | `center_x` | load eccentric distance X, mm |
| 1184 | 8 | float64 | 1 | `center_y_mm` | CenterY | `center_y` | load eccentric distance Y, mm |
| 1192 | 8 | float64 | 1 | `center_z_mm` | CenterZ | `center_z` | load eccentric distance Z, mm |
| 1200 | 48 | float64 | 6 | `user_frame` | User[6] | `user[6]` | definition of the active user frame: mm and deg |
| 1248 | 48 | float64 | 6 | `tool_frame` | Tool[6] | `tool[6]` | definition of the active tool frame: mm and deg |
| 1296 | 8 | float64 | 1 | `trace_index` | TraceIndex | `trace_index` | trajectory playback running index |
| 1304 | 48 | float64 | 6 | `six_force_value` | SixForceValue[6] | `six_force_value` | raw six-axis force values |
| 1352 | 32 | float64 | 4 | `target_quaternion` | TargetQuaternion[4] | `target_quaternion` | [qw, qx, qy, qz] target |
| 1384 | 32 | float64 | 4 | `actual_quaternion` | ActualQuaternion[4] | `actual_quaternion` | [qw, qx, qy, qz] actual |
| 1416 | 24 | pad | 24 | *reserved_1416* | N/A (reserved) | `reserve3` | reserved |

Decoding rules:

- Fields with Count 1 decode to `int` (integer types) or `float`. Fields with Count above 1 decode
  to a tuple of that length.
- The guide types the one-byte fields as `char` and the SDK as signed bytes. They are decoded as
  **unsigned**, except `hand_type`, which carries the values 1 and -1 and is decoded as signed
  (decision; Phase 0 prints the raw bytes).
- Cross-checked against dashboard replies on this robot (verified): `message_size`, `robot_mode`,
  `speed_scaling`, `q_actual_deg`, `tool_vector_actual`. Everything else is vendor.
- `tool_vector_actual` is assumed to be the pose of the active tool frame in the active user frame,
  the same thing `GetPose()` returns (verified equal once, with both indices presumably 0).
- Whether `actual_quaternion` is populated on this controller is not known (Phase 0, check C07).

### 6.3 Digital inputs and outputs

`digital_inputs` and `digital_outputs` are 64-bit masks. Terminal *n* (numbered from 1) is bit
*n − 1*, where bit 0 is the least significant bit of the byte at the lowest offset. A 1 means the
terminal has a signal. The guide's example: first byte `0x01`, second byte `0x02`, rest zero means
DI1 and DI10 are on (vendor).

### 6.4 BrakeStatus

One bit per joint: bit 0 is J6, bit 1 J5, bit 2 J4, bit 3 J3, bit 4 J2, bit 5 J1; bits 6 and 7 are
reserved (vendor). A 1 means the joint's brake is "switched on".

**Polarity caution.** In this guide "brake switched on" means **released**: robot mode 2 is
`BRAKE_OPEN`, described as "brake switched on", and `BrakeControl(axis,1)` is "switch on brake
(joints can be dragged)". So a set bit is taken to mean the joint is free to move, and the expected
values are `0x00` with the arm disabled and `0x3F` with it enabled (decision; Phase 0 prints the
byte disabled, Phase 2 prints it enabled). No logic may depend on this byte until that is confirmed;
it is display only.

### 6.5 Resynchronising a byte stream

TCP delivers a byte stream, not packets, and a reader can start in the middle of a packet. The
reader keeps a buffer and applies this algorithm after appending each chunk it receives. `PATTERN`
is the eight test-value bytes; `N` is 1440.

```
loop:
    if len(buffer) < N: stop (wait for more bytes)
    if buffer[0:N] is valid (6.1):
        emit buffer[0:N]; delete the first N bytes; continue
    # misaligned
    k = index of the first PATTERN at a position >= 49 in the buffer, or none
    if none:
        delete all but the last 55 bytes of the buffer; count them as discarded; stop
    delete the first (k - 48) bytes; count them as discarded; count one resync event; continue
```

- Positions below 49 are skipped in the search because a pattern at position 48 belongs to the
  invalid packet at position 0 (its size field is wrong), and one below 48 has no room for a header.
- Keeping the last 55 bytes (47 header bytes before the pattern plus 7 pattern bytes plus one)
  ensures a pattern split across two chunks is not lost.
- After a deletion the loop re-checks validity at position 0, so a false pattern inside payload
  data costs one more round, never a wrong packet.
- A "resync event" is counted once per deletion that follows a pattern match. Bytes deleted before
  the first valid packet of a connection are reported separately from bytes deleted later.

The emitted packets are identical however the stream is split into chunks.

### 6.6 Timing

- Nominal period: 8 ms, so 125 packets per second (vendor, verified approximately).
- `timestamp_ms` is the controller's own clock as Unix milliseconds (vendor). The controller's clock
  may be wrong, so only differences between packets are used. Consecutive packets are expected to
  differ by 8.
- If a reader falls behind, the kernel and the controller buffer packets, and the reader then
  receives old packets quickly. A packet's age is therefore **not** given by when it was received.
  A reader that needs the current state must read until no more bytes are immediately available and
  use the newest packet. (The server's stricter freshness rule is in `core.md`.)

## 7. Robot modes (vendor; 4 and 5 verified)

| Value | Vendor name | Meaning | Short name used in this project |
|---:|---|---|---|
| 1 | `ROBOT_MODE_INIT` | initialising | `init` |
| 2 | `ROBOT_MODE_BRAKE_OPEN` | brake switched on (released) | `brake_open` |
| 3 | `ROBOT_MODE_POWER_STATUS` | powered off | `powered_off` |
| 4 | `ROBOT_MODE_DISABLED` | disabled, brakes engaged | `disabled` |
| 5 | `ROBOT_MODE_ENABLE` | enabled and idle | `enabled` |
| 6 | `ROBOT_MODE_BACKDRIVE` | drag mode | `drag` |
| 7 | `ROBOT_MODE_RUNNING` | running: executing motion, a trajectory or a project | `running` |
| 8 | `ROBOT_MODE_RECORDING` | trajectory recording | `recording` |
| 9 | `ROBOT_MODE_ERROR` | there are uncleared alarms; highest priority, reported whatever else is true | `error` |
| 10 | `ROBOT_MODE_PAUSE` | paused | `paused` |
| 11 | `ROBOT_MODE_JOG` | jogging | `jog` |

Any other value is shown as `unknown (<value>)` and treated as not ready for anything.

## 8. Robot types (vendor)

| Value | Model | Value | Model | Value | Model |
|---:|---|---:|---|---:|---|
| 3 | CR3 | 1 | MG400 | 113 | CR3V2 |
| 31 | CR3L | 2 | M1 Pro | 115 | CR5V2 |
| 5 | CR5 | 101 | Nova 2 | 117 | CR7V2 |
| 7 | CR7 | 103 | Nova 5 | 120 | CR10V2 |
| 10 | CR10 | | | 122 | CR12V2 |
| 12 | CR12 | | | 126 | CR16V2 |
| 16 | CR16 | | | | |

This robot is expected to report 3 (reported; Phase 0). Any other value is shown as
`unknown (<value>)`.

## 9. Alarms

### 9.1 `GetErrorID` reply

The body is one outer list holding exactly seven inner lists of integers:

```
[[c1,c2,...],[s1...],[s2...],[s3...],[s4...],[s5...],[s6...]]
```

- The first list is the controller's alarms. The next six are the servo alarms of J1 to J6 in order.
- An empty list `[]` means none. The verified no-alarm reply is `[[],[],[],[],[],[],[]]`, with no
  spaces.
- The guide prints the format with a space after some commas. Parsers ignore whitespace anywhere in
  the body.
- In the controller list, `-2` means a collision was detected and `-3` a SafeSkin collision. Every
  other value is an id in the controller alarm table.
- A body that is not exactly seven lists of integers is malformed.

### 9.2 Vendor alarm tables

`third_party/dobot/python-sdk-v3/alarm_controller.json` and `alarm_servo.json` are UTF-8 JSON
without a byte-order mark. Each is a list of objects:

```json
{"id": 17, "level": 5,
 "en":    {"description": "...", "cause": "...", "solution": "..."},
 "zh_CN": {"description": "...", "cause": "...", "solution": "..."}}
```

Facts about the files as shipped (checked):

- `alarm_controller.json` has 572 entries, 569 distinct ids. Ids 42688, 42689 and 42690 each appear
  twice with identical text. The first occurrence is used.
- `alarm_servo.json` has 88 entries, all ids distinct.
- The two tables are separate namespaces: 32 ids exist in both with different meanings. An id from
  the first `GetErrorID` list is looked up in the controller table only; an id from a servo list in
  the servo table only.
- `level` is 0 or 5 in the controller table and 0, 1 or 5 in the servo table. Its meaning is not
  documented; it is shown as a number.
- Controller ids 64–75 are the joint limit alarms: `64 + 2 * (joint - 1)` is the positive limit of
  that joint and one more is its negative limit ("Positive limit alarm of Joint1" is 64, "Negative
  limit alarm of Joint6" is 75).
- Controller id 17 is "Inverse kinematics error with no solution".

Only the `en` text is used. An id not in its table is shown as `unknown alarm <id>`.

## 10. Gripper: DH Robotics AG-105-145 (Phase 4)

Source: `.vendor_docs/ag145.txt`, the maker's *AG-145 Short Manual v2.1 (Modbus-RTU)* (vendor).

- Modbus RTU, slave address 1, 115200 baud, 8 data bits, no parity, 1 stop bit by default.
- Reached through the controller's Modbus commands (section 4.4). The user has seen this gripper
  operate on this arm from DobotStudio Pro and from other software.
- "The gripper needs to be initialized before control." Until then it ignores position commands.

| Register | Hex | Decimal | Access | Meaning |
|---|---|---:|---|---|
| Initialise | `0x0100` | 256 | write, read | Write 1 to initialise in the configured direction (the fingers move to the minimal or the maximum position); write 165 (`0xA5`) for a full initialise that finds both ends. Reads 1 while initialising; reads 0 both before and after ("if gripper need to be initialized or have initialized, this register value is 0"). |
| Force | `0x0101` | 257 | write, read | Closing force, 20–100 (percent). |
| Position | `0x0103` | 259 | write, read | Reference position, 0–1000 (per mille). The jaws start moving at once. |
| Initialisation state | `0x0200` | 512 | read | 0 = not initialised, 1 = initialised. |
| Gripper state | `0x0201` | 513 | read | 0 = in motion; 1 = at the reference position (no object detected, or it was dropped); 2 = stopped on an object (object caught); 3 = at the reference position because a caught object was lost (object dropped). |
| Current position | `0x0202` | 514 | read | Actual position, 0–1000 (per mille). |
| Save parameters | `0x0300` | 768 | write | Writing 1 saves to flash; takes 1–2 s during which the gripper answers nothing. **Never written by this project.** |
| Initialisation direction | `0x0301` | 769 | write, read | 0 = open to find the maximum (default), 1 = close to find the minimum. Never written by this project. |
| Slave address, baud rate, stop bits, parity | `0x0302`–`0x0305` | 770–773 | write, read | The gripper's Modbus settings. Never written and never read by this project. |
| Test I/O parameters | `0x0400` | 1024 | write, read | Writing 1 to 4 makes the gripper act with that group of I/O parameters. Never written by this project. |
| I/O mode switch | `0x0402` | 1026 | write, read | 0 = off, 1 = on ("I/O has priority"). Never written by this project. |
| I/O parameters | `0x0405`–`0x0410` | 1029–1040 | write, read | Four groups of position and force for I/O mode. Never written by this project. |

- **This project reads registers 256, 257, 259, 512 to 514 and 769 and writes 256 (with 1 only),
  257 and 259. Nothing else is read or written** (decision; `gripper.md` 6 gives the reason for
  each register left out). The manual forbids none of the writes; it warns only that saving
  (register 768) makes the gripper silent for 1 to 2 s.
- Registers 512, 513 and 514 are adjacent, so one `GetHoldRegs(<index>,512,3,U16)` reads all three.
- The gripper supports function codes 03, 04, 06 and 10 (hex). Which one the controller uses for
  `SetHoldRegs` with one value is not stated by either document.
- Opening and closing take 0.7 s each over the whole stroke; the gripping force is 35 to 105 N per
  jaw; the weight is 1.2 kg (vendor, AG-145 specifications; `PLAN.md` decision 25 uses the
  user's 1.3 kg for the AG-105-145).
- Speed is not a separate register in this manual: "the greater the clamping force is, the faster
  the running speed is".
- **Direction.** With the default initialisation direction the jaws open "and find the maximum
  position", which implies 1000 is fully open and 0 fully closed. The manual does not say so
  outright (decision; Phase 4 confirms it on the gripper before any grasp command is trusted).

## 11. Where the vendor text and reported behaviour disagree, and the rule to follow

| # | Topic | Vendor says | Reported or observed | Rule |
|---|---|---|---|---|
| 1 | Reply to `ServoJ` | "Return: None" | a normal reply was read | Never wait for it; drain and inspect whatever arrives (section 5). |
| 2 | Not in TCP mode | not described | connection closed at once (verified); error reply `-2` (reported) | Recognise both (section 3.7). |
| 3 | `DisableRobot` | replies like any command | may close the connection without replying | Treat close or timeout as "unknown"; decide from feedback (section 4.2). |
| 4 | Request terminator | none; the message ends at `)` | a trailing newline was accepted (verified) | Send none. The fake robot accepts both. |
| 5 | Global speed ratio and `ServoJ` | no effect from controller 3.5.5 | an arm seemed to follow more slowly at a low ratio | Never rely on the ratio; the host limits speed. Phase 3 measures it. |
| 6 | Which force field is estimated | `ActualTCPForce` needs a sensor; `TCPForce` is calculated from joint currents | the opposite was assumed in prior work | Follow the guide. Field names in section 6.2 say which is which. |
| 7 | Brake polarity | "switched on" means released | prior work assumed 1 = applied | Display only until confirmed (section 6.4). |
| 8 | Status byte order | brake 1025, enable 1026, drag 1027, running 1028, error 1029, jog 1030 | an earlier note had enable first | Follow the guide; Phase 0 prints the raw bytes. |
| 9 | Echo text | "the content delivered" | exact in four verified replies | Accept exact or same-name echoes (section 3.3). |
| 10 | Bytes after `;` | none shown | none observed | Skip leading whitespace before every frame. |
| 11 | Clients per port | not stated | a second feedback reader can cause resets | Assume nothing; Phase 0 measures; the server uses one connection per port. |
| 12 | `PowerOn` reply time | "takes about 10 seconds" | — | Wait up to 15 s for the reply, then watch feedback (section 3.6). |
| 13 | `InverseSolution` with no solution | not stated | — | Any non-zero ErrorID is a rejection; never provoke it in Phase 0. |
| 14 | `EnableRobot` reply time | not stated | no reply within 2.0 s from a disabled arm; the enable flag 3.8 s after the command (observed, first robot day) | Wait up to 8 s for the reply (section 3.6); the result is confirmed from feedback as before. |
