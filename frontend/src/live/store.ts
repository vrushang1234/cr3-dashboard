import { ApiError, newClientId, type ApiClient } from '../api/client.ts';
import { API_SCHEMA_SHA256 } from '../api/schemaHash.ts';
import type {
  Bootstrap,
  ControlServerMessage,
  ControlState,
  Event,
  Health,
  JointJog,
  MotionState,
  PlotMessage,
  RunPlan,
  RobotState,
  TelemetryServerMessage,
} from '../api/types.ts';

export type SocketStatus = 'connecting' | 'open' | 'closed';
export type Refusal =
  | { kind: 'server_unreachable' }
  | { kind: 'server_restarted' }
  | { kind: 'build_mismatch' }
  | { kind: 'schema_mismatch' }
  | { kind: 'server_stopped' };

export interface ConnectionStatus {
  phase: 'booting' | 'live' | 'reconnecting' | 'refused';
  telemetry: SocketStatus;
  control: SocketStatus;
  refusal: Refusal | null;
  timeSynced: boolean;
  lastPongAgeMs: number | null;
}

/** The newest `control_state` message for one robot: who holds the lock, and whether it is this tab. */
export interface ControlView {
  lock: ControlState['lock'];
  youHold: boolean;
  /** Set when the message answers a refused request of this tab. */
  code: ControlState['code'];
  message: string;
}

export type Topic =
  | 'connection'
  | 'events'
  | 'bootstrap'
  | `state:${string}`
  | `stale:${string}`
  | `control:${string}`;

export interface LiveStore {
  /** Bootstrap, then both sockets. */
  start(): void;
  stop(): void;
  getBootstrap(): Bootstrap | null;
  getConnection(): ConnectionStatus;
  /** The newest `state` message. */
  getState(robotId: string): RobotState | null;
  isStale(robotId: string): boolean;
  /** Oldest first; at most 5000 kept. */
  getEvents(): readonly Event[];
  getSelfTestRunning(): boolean;
  /** The newest `control_state` for a robot, or null before the first one. */
  getControl(robotId: string): ControlView | null;
  /** Each sends one message on the control socket and never repeats it; nothing is queued. */
  requestLock(robotId: string): void;
  takeOver(robotId: string): void;
  releaseLock(robotId: string): void;
  subscribe(topic: Topic, listener: () => void): () => void;
  /** Every message, not throttled. */
  onState(robotId: string, listener: (state: RobotState) => void): () => void;
  onPlot(robotId: string, listener: (batch: PlotMessage) => void): () => void;
  /** Plots are subscribed while any owner wants them. */
  setPlotsWanted(owner: string, wanted: boolean): void;
  setSelfTestVisibility(report: { plotsVisible: boolean; viewerVisible: boolean }): void;
  /**
   * Sends one `motion_start` with a new UUID and returns that id, or null when the control socket
   * is not open (nothing was sent). Never repeated, never queued (`PLAN.md` item 22).
   */
  startMotion(robotId: string, motion: JointJog | RunPlan): string | null;
  /** Sends one `motion_heartbeat`. Returns false when it could not be sent. */
  motionHeartbeat(robotId: string, motionId: string): boolean;
  /** Sends one `motion_stop` with the release reason; a no-op when the socket is not open. */
  stopMotion(robotId: string, motionId: string, reason: string): void;
  /** Every `motion_state` for the robot (they are sent to the motion's owner only). */
  onMotionState(robotId: string, listener: (state: MotionState) => void): () => void;
}

/** The part of a WebSocket the store uses; tests supply a fake. */
export interface SocketLike {
  onopen: (() => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code: number }) => void) | null;
  send(data: string): void;
  close(code?: number): void;
}

export type SocketPath = '/ws/telemetry' | '/ws/control';

export interface LiveStoreOptions {
  createSocket?: (path: SocketPath) => SocketLike;
  /** Reloads the page; defaults to `location.reload`. */
  reload?: () => void;
  /** The hash the UI was generated from; defaults to the compiled-in one. */
  schemaSha256?: string;
  /** Visible-document test; defaults to `document.visibilityState`. */
  documentVisible?: () => boolean;
}

export const MAX_EVENTS = 5000;
export const RETRY_DELAYS_MS: readonly number[] = [500, 1000, 2000];
const STALE_CHECK_MS = 100;
const HEALTH_POLL_MS = 2000;
const TIME_SYNC_PINGS = 5;
const TIME_SYNC_GAP_MS = 50;
const SELFTEST_REPORT_MS = 1000;
const RELOAD_GUARD_KEY = 'cr3-auto-reload-at';
const RELOAD_GUARD_MS = 30_000;

type Channel = 'telemetry' | 'control';
const CHANNEL_PATH: Record<Channel, SocketPath> = {
  telemetry: '/ws/telemetry',
  control: '/ws/control',
};

function defaultCreateSocket(path: SocketPath): SocketLike {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return new WebSocket(`${scheme}://${location.host}${path}`) as unknown as SocketLike;
}

function defaultReload(): void {
  try {
    const last = Number(sessionStorage.getItem(RELOAD_GUARD_KEY) ?? '0');
    if (Date.now() - last < RELOAD_GUARD_MS) return;
    sessionStorage.setItem(RELOAD_GUARD_KEY, String(Date.now()));
  } catch {
    /* no storage: reload anyway, once per call */
  }
  location.reload();
}

function parse(data: unknown): { type: string } | null {
  if (typeof data !== 'string') return null;
  try {
    const value: unknown = JSON.parse(data);
    if (typeof value === 'object' && value !== null && 'type' in value) {
      return value as { type: string };
    }
  } catch {
    /* ignored: a malformed frame is not acted on */
  }
  return null;
}

export function createLiveStore(api: ApiClient, options: LiveStoreOptions = {}): LiveStore {
  const createSocket = options.createSocket ?? defaultCreateSocket;
  const reload = options.reload ?? defaultReload;
  const schemaSha256 = options.schemaSha256 ?? API_SCHEMA_SHA256;
  const documentVisible =
    options.documentVisible ?? ((): boolean => document.visibilityState === 'visible');

  let started = false;
  let bootstrap: Bootstrap | null = null;
  let instanceId: string | null = null;
  let refusal: Refusal | null = null;
  let finalRefusal = false;
  let timeSynced = false;
  let lastPongAgeMs: number | null = null;
  const status: Record<Channel, SocketStatus> = { telemetry: 'closed', control: 'closed' };
  const everOpen: Record<Channel, boolean> = { telemetry: false, control: false };
  let connection: ConnectionStatus | null = null;

  const states = new Map<string, RobotState>();
  const controls = new Map<string, ControlView>();
  const lastStateAt = new Map<string, number>();
  const staleNow = new Map<string, boolean>();
  /**
   * Robots in an outage of their data (silence beyond the stale limit). The value is the arrival
   * time of the first state message since, or null. The outage ends only when a second message
   * follows the first within the stale limit, so a burst after the loss followed by a pause
   * cannot make the flag flip fresh and stale again: one loss is one stale period.
   */
  const outage = new Map<string, number | null>();
  let events: readonly Event[] = [];
  let lastEventSeq: number | null = null;
  let selfTestRunning = false;
  let visibility = { plotsVisible: false, viewerVisible: false };
  const plotOwners = new Set<string>();
  let lastSentPlots = false;

  const topics = new Map<string, Set<() => void>>();
  const stateListeners = new Map<string, Set<(state: RobotState) => void>>();
  const plotListeners = new Map<string, Set<(batch: PlotMessage) => void>>();
  const motionListeners = new Map<string, Set<(state: MotionState) => void>>();
  /** Heartbeat counter per live motion id; dropped when the motion is stopped or over. */
  const heartbeatCounts = new Map<string, number>();

  const sockets: Record<Channel, SocketLike | null> = { telemetry: null, control: null };
  const retryIndex: Record<Channel, number> = { telemetry: 0, control: 0 };
  const retryTimers: Record<Channel, ReturnType<typeof setTimeout> | null> = {
    telemetry: null,
    control: null,
  };
  let staleTimer: ReturnType<typeof setInterval> | null = null;
  let lastStaleTickMs = 0;
  let skippedLastTick = false;
  let healthTimer: ReturnType<typeof setInterval> | null = null;
  let pingTimer: ReturnType<typeof setTimeout> | null = null;
  let pingsSent = 0;
  let lastPingAtMs = 0;
  let pingN = 0;
  let reportTimer: ReturnType<typeof setInterval> | null = null;
  let controlSettings: { ping: number; selftestPing: number } | null = null;

  // ---- notification ----------------------------------------------------------------------

  function emit(topic: Topic): void {
    const set = topics.get(topic);
    if (set === undefined) return;
    for (const listener of [...set]) listener();
  }

  function buildConnection(): ConnectionStatus {
    const reconnecting =
      (everOpen.telemetry && status.telemetry !== 'open') ||
      (everOpen.control && status.control !== 'open');
    let phase: ConnectionStatus['phase'] = 'booting';
    if (refusal !== null) phase = 'refused';
    else if (reconnecting) phase = 'reconnecting';
    else if (status.telemetry === 'open' && status.control === 'open') phase = 'live';
    return {
      phase,
      telemetry: status.telemetry,
      control: status.control,
      refusal,
      timeSynced,
      lastPongAgeMs,
    };
  }

  function connectionChanged(): void {
    const next = buildConnection();
    const prev = connection;
    connection = next;
    if (
      prev?.phase !== next.phase ||
      prev.telemetry !== next.telemetry ||
      prev.control !== next.control ||
      prev.refusal?.kind !== next.refusal?.kind ||
      prev.timeSynced !== next.timeSynced
    ) {
      emit('connection');
    }
  }

  function computeStale(robotId: string): boolean {
    if (status.telemetry !== 'open') return true;
    const at = lastStateAt.get(robotId);
    const state = states.get(robotId);
    if (at === undefined || state === undefined) return true;
    const staleAfterMs = bootstrap?.telemetry.stale_after_ms ?? 300;
    if (performance.now() - at > staleAfterMs && !outage.has(robotId)) outage.set(robotId, null);
    if (outage.has(robotId)) return true;
    return !state.feedback?.fresh;
  }

  function refreshStale(robotId: string): void {
    const now = computeStale(robotId);
    if (staleNow.get(robotId) !== now) {
      staleNow.set(robotId, now);
      emit(`stale:${robotId}`);
    }
  }

  /**
   * The periodic stale check. "Stale" means the server's `state` messages stopped coming, which
   * is judged by their arrival time on this page's clock. If this page's own main thread was
   * blocked (the 3D model parsing, say), the messages that arrived meanwhile are still queued and
   * have not been counted, so the blocked time says nothing about the server. After a tick that
   * ran late the verdict is therefore skipped; the queued messages are handled before the next
   * tick, which judges normally even if it is late too. Arrival times are never changed. Under
   * steady lateness every second tick judges, so a real loss shows within the stale limit plus
   * two tick intervals.
   */
  function staleTick(): void {
    const now = performance.now();
    const late = now - lastStaleTickMs - STALE_CHECK_MS > STALE_CHECK_MS;
    lastStaleTickMs = now;
    if (late && !skippedLastTick) {
      skippedLastTick = true;
      return;
    }
    skippedLastTick = false;
    refreshAllStale();
  }

  function refreshAllStale(): void {
    const ids = new Set<string>([...states.keys(), ...staleNow.keys()]);
    for (const robot of bootstrap?.robots ?? []) ids.add(robot.id);
    for (const id of ids) refreshStale(id);
  }

  function setStatus(channel: Channel, value: SocketStatus): void {
    status[channel] = value;
    if (value === 'open') everOpen[channel] = true;
    if (channel === 'telemetry') refreshAllStale();
    connectionChanged();
  }

  // ---- refusal and reload ----------------------------------------------------------------

  function closeSockets(): void {
    for (const channel of ['telemetry', 'control'] as const) {
      const timer = retryTimers[channel];
      if (timer !== null) clearTimeout(timer);
      retryTimers[channel] = null;
      detach(channel);
    }
    stopPings();
  }

  function refuse(next: Refusal, isFinal: boolean): void {
    refusal = next;
    if (isFinal) {
      finalRefusal = true;
      closeSockets();
      for (const channel of ['telemetry', 'control'] as const) status[channel] = 'closed';
      refreshAllStale();
    }
    connectionChanged();
  }

  function startHealthPolling(compareInstance: boolean): void {
    if (healthTimer !== null) clearInterval(healthTimer);
    healthTimer = setInterval(() => {
      api
        .get<Health>('/health')
        .then((health) => {
          if (!started) return;
          if (compareInstance && health.instance_id === instanceId) return;
          if (healthTimer !== null) clearInterval(healthTimer);
          healthTimer = null;
          reload();
        })
        .catch(() => {
          /* still down: ask again */
        });
    }, HEALTH_POLL_MS);
  }

  // ---- boot --------------------------------------------------------------------------------

  async function boot(): Promise<void> {
    let result: Bootstrap;
    try {
      result = await api.get<Bootstrap>('/bootstrap');
    } catch (error) {
      if (!started) return;
      if (error instanceof ApiError) {
        if (error.status === 409 && error.body.code === 'build_mismatch') {
          refuse({ kind: 'build_mismatch' }, true);
          return;
        }
        if (error.status === 401) {
          refuse({ kind: 'server_restarted' }, true);
          startHealthPolling(false);
          return;
        }
      }
      refuse({ kind: 'server_unreachable' }, false);
      startHealthPolling(false);
      return;
    }
    if (!started) return;
    if (result.api_schema_sha256 !== schemaSha256) {
      refuse({ kind: 'schema_mismatch' }, true);
      return;
    }
    bootstrap = result;
    instanceId = result.instance_id;
    controlSettings = {
      ping: result.control.ping_interval_ms,
      selftestPing: result.control.selftest_ping_interval_ms,
    };
    for (const robot of result.robots) staleNow.set(robot.id, true);
    emit('bootstrap');
    connectChannel('telemetry');
    connectChannel('control');
  }

  // ---- sockets -----------------------------------------------------------------------------

  function detach(channel: Channel): void {
    const socket = sockets[channel];
    sockets[channel] = null;
    if (socket === null) return;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onclose = null;
    try {
      socket.close();
    } catch {
      /* already closed */
    }
  }

  function connectChannel(channel: Channel): void {
    if (!started || finalRefusal) return;
    detach(channel);
    setStatus(channel, 'connecting');
    const socket = createSocket(CHANNEL_PATH[channel]);
    sockets[channel] = socket;
    socket.onopen = (): void => {
      if (sockets[channel] !== socket) return;
      sendHello(channel, socket);
    };
    socket.onmessage = (event): void => {
      if (sockets[channel] !== socket) return;
      const message = parse(event.data);
      if (message === null) return;
      if (channel === 'telemetry') onTelemetry(message as TelemetryServerMessage, socket);
      else onControl(message as ControlServerMessage);
    };
    socket.onclose = (event): void => {
      if (sockets[channel] !== socket) return;
      sockets[channel] = null;
      onClosed(channel, event.code);
    };
  }

  function sendHello(channel: Channel, socket: SocketLike): void {
    if (channel === 'telemetry') {
      socket.send(
        JSON.stringify({
          type: 'hello',
          token: api.token,
          build_id: api.buildId,
          client_id: api.clientId,
          robots: null,
          plots: plotOwners.size > 0,
          instance_id: instanceId,
          last_event_seq: lastEventSeq,
        }),
      );
      lastSentPlots = plotOwners.size > 0;
    } else {
      socket.send(
        JSON.stringify({
          type: 'hello',
          token: api.token,
          build_id: api.buildId,
          client_id: api.clientId,
          t_ms: performance.now(),
        }),
      );
    }
  }

  function scheduleRetry(channel: Channel): void {
    if (!started || finalRefusal) return;
    const index = Math.min(retryIndex[channel], RETRY_DELAYS_MS.length - 1);
    const delay = RETRY_DELAYS_MS[index] ?? 2000;
    retryIndex[channel] += 1;
    const old = retryTimers[channel];
    if (old !== null) clearTimeout(old);
    retryTimers[channel] = setTimeout(() => {
      retryTimers[channel] = null;
      connectChannel(channel);
    }, delay);
  }

  function onClosed(channel: Channel, code: number): void {
    if (channel === 'control') stopPings();
    setStatus(channel, 'closed');
    switch (code) {
      case 4401:
        refuse({ kind: 'server_restarted' }, true);
        startHealthPolling(true);
        return;
      case 4409:
        refuse({ kind: 'build_mismatch' }, true);
        return;
      case 4410:
        newClientId();
        scheduleRetry(channel);
        return;
      case 1001:
      case 1012: // the web server closed the socket itself while stopping: as 1001 (api.md 6.1)
        refusal = { kind: 'server_stopped' };
        connectionChanged();
        scheduleRetry(channel);
        return;
      default:
        scheduleRetry(channel);
    }
  }

  function opened(channel: Channel): void {
    retryIndex[channel] = 0;
    if (refusal?.kind === 'server_stopped') refusal = null;
    setStatus(channel, 'open');
  }

  // ---- telemetry messages ------------------------------------------------------------------

  function setSelfTestRunning(running: boolean): void {
    if (selfTestRunning === running) return;
    selfTestRunning = running;
    applySelfTestTimers();
    emit('events');
  }

  function onTelemetry(message: TelemetryServerMessage, socket: SocketLike): void {
    switch (message.type) {
      case 'welcome': {
        instanceId = message.instance_id;
        if (message.events_reset) {
          events = [];
          lastEventSeq = null;
          emit('events');
        }
        selfTestRunning = message.selftest_running;
        opened('telemetry');
        applySelfTestTimers();
        emit('events');
        return;
      }
      case 'state': {
        const state: RobotState = message;
        const arrivedAtMs = performance.now();
        if (outage.has(state.robot_id)) {
          const first = outage.get(state.robot_id) ?? null;
          const limitMs = bootstrap?.telemetry.stale_after_ms ?? 300;
          if (first !== null && arrivedAtMs - first <= limitMs) outage.delete(state.robot_id);
          else outage.set(state.robot_id, arrivedAtMs);
        }
        states.set(state.robot_id, state);
        lastStateAt.set(state.robot_id, arrivedAtMs);
        emit(`state:${state.robot_id}`);
        for (const listener of [...(stateListeners.get(state.robot_id) ?? [])]) listener(state);
        refreshStale(state.robot_id);
        return;
      }
      case 'plot':
        for (const listener of [...(plotListeners.get(message.robot_id) ?? [])]) listener(message);
        return;
      case 'events': {
        const accepted: Event[] = [];
        let expected = lastEventSeq;
        for (const event of message.events) {
          if (expected !== null && event.seq !== expected + 1) {
            // A defect that must not show as a silent gap: reconnect and resume.
            appendEvents(accepted);
            gapReconnect(socket);
            return;
          }
          accepted.push(event);
          expected = event.seq;
        }
        appendEvents(accepted);
        return;
      }
      default:
        // bye and error: the close that follows is what matters
        return;
    }
  }

  function appendEvents(batch: Event[]): void {
    if (batch.length === 0) return;
    const last = batch[batch.length - 1];
    if (last !== undefined) lastEventSeq = last.seq;
    const merged = events.concat(batch);
    events = merged.length > MAX_EVENTS ? merged.slice(merged.length - MAX_EVENTS) : merged;
    for (const event of batch) {
      if (event.kind === 'selftest') {
        if (event.data.what === 'started') setSelfTestRunning(true);
        else setSelfTestRunning(false);
      }
    }
    emit('events');
  }

  function gapReconnect(socket: SocketLike): void {
    if (sockets.telemetry !== socket) return;
    detach('telemetry');
    setStatus('telemetry', 'closed');
    scheduleRetry('telemetry');
  }

  // ---- control messages and pings ----------------------------------------------------------

  /** Sends one control message. Returns false (and sends nothing) when the socket is not open. */
  function sendControl(message: Record<string, unknown>): boolean {
    const socket = sockets.control;
    if (socket === null || status.control !== 'open') return false;
    try {
      socket.send(JSON.stringify({ ...message, t_ms: performance.now() }));
    } catch {
      return false;
    }
    return true;
  }

  function sendPing(): void {
    lastPingAtMs = performance.now();
    sendControl({ type: 'ping', n: pingN });
    pingN += 1;
    pingsSent += 1;
  }

  function pingDelayMs(): number {
    if (pingsSent < TIME_SYNC_PINGS) return TIME_SYNC_GAP_MS;
    const settings = controlSettings;
    if (settings === null) return 1000;
    return selfTestRunning ? settings.selftestPing : settings.ping;
  }

  function schedulePing(delay: number): void {
    if (pingTimer !== null) clearTimeout(pingTimer);
    pingTimer = setTimeout(() => {
      pingTimer = null;
      if (status.control !== 'open') return;
      sendPing();
      schedulePing(pingDelayMs());
    }, delay);
  }

  function stopPings(): void {
    if (pingTimer !== null) clearTimeout(pingTimer);
    pingTimer = null;
    if (reportTimer !== null) clearInterval(reportTimer);
    reportTimer = null;
  }

  function sendSelfTestReport(): void {
    sendControl({
      type: 'selftest_report',
      document_visible: documentVisible(),
      plots_visible: visibility.plotsVisible,
      viewer_visible: visibility.viewerVisible,
    });
  }

  /** Re-times the pings and starts or stops the once-a-second report. */
  function applySelfTestTimers(): void {
    if (status.control !== 'open') return;
    if (pingsSent >= TIME_SYNC_PINGS) {
      const elapsed = performance.now() - lastPingAtMs;
      schedulePing(Math.max(0, pingDelayMs() - elapsed));
    }
    if (selfTestRunning && reportTimer === null) {
      reportTimer = setInterval(sendSelfTestReport, SELFTEST_REPORT_MS);
    } else if (!selfTestRunning && reportTimer !== null) {
      clearInterval(reportTimer);
      reportTimer = null;
    }
  }

  function onControl(message: ControlServerMessage): void {
    switch (message.type) {
      case 'welcome':
        controlSettings = {
          ping: message.settings.ping_interval_ms,
          selftestPing: message.settings.selftest_ping_interval_ms,
        };
        if (message.selftest_running) selfTestRunning = true;
        opened('control');
        pingsSent = 0;
        sendPing();
        schedulePing(pingDelayMs());
        applySelfTestTimers();
        return;
      case 'pong': {
        const changedSync = timeSynced !== message.time_synced;
        timeSynced = message.time_synced;
        lastPongAgeMs = message.age_ms;
        if (changedSync) connectionChanged();
        else connection = buildConnection();
        return;
      }
      case 'control_state':
        controls.set(message.robot_id, {
          lock: message.lock,
          youHold: message.you_hold,
          code: message.code,
          message: message.message,
        });
        emit(`control:${message.robot_id}`);
        return;
      case 'motion_state':
        if (message.status === 'refused' || message.status === 'ended') {
          heartbeatCounts.delete(message.motion_id);
        }
        for (const listener of [...(motionListeners.get(message.robot_id) ?? [])]) {
          listener(message);
        }
        return;
      default:
        return;
    }
  }

  // ---- the public object -------------------------------------------------------------------

  function addTo<T>(map: Map<string, Set<T>>, key: string, value: T): () => void {
    let set = map.get(key);
    if (set === undefined) {
      set = new Set();
      map.set(key, set);
    }
    set.add(value);
    return (): void => {
      set.delete(value);
    };
  }

  connection = buildConnection();

  return {
    start(): void {
      if (started) return;
      started = true;
      lastStaleTickMs = performance.now();
      skippedLastTick = false;
      staleTimer = setInterval(staleTick, STALE_CHECK_MS);
      void boot();
    },
    stop(): void {
      started = false;
      closeSockets();
      if (staleTimer !== null) clearInterval(staleTimer);
      if (healthTimer !== null) clearInterval(healthTimer);
      staleTimer = null;
      healthTimer = null;
    },
    getBootstrap: () => bootstrap,
    getConnection: () => connection ?? buildConnection(),
    getState: (robotId) => states.get(robotId) ?? null,
    isStale: (robotId) => staleNow.get(robotId) ?? true,
    getEvents: () => events,
    getSelfTestRunning: () => selfTestRunning,
    getControl: (robotId) => controls.get(robotId) ?? null,
    requestLock: (robotId) => {
      sendControl({ type: 'lock_request', robot_id: robotId });
    },
    takeOver: (robotId) => {
      sendControl({ type: 'take_over', robot_id: robotId });
    },
    releaseLock: (robotId) => {
      sendControl({ type: 'lock_release', robot_id: robotId });
    },
    startMotion: (robotId, motion) => {
      const motionId = crypto.randomUUID();
      const sent = sendControl({
        type: 'motion_start',
        robot_id: robotId,
        motion_id: motionId,
        motion,
      });
      if (!sent) return null;
      heartbeatCounts.set(motionId, 0);
      return motionId;
    },
    motionHeartbeat: (robotId, motionId) => {
      const n = (heartbeatCounts.get(motionId) ?? 0) + 1;
      heartbeatCounts.set(motionId, n);
      return sendControl({ type: 'motion_heartbeat', robot_id: robotId, motion_id: motionId, n });
    },
    stopMotion: (robotId, motionId, reason) => {
      heartbeatCounts.delete(motionId);
      sendControl({ type: 'motion_stop', robot_id: robotId, motion_id: motionId, reason });
    },
    onMotionState: (robotId, listener) => addTo(motionListeners, robotId, listener),
    subscribe: (topic, listener) => addTo(topics, topic, listener),
    onState: (robotId, listener) => addTo(stateListeners, robotId, listener),
    onPlot: (robotId, listener) => addTo(plotListeners, robotId, listener),
    setPlotsWanted(owner, wanted): void {
      if (wanted) plotOwners.add(owner);
      else plotOwners.delete(owner);
      const now = plotOwners.size > 0;
      if (now !== lastSentPlots && status.telemetry === 'open') {
        lastSentPlots = now;
        sockets.telemetry?.send(JSON.stringify({ type: 'subscribe', robots: null, plots: now }));
      }
    },
    setSelfTestVisibility(report): void {
      visibility = { ...report };
    },
  };
}
