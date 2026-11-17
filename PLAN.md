# CR3 Dashboard — Project Brief

Handoff brief for building a local control dashboard for a **Dobot CR3** cobot, designed so a learned policy (trained later) can drive the robot through the same safety-checked interface as the UI.

**Status:** planning only. Nothing has been built. The user has a **reference codebase that does something similar** — study it first and reconcile this plan with it (reuse its protocol handling where it is sound; flag disagreements to the user rather than silently picking one).

**Working rules from the user**
- Plan before building; confirm the plan with the user before writing code.
- Build in phases; the user tests each phase on the real robot before the next starts.
- Never send commands that enable, move, or change the robot (`EnableRobot`, motion, `DO`, `SpeedFactor`, etc.) without the user's explicit go-ahead. Read-only queries are fine.

---

## 1. Hardware and network (verified 2026-11-16)

| Device | Address | Notes |
|---|---|---|
| This laptop (Fedora, `enp2s0`, Realtek r8169) | `192.168.5.100/24` | NetworkManager profile **`Dobot`**: static, `never-default` (internet stays on Wi-Fi `wlp3s0`), IPv6 off |
| Windows PC running DobotStudio Pro | `192.168.5.10` | Reachable at L2 (ARP) but firewall drops ICMP and all TCP probes incl. 22. No SSH. |
| CR3 controller | `192.168.5.11` | MAC `00:0e:c6:94:17:a7`. Ping < 1 ms. |

Topology is a flat 192.168.5.0/24 link — there is no DHCP server; the old `Wired connection 1` (DHCP) profile will never get a lease here.

**Open ports on the robot:** 22 (controller SSH — do not touch), 29999 (dashboard), 30003 (motion), 30004 (realtime feedback), 30005 (feedback).

## 2. Protocol observations

**Dashboard (29999)** — newline-terminated ASCII, reply format `ErrorID,{value},Command();`, e.g.
```
RobotMode()   -> 0,{4},RobotMode();
GetErrorID()  -> 0,{[[],[],[],[],[],[],[]]},GetErrorID();   # controller + 6 joints, all empty = no errors
GetAngle()    -> 0,{106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039},GetAngle();
GetPose()     -> 0,{209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051},GetPose();
```
- **Single controlling client:** while DobotStudio Pro on the PC held control (or the controller wasn't in TCP/IP mode), the robot accepted the TCP connection and immediately closed it. It worked after the user changed this on the PC. The dashboard must detect this and show a clear "another client has control / switch to TCP/IP mode" message.
- **Protocol version (V3 vs V4) not yet confirmed.** They differ in where motion commands go (30003 vs 29999) and in command sets. Confirm in Phase 0 against the reference codebase and firmware.

**Realtime feedback (30004)** — 1440-byte little-endian packets (~8 ms). Offsets below were cross-checked against the dashboard replies and match:

| Offset | Type | Field |
|---|---|---|
| 0 | uint16 | message size (1440) |
| 24 | uint64 | robot mode |
| 64 | double | speed scaling (%) |
| 432 | 6×double | actual joint angles (deg) |
| 624 | 6×double | actual TCP pose (mm, deg) |
| 1026–1030 | 5×uint8 | enable, brake, drag, running, error status |

Digital I/O and the other fields still need mapping (use the reference codebase / Dobot TCP protocol doc).

**Robot modes seen:** 4 = disabled (powered, not enabled), 5 = enabled & idle.

**Last known state:** mode 4, no errors, speed scaling 50%. Note: going from enabled → disabled, Z dropped ~4.2 mm (J2 +0.36°, J3 +0.20°) — likely brake settling; worth watching.

## 3. Requirements (from the user)

- **User:** single user, on this laptop only. Server binds to `localhost`.
- **Features:** live monitoring; jog / teach & save points; run sequences; gripper control.
- **End effector:** gripper on digital outputs (binary open/close). **Pin mapping still unknown — ask.**
- **Stack:** Python (FastAPI) backend + React (Vite) frontend.
- **Future:** run the user's own trained policy (likely imitation learning) through the same server.

## 4. Architecture

```
cr3-dashboard/
  backend/        FastAPI app; sole owner of robot sockets
    robot/        core library: dashboard client, motion client, feedback decoder, error-code table
    safety/       all commands pass through here
    sequences/    sequence runner
    recording/    episode recorder (state + actions + cameras)
    api/          REST + WebSocket endpoints
  client/         Python client SDK for policies/scripts
  frontend/       React + Vite (dev server in dev; built and served by FastAPI in prod)
  config.yaml     robot IP, speed caps, workspace box, gripper DO pins, camera config
  data/           points/, sequences/, episodes/ (JSON + dataset files)
```

- **Backend is the only process talking to the robot.** UI, scripts and policies are all clients of it, so safety cannot be bypassed.
- Feedback decoded at full rate, pushed to the UI over WebSocket at ~30 Hz; policies can read at their own rate.
- **Policy client API (target shape):**
  ```python
  robot = CR3Client("localhost:8000")
  obs = robot.get_observation()          # joints, pose, gripper, camera frames, timestamp
  robot.send_action(target_joints, gripper=1)
  ```

### Safety layer (enforced server-side)
- Physical e-stop is the primary safety device; the software Stop is a convenience.
- Global speed cap — **default 20%** during development (user to confirm).
- Optional workspace box; targets outside it are rejected.
- Confirmation required to enable the robot and for moves beyond a distance threshold.
- Per-step delta limits on streamed policy actions.
- Watchdog: stop all motion if the UI/policy heartbeat stops; jog is hold-to-move (stops on release, blur, or disconnect).
- No motion accepted while the robot is in an error state.
- Single controller lock: one client controls, others are read-only.

## 5. UI

- **Top bar:** connection status, robot mode, Enable/Disable, Clear Errors, speed slider, big Stop.
- **Status:** joints, TCP pose, DI/DO, decoded error list.
- **Jog:** hold-to-move per joint and Cartesian X/Y/Z/Rx/Ry/Rz, step-size selector.
- **Points:** save current pose (named), list, move-to via joint (MovJ) or linear (MovL), preview before confirming.
- **Gripper:** open/close + pin state.
- **Recording:** camera feeds, start/stop episode, drag-mode toggle.
- **Policy:** show which client is in control; Stop and Take Over buttons.
- **Sequences:** ordered steps (move to point, gripper, wait); run / pause / abort.
- **Log:** timestamped commands and replies.

## 6. Phases

0. **Discovery (read-only):** confirm firmware/protocol version, map remaining feedback fields incl. DI/DO, identify gripper pins, check how `ServoJ`/`ServoP` (streaming servo) behave on this firmware. Compare with the reference codebase.
1. **Monitor-only dashboard** — cannot move the robot.
2. **Basic control:** enable/disable, clear errors, speed, Stop.
3. **Jogging.**
4. **Points + gripper.**
5. **Recording:** cameras + demonstrations via drag mode (hand-guiding) or SpaceMouse/gamepad; save episodes in a standard format (e.g. LeRobot dataset format).
6. **Policy mode:** Python client SDK, streamed servo actions with per-step limits, UI handoff/take-over.
7. **Sequences** (lower priority if policies are the main use).

## 7. Open questions for the user

1. Gripper DO pin(s) and what open/close mean.
2. Confirm 20% speed cap for development.
3. Policy type: imitation learning (ACT, diffusion policy, …) or real-robot RL (would need automatic resets and stricter safety).
4. Cameras: how many, which models, mounting (wrist / fixed).
5. Where inference runs: this laptop (GPU?) or another machine — affects latency and whether the server must listen beyond localhost.
6. Does DobotStudio Pro on the PC need to keep running alongside the dashboard? (It appears to block the dashboard port while connected.)
