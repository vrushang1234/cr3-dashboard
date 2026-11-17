import type { Bootstrap, Event, PlotMessage, RobotState } from '../../../src/api/types.ts';
import type { ConnectionStatus, ControlView, LiveStore, Topic } from '../../../src/live/store.ts';
import { bootstrap as makeBootstrap } from './fixtures.ts';

/** A LiveStore for panel tests: the test sets values and calls the matching `emit`. */
export class FakeLiveStore implements LiveStore {
  bootstrap: Bootstrap | null;
  connection: ConnectionStatus = {
    phase: 'live',
    telemetry: 'open',
    control: 'open',
    refusal: null,
    timeSynced: true,
    lastPongAgeMs: 1,
  };
  states = new Map<string, RobotState>();
  stale = new Map<string, boolean>();
  events: readonly Event[] = [];
  selfTestRunning = false;
  controls = new Map<string, ControlView>();
  lockCalls: string[] = [];
  plotsWanted = new Map<string, boolean>();
  visibility: { plotsVisible: boolean; viewerVisible: boolean } | null = null;
  private readonly topics = new Map<string, Set<() => void>>();
  private readonly stateListeners = new Map<string, Set<(s: RobotState) => void>>();
  private readonly plotListeners = new Map<string, Set<(p: PlotMessage) => void>>();

  constructor(bootstrap: Bootstrap | null = makeBootstrap()) {
    this.bootstrap = bootstrap;
  }

  start(): void {
    // the fake has nothing to start
  }
  stop(): void {
    // the fake has nothing to stop
  }
  getBootstrap = (): Bootstrap | null => this.bootstrap;
  getConnection = (): ConnectionStatus => this.connection;
  getState = (robotId: string): RobotState | null => this.states.get(robotId) ?? null;
  isStale = (robotId: string): boolean => this.stale.get(robotId) ?? false;
  getEvents = (): readonly Event[] => this.events;
  getSelfTestRunning = (): boolean => this.selfTestRunning;
  getControl = (robotId: string): ControlView | null => this.controls.get(robotId) ?? null;
  requestLock = (robotId: string): void => {
    this.lockCalls.push(`lock_request ${robotId}`);
  };
  takeOver = (robotId: string): void => {
    this.lockCalls.push(`take_over ${robotId}`);
  };
  releaseLock = (robotId: string): void => {
    this.lockCalls.push(`lock_release ${robotId}`);
  };
  setControl(robotId: string, view: ControlView): void {
    this.controls.set(robotId, view);
    this.emit(`control:${robotId}`);
  }

  subscribe(topic: Topic, listener: () => void): () => void {
    return add(this.topics, topic, listener);
  }
  onState(robotId: string, listener: (state: RobotState) => void): () => void {
    return add(this.stateListeners, robotId, listener);
  }
  onPlot(robotId: string, listener: (batch: PlotMessage) => void): () => void {
    return add(this.plotListeners, robotId, listener);
  }
  setPlotsWanted(owner: string, wanted: boolean): void {
    this.plotsWanted.set(owner, wanted);
  }
  setSelfTestVisibility(report: { plotsVisible: boolean; viewerVisible: boolean }): void {
    this.visibility = report;
  }

  emit(topic: Topic): void {
    for (const l of [...(this.topics.get(topic) ?? [])]) l();
  }
  pushState(state: RobotState): void {
    this.states.set(state.robot_id, state);
    for (const l of [...(this.stateListeners.get(state.robot_id) ?? [])]) l(state);
    this.emit(`state:${state.robot_id}`);
  }
  setStale(robotId: string, value: boolean): void {
    this.stale.set(robotId, value);
    this.emit(`stale:${robotId}`);
  }
  pushPlot(batch: PlotMessage): void {
    for (const l of [...(this.plotListeners.get(batch.robot_id) ?? [])]) l(batch);
  }
  setEvents(events: readonly Event[]): void {
    this.events = events;
    this.emit('events');
  }
  setConnection(patch: Partial<ConnectionStatus>): void {
    this.connection = { ...this.connection, ...patch };
    this.emit('connection');
  }
}

function add<T>(map: Map<string, Set<T>>, key: string, value: T): () => void {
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
