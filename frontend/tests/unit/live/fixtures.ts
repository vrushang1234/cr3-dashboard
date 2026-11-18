import type {
  Bootstrap,
  Event,
  FeedbackInfo,
  PlotMessage,
  RobotDescriptor,
  RobotState,
} from '../../../src/api/types.ts';
import type { ApiClient } from '../../../src/api/client.ts';
import type { SocketLike } from '../../../src/live/store.ts';

export const TEST_SCHEMA = 'schema-hash-1';

export function robotDescriptor(
  id = 'cr3',
  jointCount = 6,
  extra: Partial<RobotDescriptor> = {},
): RobotDescriptor {
  return {
    id,
    name: `Robot ${id}`,
    driver: 'dobot_cr',
    model: 'CR3',
    ui_model: 'cr3',
    simulated: true,
    host: '127.0.0.1',
    joint_count: jointCount,
    joints: Array.from({ length: jointCount }, (_, i) => ({
      index: i + 1,
      name: `J${String(i + 1)}`,
      limit_lower_deg: -180,
      limit_upper_deg: 180,
      limits_configured: false,
      margin_deg: 5,
      ceiling_lower_deg: -360,
      ceiling_upper_deg: 360,
    })),
    payload: { mass_kg: 0, center_mm: [0, 0, 0] },
    joint_speed_cap_deg_s: 60,
    tool_speed_cap_mm_s: 100,
    digital_input_count: 64,
    digital_output_count: 64,
    end_effector: null,
    phase: { passed: null, simulated: true },
    capabilities: [
      {
        name: 'monitor',
        phase: 1,
        implemented: true,
        unlocked: true,
        available: true,
        reason: null,
        message: '',
      },
      {
        name: 'record',
        phase: 1,
        implemented: true,
        unlocked: true,
        available: true,
        reason: null,
        message: '',
      },
      {
        name: 'power',
        phase: 2,
        implemented: false,
        unlocked: false,
        available: false,
        reason: 'not_implemented',
        message: 'Phase 2',
      },
    ],
    ...extra,
  };
}

export function bootstrap(robots: RobotDescriptor[] = [robotDescriptor()]): Bootstrap {
  return {
    server_version: '0.1.0',
    instance_id: 'inst-1',
    started_utc: '2026-01-01T00:00:00Z',
    ui_build_id: 'build-1',
    api_schema_sha256: TEST_SCHEMA,
    sim: true,
    telemetry: { state_hz: 10, plot_batch_ms: 100, stale_after_ms: 300 },
    control: {
      ping_interval_ms: 1000,
      selftest_ping_interval_ms: 100,
      heartbeat_interval_ms: 100,
      heartbeat_timeout_ms: 300,
      lock_grace_s: 5,
    },
    speed_fraction_min: 0.05,
    speed_fraction_at_start: 0.25,
    robots,
  };
}

export function feedback(jointCount = 6, extra: Partial<FeedbackInfo> = {}): FeedbackInfo {
  const zeros = Array.from({ length: jointCount }, () => 0);
  return {
    packet_seq: 1,
    age_ms: 2,
    fresh: true,
    lag_ms: 1,
    rate_hz: 125,
    controller_time_ms: 1000,
    robot_mode: 5,
    robot_mode_name: 'ENABLED',
    robot_type: 1,
    joints_deg: zeros.map((_, i) => 10 * (i + 1)),
    joints_target_deg: zeros,
    joint_speeds_deg_s: zeros,
    joint_currents: zeros,
    joint_torques: zeros,
    joint_temperatures_c: zeros.map(() => 30),
    tcp_pose: [100, 200, 300, 10, 20, 30],
    tcp_speed: [0, 0, 0, 0, 0, 0],
    quaternion_wxyz: null,
    speed_ratio_percent: 25,
    flags: {
      enabled: true,
      error: false,
      drag: false,
      running: false,
      jog: false,
      queue_running: false,
      queue_paused: false,
    },
    brake_status: 0,
    digital_inputs_hex: '0000000000000005',
    digital_outputs_hex: '0000000000000000',
    user_index: 0,
    tool_index: 0,
    user_frame: [0, 0, 0, 0, 0, 0],
    tool_frame: [0, 0, 0, 0, 0, 0],
    payload: { mass_kg: 0, center_mm: [0, 0, 0] },
    ...extra,
  };
}

export function robotState(
  robotId = 'cr3',
  jointCount = 6,
  extra: Partial<RobotState> = {},
): RobotState {
  const link = { state: 'up' as const, reason: null, message: '', since_ms: 0, attempts: 0 };
  return {
    robot_id: robotId,
    seq: 1,
    t_ms: 1000,
    state: 'disabled',
    reason: null,
    message: 'The robot is disabled.',
    dashboard: link,
    feedback_link: link,
    motion_link: link,
    feedback: feedback(jointCount),
    alarms: { items: [], age_ms: 100, flag_mismatch: false },
    control: {
      lock: { available: false, holder_client_id: null, holder_label: null, since_ms: null },
      session_enabled: false,
      stop: { latched: false, phase: null, cause: null },
      external_latched: false,
      external_reason: null,
      speed_fraction: 0.25,
      operation: null,
      motion: null,
      at_rest: true,
      jog_caps_deg_s: [14.9, 14.9, 18, 18, 18, 18],
      tool_reach_mm: 200,
      calibration_applied: false,
    },
    end_effector: null,
    recording: null,
    health: {
      packets_total: 10,
      packet_rate_hz: 125,
      resync_events: 0,
      bytes_discarded: 0,
      backlog_events: 0,
      packets_superseded: 0,
      timestamp_regressions: 0,
      clock_steps: 0,
      lag_ms_max_10s: 1,
      feedback_connections: 1,
      dashboard_connections: 1,
      exchanges_total: 5,
      exchange_failures: 0,
      recorder_dropped_rows: 0,
      plot_samples_dropped: 0,
    },
    ...extra,
  };
}

export function plotMessage(
  robotId = 'cr3',
  firstPacketSeq = 1,
  samples = 3,
  extra: Partial<PlotMessage> = {},
): PlotMessage {
  const joints = (v: number): number[][] =>
    Array.from({ length: samples }, () => Array.from({ length: 6 }, () => v));
  return {
    type: 'plot',
    robot_id: robotId,
    first_packet_seq: firstPacketSeq,
    gap_before: false,
    t_ms: Array.from({ length: samples }, (_, i) => 1000 + 8 * i),
    joints_deg: joints(1),
    joint_speeds_deg_s: joints(2),
    joint_currents: joints(3),
    joint_temperatures_c: joints(4),
    ...extra,
  };
}

export function noticeEvent(seq: number, extra: Partial<Event> = {}): Event {
  return {
    seq,
    t_ms: seq * 10,
    utc: '2026-01-01T00:00:00Z',
    robot_id: null,
    level: 'info',
    kind: 'notice',
    message: `event ${String(seq)}`,
    data: { code: 'test' },
    ...extra,
  } as Event;
}

/** A WebSocket stand-in that records what was sent and lets a test drive the other side. */
export class FakeSocket implements SocketLike {
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  readonly sent: Record<string, unknown>[] = [];
  closedByClient = false;
  constructor(readonly path: string) {}
  send(data: string): void {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }
  close(): void {
    this.closedByClient = true;
  }
  open(): void {
    this.onopen?.();
  }
  receive(message: unknown): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
  serverClose(code: number): void {
    this.onclose?.({ code });
  }
}

export function fakeApi(
  handlers: Partial<Record<string, () => unknown>> = {},
): ApiClient & { calls: string[]; sends: string[] } {
  const calls: string[] = [];
  const sends: string[] = [];
  return {
    clientId: 'client-1',
    buildId: 'build-1',
    token: 'tok',
    calls,
    sends,
    get<T>(path: string): Promise<T> {
      calls.push(path);
      const handler = handlers[path];
      if (handler === undefined) return Promise.reject(new Error(`no handler for ${path}`));
      try {
        return Promise.resolve(handler() as T);
      } catch (error) {
        return Promise.reject(error instanceof Error ? error : new Error(String(error)));
      }
    },
    send<T>(method: string, path: string): Promise<T> {
      sends.push(`${method} ${path}`);
      const handler = handlers[`${method} ${path}`];
      if (handler === undefined) return Promise.reject(new Error(`no handler for ${path}`));
      try {
        return Promise.resolve(handler() as T);
      } catch (error) {
        return Promise.reject(error instanceof Error ? error : new Error(String(error)));
      }
    },
  };
}
