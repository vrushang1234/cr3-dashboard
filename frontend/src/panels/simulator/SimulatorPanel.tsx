import { useId, useState, type ReactElement } from 'react';
import { ApiError } from '../../api/client.ts';
import type { RobotDescriptor, SimControl, SimResult } from '../../api/types.ts';
import { Button, Toggle } from '../../components/controls.tsx';
import { Banner, Panel } from '../../components/display.tsx';
import { useApi } from '../../live/hooks.ts';
import { hasPoints } from '../jog/access.ts';
import { hasPower } from '../control/access.ts';
import './simulator.css';

/** The simulated hand's speeds in drag mode: a gentle push, and one past the drag speed rule. */
const HAND_SLOW_DEG_S = 3;
const HAND_FAST_DEG_S = 90;

export interface SimulatorPanelProps {
  robot: RobotDescriptor;
}

/** Controls for the simulated robot only (api.md 11). Shown only for a simulated robot. */
export function SimulatorPanel({ robot }: SimulatorPanelProps): ReactElement | null {
  const api = useApi();
  const [error, setError] = useState<string | null>(null);
  const [demo, setDemo] = useState(false);
  const [tcpLost, setTcpLost] = useState(false);
  const [unplugged, setUnplugged] = useState(false);
  const [alarm, setAlarm] = useState(false);
  const [feedbackPaused, setFeedbackPaused] = useState(false);
  const [drift, setDrift] = useState(false);
  const [stopIgnored, setStopIgnored] = useState(false);
  const [gripperSilent, setGripperSilent] = useState(false);
  const [handMove, setHandMove] = useState<'off' | 'slow' | 'fast'>('off');
  const [toolFrameChanged, setToolFrameChanged] = useState(false);
  const [objectText, setObjectText] = useState('400');
  const objectId = useId();

  if (!robot.simulated) return null;

  /** Sends the operations in order, each once; stops at the first failure. */
  const run = async (...controls: SimControl[]): Promise<boolean> => {
    setError(null);
    for (const control of controls) {
      try {
        const result = await api.send<SimResult>(
          'POST',
          `/sim/${encodeURIComponent(robot.id)}/control`,
          control,
        );
        if (!result.ok) {
          setError(result.error ?? 'The simulator refused the request.');
          return false;
        }
      } catch (e) {
        setError(e instanceof ApiError ? e.body.message : 'The request failed.');
        return false;
      }
    }
    return true;
  };

  const ports = ['dashboard', 'feedback'] as const;
  const objectWidth = /^\d{1,4}$/.test(objectText.trim())
    ? Math.min(1000, Number(objectText))
    : null;
  /** The hand's drift (`set_joint_speeds`): joint 1 only; all zeros stops it. */
  const handSpeeds = (speedDegS: number): SimControl => ({
    op: 'set_joint_speeds',
    args: {
      speeds_deg_s: Array.from({ length: robot.joint_count }, (_, i) => (i === 0 ? speedDegS : 0)),
    },
  });

  return (
    <Panel title="Simulator" className="span-12" data-testid="panel-simulator">
      <div className="sim-panel">
        <p className="sim-note">These controls act on the simulated robot only.</p>
        <div className="sim-row">
          <span data-testid="sim-demo-motion">
            <Toggle
              label="Demo motion"
              checked={demo}
              onChange={(enabled) => {
                void run({ op: 'demo_motion', args: { enabled } }).then((ok) => {
                  if (ok) setDemo(enabled);
                });
              }}
            />
          </span>
          <span data-testid="sim-leave-tcp-mode">
            <Toggle
              label="Leave TCP mode"
              checked={tcpLost}
              onChange={(on) => {
                void run({
                  op: 'set_fault',
                  args: { name: 'tcp_mode', value: on ? 'error_reply' : 'none' },
                }).then((ok) => {
                  if (ok) setTcpLost(on);
                });
              }}
            />
          </span>
          <span data-testid="sim-alarm">
            <Toggle
              label="Raise alarms"
              checked={alarm}
              onChange={(on) => {
                void run({
                  op: 'set_alarms',
                  args: on
                    ? { controller: [17], servo: { '3': [10] } }
                    : { controller: [], servo: {} },
                }).then((ok) => {
                  if (ok) setAlarm(on);
                });
              }}
            />
          </span>
          <span data-testid="sim-unplug">
            <Toggle
              label="Unplug the cable"
              checked={unplugged}
              onChange={(on) => {
                void run(
                  ...ports.map((port) => ({ op: 'set_listening', args: { port, listening: !on } })),
                  ...ports.map((port) => ({ op: 'drop_connections', args: { port } })),
                ).then((ok) => {
                  if (ok) setUnplugged(on);
                });
              }}
            />
          </span>
          <span data-testid="sim-pause-feedback">
            <Toggle
              label="Pause feedback 0.15 s"
              checked={feedbackPaused}
              onChange={(on) => {
                void run({
                  op: 'set_fault',
                  args: { name: 'feedback_pause_s', value: on ? 0.15 : 0 },
                }).then((ok) => {
                  if (ok) setFeedbackPaused(on);
                });
              }}
            />
          </span>
        </div>
        <div className="sim-row">
          <Button
            data-testid="sim-drop-dashboard"
            onClick={() => {
              void run({ op: 'drop_connections', args: { port: 'dashboard' } });
            }}
          >
            Drop dashboard connection
          </Button>
          <Button
            data-testid="sim-drop-feedback"
            onClick={() => {
              void run({ op: 'drop_connections', args: { port: 'feedback' } });
            }}
          >
            Drop feedback connection
          </Button>
        </div>
        {hasPower(robot) && (
          <div className="sim-row" data-testid="sim-phase2">
            <Button
              data-testid="sim-estop-press"
              onClick={() => {
                void run({ op: 'press_estop', args: {} });
              }}
            >
              Press the E-stop
            </Button>
            <Button
              data-testid="sim-estop-release"
              onClick={() => {
                void run({ op: 'release_estop', args: {} });
              }}
            >
              Release the E-stop
            </Button>
            <Button
              data-testid="sim-external-disable"
              onClick={() => {
                void run({ op: 'set_power', args: { powered: true, enabled: false } });
              }}
            >
              Disable from outside
            </Button>
            <Button
              data-testid="sim-external-speed"
              onClick={() => {
                void run({ op: 'set_speed_ratio', args: { percent: 77 } });
              }}
            >
              Change speed from outside
            </Button>
            <span data-testid="sim-drift">
              <Toggle
                label="Arm drifts"
                checked={drift}
                onChange={(on) => {
                  void run({
                    op: 'set_joint_speeds',
                    args: {
                      speeds_deg_s: Array.from({ length: robot.joint_count }, (_, i) =>
                        on && i === 0 ? 5 : 0,
                      ),
                    },
                  }).then((ok) => {
                    if (ok) setDrift(on);
                  });
                }}
              />
            </span>
            <span data-testid="sim-stop-ignored">
              <Toggle
                label="Robot ignores reset and disable"
                checked={stopIgnored}
                onChange={(on) => {
                  void run(
                    { op: 'set_fault', args: { name: 'reset_ignored', value: on } },
                    { op: 'set_fault', args: { name: 'disable_ignored', value: on } },
                  ).then((ok) => {
                    if (ok) setStopIgnored(on);
                  });
                }}
              />
            </span>
          </div>
        )}
        {robot.end_effector !== null && (
          <div className="sim-row" data-testid="sim-gripper">
            <div className="text-field">
              <label htmlFor={objectId}>Object width (0 to 1000)</label>
              <input
                id={objectId}
                type="text"
                inputMode="numeric"
                data-testid="sim-gripper-width"
                value={objectText}
                autoComplete="off"
                onChange={(e) => {
                  setObjectText(e.target.value);
                }}
              />
            </div>
            <Button
              data-testid="sim-gripper-object"
              disabled={objectWidth === null}
              onClick={() => {
                if (objectWidth === null) return;
                void run({ op: 'set_gripper_object', args: { width_permille: objectWidth } });
              }}
            >
              Place an object between the jaws
            </Button>
            <Button
              data-testid="sim-gripper-remove"
              onClick={() => {
                void run({ op: 'set_gripper_object', args: { width_permille: null } });
              }}
            >
              Remove the object
            </Button>
            <Button
              data-testid="sim-gripper-reset"
              onClick={() => {
                void run({ op: 'reset_gripper', args: {} });
              }}
            >
              Power-cycle the gripper
            </Button>
            <span data-testid="sim-gripper-silent">
              <Toggle
                label="Gripper does not answer"
                checked={gripperSilent}
                onChange={(on) => {
                  void run({
                    op: 'set_fault',
                    args: { name: 'gripper_silent', value: on ? 'error' : 'off' },
                  }).then((ok) => {
                    if (ok) setGripperSilent(on);
                  });
                }}
              />
            </span>
          </div>
        )}
        {hasPoints(robot) && (
          <div className="sim-row" data-testid="sim-phase4">
            <span data-testid="sim-hand-move">
              <Toggle
                label="Hand moves the arm slowly (drag mode)"
                checked={handMove === 'slow'}
                onChange={(on) => {
                  void run(handSpeeds(on ? HAND_SLOW_DEG_S : 0)).then((ok) => {
                    if (ok) setHandMove(on ? 'slow' : 'off');
                  });
                }}
              />
            </span>
            <span data-testid="sim-hand-fast">
              <Toggle
                label="Hand moves the arm fast (drag mode)"
                checked={handMove === 'fast'}
                onChange={(on) => {
                  void run(handSpeeds(on ? HAND_FAST_DEG_S : 0)).then((ok) => {
                    if (ok) setHandMove(on ? 'fast' : 'off');
                  });
                }}
              />
            </span>
            <span data-testid="sim-frame-change">
              <Toggle
                label="Change the active tool frame"
                checked={toolFrameChanged}
                onChange={(on) => {
                  void run({
                    op: 'select_frames',
                    args: { user_index: 0, tool_index: on ? 1 : 0 },
                  }).then((ok) => {
                    if (ok) setToolFrameChanged(on);
                  });
                }}
              />
            </span>
          </div>
        )}
        {error !== null && (
          <Banner kind="warning" title="Simulator request failed">
            {error}
          </Banner>
        )}
      </div>
    </Panel>
  );
}
