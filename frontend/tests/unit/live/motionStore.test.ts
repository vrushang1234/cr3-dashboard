import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createLiveStore, type LiveStore } from '../../../src/live/store.ts';
import { FakeSocket, TEST_SCHEMA, bootstrap, fakeApi } from './fixtures.ts';

interface Harness {
  store: LiveStore;
  ctl: () => FakeSocket;
}

async function goLive(): Promise<Harness> {
  const sockets: FakeSocket[] = [];
  const store = createLiveStore(fakeApi({ '/bootstrap': () => bootstrap() }), {
    createSocket: (path) => {
      const socket = new FakeSocket(path);
      sockets.push(socket);
      return socket;
    },
    reload: vi.fn(),
    schemaSha256: TEST_SCHEMA,
    documentVisible: () => true,
  });
  const find = (path: string): FakeSocket => {
    const found = [...sockets].reverse().find((s) => s.path === path);
    if (found === undefined) throw new Error(`no socket for ${path}`);
    return found;
  };
  store.start();
  await vi.advanceTimersByTimeAsync(0);
  find('/ws/telemetry').open();
  find('/ws/telemetry').receive({
    type: 'welcome',
    instance_id: 'inst-1',
    server_version: '0.1.0',
    ui_build_id: 'build-1',
    started_utc: 'x',
    t_ms: 0,
    events_reset: true,
    next_event_seq: 1,
    selftest_running: false,
  });
  find('/ws/control').open();
  find('/ws/control').receive({
    type: 'welcome',
    instance_id: 'inst-1',
    client_id: 'client-1',
    client_label: 'Tab',
    settings: bootstrap().control,
    selftest_running: false,
  });
  return { store, ctl: () => find('/ws/control') };
}

const motions = (h: Harness): Record<string, unknown>[] =>
  h.ctl().sent.filter((m) => String(m.type).startsWith('motion_'));

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('motion messages of the live store', () => {
  it('startMotion sends one motion_start with a new id and returns it', async () => {
    const h = await goLive();
    const a = h.store.startMotion('cr3', { kind: 'joint_jog', joint: 2, direction: -1 });
    const b = h.store.startMotion('cr3', { kind: 'plan', plan_id: 'p1' });
    expect(a).not.toBeNull();
    expect(b).not.toBeNull();
    expect(a).not.toBe(b);
    expect(motions(h)).toMatchObject([
      {
        type: 'motion_start',
        robot_id: 'cr3',
        motion_id: a,
        motion: { kind: 'joint_jog', joint: 2, direction: -1 },
      },
      { type: 'motion_start', motion_id: b, motion: { kind: 'plan', plan_id: 'p1' } },
    ]);
    expect(typeof motions(h)[0]?.t_ms).toBe('number');
  });

  it('sends nothing, and says so, when the control socket is not open', async () => {
    const h = await goLive();
    const id = h.store.startMotion('cr3', { kind: 'joint_jog', joint: 1, direction: 1 }) ?? '';
    const socket = h.ctl();
    socket.serverClose(1006);
    const before = socket.sent.length;
    expect(h.store.motionHeartbeat('cr3', id)).toBe(false);
    expect(h.store.startMotion('cr3', { kind: 'joint_jog', joint: 1, direction: 1 })).toBeNull();
    h.store.stopMotion('cr3', id, 'pointerup');
    expect(socket.sent.length).toBe(before);
  });

  it('numbers heartbeats from 1 and sends one stop with the reason', async () => {
    const h = await goLive();
    const id = h.store.startMotion('cr3', { kind: 'joint_jog', joint: 1, direction: 1 }) ?? '';
    expect(h.store.motionHeartbeat('cr3', id)).toBe(true);
    expect(h.store.motionHeartbeat('cr3', id)).toBe(true);
    h.store.stopMotion('cr3', id, 'blur');
    expect(motions(h).map((m) => [m.type, m.n ?? m.reason])).toEqual([
      ['motion_start', undefined],
      ['motion_heartbeat', 1],
      ['motion_heartbeat', 2],
      ['motion_stop', 'blur'],
    ]);
  });

  it('passes motion_state to the listeners of that robot and sends nothing back', async () => {
    const h = await goLive();
    const mine: string[] = [];
    const other: string[] = [];
    const off = h.store.onMotionState('cr3', (m) => mine.push(m.status));
    h.store.onMotionState('other', (m) => other.push(m.status));
    const state = (status: string, extra = {}): Record<string, unknown> => ({
      type: 'motion_state',
      robot_id: 'cr3',
      motion_id: 'x',
      status,
      code: null,
      end_reason: null,
      message: '',
      ...extra,
    });
    const before = h.ctl().sent.length;
    h.ctl().receive(state('refused', { code: 'late' }));
    h.ctl().receive(state('ended', { end_reason: 'released' }));
    expect(mine).toEqual(['refused', 'ended']);
    expect(other).toEqual([]);
    off();
    h.ctl().receive(state('started'));
    expect(mine).toHaveLength(2);
    expect(h.ctl().sent.length).toBe(before);
  });
});
