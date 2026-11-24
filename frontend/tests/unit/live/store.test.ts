import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../../src/api/client.ts';
import { createLiveStore, type LiveStore } from '../../../src/live/store.ts';
import {
  FakeSocket,
  TEST_SCHEMA,
  bootstrap,
  fakeApi,
  feedback,
  noticeEvent,
  plotMessage,
  robotState,
} from './fixtures.ts';

function errorBody(code: string): ApiError['body'] {
  return { code, message: code, robot_id: null, details: {} } as ApiError['body'];
}

interface Harness {
  store: LiveStore;
  sockets: FakeSocket[];
  reload: ReturnType<typeof vi.fn>;
  api: ReturnType<typeof fakeApi>;
  tel: () => FakeSocket;
  ctl: () => FakeSocket;
}

function setup(handlers: Record<string, () => unknown> = {}): Harness {
  const sockets: FakeSocket[] = [];
  const reload = vi.fn();
  const api = fakeApi({ '/bootstrap': () => bootstrap(), ...handlers });
  const store = createLiveStore(api, {
    createSocket: (path) => {
      const socket = new FakeSocket(path);
      sockets.push(socket);
      return socket;
    },
    reload,
    schemaSha256: TEST_SCHEMA,
    documentVisible: () => true,
  });
  const latest = (path: string) => (): FakeSocket => {
    const found = [...sockets].reverse().find((s) => s.path === path);
    if (found === undefined) throw new Error(`no socket for ${path}`);
    return found;
  };
  return {
    store,
    sockets,
    reload,
    api,
    tel: latest('/ws/telemetry'),
    ctl: latest('/ws/control'),
  };
}

const telemetryWelcome = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  type: 'welcome',
  instance_id: 'inst-1',
  server_version: '0.1.0',
  ui_build_id: 'build-1',
  started_utc: 'x',
  t_ms: 0,
  events_reset: true,
  next_event_seq: 1,
  selftest_running: false,
  ...extra,
});

const controlWelcome = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  type: 'welcome',
  instance_id: 'inst-1',
  client_id: 'client-1',
  client_label: 'Tab',
  settings: bootstrap().control,
  selftest_running: false,
  ...extra,
});

async function goLive(h: Harness): Promise<void> {
  h.store.start();
  await vi.advanceTimersByTimeAsync(0);
  h.tel().open();
  h.tel().receive(telemetryWelcome());
  h.ctl().open();
  h.ctl().receive(controlWelcome());
}

beforeEach(() => {
  vi.useFakeTimers();
  sessionStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('boot', () => {
  it('opens both sockets after a good bootstrap and becomes live', async () => {
    const h = setup();
    h.store.start();
    expect(h.store.getConnection().phase).toBe('booting');
    await vi.advanceTimersByTimeAsync(0);
    expect(h.sockets.map((s) => s.path).sort()).toEqual(['/ws/control', '/ws/telemetry']);
    expect(h.store.getBootstrap()?.instance_id).toBe('inst-1');
    h.tel().open();
    h.tel().receive(telemetryWelcome());
    expect(h.store.getConnection().phase).toBe('booting');
    h.ctl().open();
    h.ctl().receive(controlWelcome());
    expect(h.store.getConnection()).toMatchObject({
      phase: 'live',
      telemetry: 'open',
      control: 'open',
    });
    expect(h.api.sends).toEqual([]);
  });

  it('refuses with schema_mismatch when the hashes differ', async () => {
    const h = setup({ '/bootstrap': () => ({ ...bootstrap(), api_schema_sha256: 'other' }) });
    h.store.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'schema_mismatch' });
    expect(h.store.getConnection().phase).toBe('refused');
    expect(h.sockets).toHaveLength(0);
  });

  it('refuses with build_mismatch on 409', async () => {
    const h = setup({
      '/bootstrap': () => {
        throw new ApiError(409, errorBody('build_mismatch'));
      },
    });
    h.store.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'build_mismatch' });
    expect(h.sockets).toHaveLength(0);
  });

  it('refuses with server_restarted on 401', async () => {
    const h = setup({
      '/bootstrap': () => {
        throw new ApiError(401, errorBody('token_invalid'));
      },
    });
    h.store.start();
    await vi.advanceTimersByTimeAsync(0);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'server_restarted' });
  });

  it.each([0, 500, 503])(
    'is server_unreachable on status %i, asks /health every 2 s and reloads once it answers',
    async (status) => {
      let healthUp = false;
      const h = setup({
        '/bootstrap': () => {
          throw new ApiError(status, errorBody('internal'));
        },
        '/health': () => {
          if (!healthUp) throw new ApiError(0, errorBody('internal'));
          return { instance_id: 'inst-2' };
        },
      });
      h.store.start();
      await vi.advanceTimersByTimeAsync(0);
      expect(h.store.getConnection().refusal).toEqual({ kind: 'server_unreachable' });
      await vi.advanceTimersByTimeAsync(4000);
      expect(h.api.calls.filter((c) => c === '/health')).toHaveLength(2);
      expect(h.reload).not.toHaveBeenCalled();
      healthUp = true;
      await vi.advanceTimersByTimeAsync(2000);
      expect(h.reload).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(10_000);
      expect(h.reload).toHaveBeenCalledTimes(1);
    },
  );

  it('sends the hello messages with the stored event position', async () => {
    const h = setup();
    h.store.setPlotsWanted('plots', true);
    await goLive(h);
    expect(h.tel().sent[0]).toMatchObject({
      type: 'hello',
      token: 'tok',
      build_id: 'build-1',
      client_id: 'client-1',
      robots: null,
      plots: true,
      instance_id: 'inst-1',
      last_event_seq: null,
    });
    expect(h.ctl().sent[0]).toMatchObject({ type: 'hello', token: 'tok', client_id: 'client-1' });
    expect(typeof h.ctl().sent[0]?.t_ms).toBe('number');
  });
});

describe('close codes and reconnecting', () => {
  it('4401 gives server_restarted and nothing reconnects', async () => {
    const h = setup();
    await goLive(h);
    const count = h.sockets.length;
    h.tel().serverClose(4401);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'server_restarted' });
    expect(h.ctl().closedByClient).toBe(true);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.sockets).toHaveLength(count);
  });

  it('4409 gives build_mismatch and is final', async () => {
    const h = setup();
    await goLive(h);
    const count = h.sockets.length;
    h.ctl().serverClose(4409);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'build_mismatch' });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.sockets).toHaveLength(count);
  });

  it('4410 draws a new client id and reconnects', async () => {
    const h = setup();
    await goLive(h);
    sessionStorage.setItem('cr3-client-id', 'old');
    h.ctl().serverClose(4410);
    expect(sessionStorage.getItem('cr3-client-id')).not.toBe('old');
    const count = h.sockets.length;
    await vi.advanceTimersByTimeAsync(500);
    expect(h.sockets).toHaveLength(count + 1);
  });

  it('1001 gives server_stopped and retries; recovery clears it', async () => {
    const h = setup();
    await goLive(h);
    h.tel().serverClose(1001);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'server_stopped' });
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    expect(h.store.getConnection().refusal).toBeNull();
    expect(h.store.getConnection().phase).toBe('live');
  });

  it('1012 is treated exactly as 1001: server_stopped, retry, recovery clears it', async () => {
    const h = setup();
    await goLive(h);
    h.tel().serverClose(1012);
    expect(h.store.getConnection().refusal).toEqual({ kind: 'server_stopped' });
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    expect(h.store.getConnection().refusal).toBeNull();
    expect(h.store.getConnection().phase).toBe('live');
  });

  it('retries with delays 0.5, 1, 2, 2 s and reports reconnecting', async () => {
    const h = setup();
    await goLive(h);
    h.tel().serverClose(1006);
    expect(h.store.getConnection().phase).toBe('reconnecting');
    const seen = (): number => h.sockets.filter((s) => s.path === '/ws/telemetry').length;
    const base = seen();
    for (const [index, delay] of [500, 1000, 2000, 2000].entries()) {
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(seen()).toBe(base + index);
      await vi.advanceTimersByTimeAsync(1);
      expect(seen()).toBe(base + index + 1);
      h.tel().serverClose(1006); // never opened: still failing
    }
    expect(h.store.getConnection().phase).toBe('reconnecting');
  });

  it('resets the delay after a successful reconnect', async () => {
    const h = setup();
    await goLive(h);
    h.tel().serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    h.tel().serverClose(1006);
    const count = h.sockets.length;
    await vi.advanceTimersByTimeAsync(500);
    expect(h.sockets).toHaveLength(count + 1);
  });

  it('never sends a REST command while reconnecting', async () => {
    const h = setup();
    await goLive(h);
    h.tel().serverClose(1006);
    h.ctl().serverClose(1006);
    await vi.advanceTimersByTimeAsync(5000);
    expect(h.api.sends).toEqual([]);
  });
});

describe('events', () => {
  it('appends in order and resumes with last_event_seq', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive({ type: 'events', events: [noticeEvent(5), noticeEvent(6)] });
    expect(h.store.getEvents().map((e) => e.seq)).toEqual([5, 6]);
    h.tel().serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    expect(h.tel().sent[0]).toMatchObject({
      type: 'hello',
      last_event_seq: 6,
      instance_id: 'inst-1',
    });
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    h.tel().receive({ type: 'events', events: [noticeEvent(7)] });
    expect(h.store.getEvents().map((e) => e.seq)).toEqual([5, 6, 7]);
  });

  it('empties the list on events_reset', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive({ type: 'events', events: [noticeEvent(5), noticeEvent(6)] });
    h.tel().serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ events_reset: true }));
    expect(h.store.getEvents()).toEqual([]);
    h.tel().receive({ type: 'events', events: [noticeEvent(40)] });
    expect(h.store.getEvents().map((e) => e.seq)).toEqual([40]);
  });

  it('closes and reconnects with last_event_seq when a seq is skipped or repeated', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive({ type: 'events', events: [noticeEvent(1), noticeEvent(2)] });
    const first = h.tel();
    first.receive({ type: 'events', events: [noticeEvent(4)] });
    expect(first.closedByClient).toBe(true);
    expect(h.store.getConnection().telemetry).toBe('closed');
    expect(h.store.getEvents().map((e) => e.seq)).toEqual([1, 2]);
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    expect(h.tel()).not.toBe(first);
    expect(h.tel().sent[0]).toMatchObject({ last_event_seq: 2 });
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    const second = h.tel();
    second.receive({ type: 'events', events: [noticeEvent(2)] });
    expect(second.closedByClient).toBe(true);
  });

  it('keeps at most 5000 events', async () => {
    const h = setup();
    await goLive(h);
    const batch = (from: number, to: number) =>
      Array.from({ length: to - from + 1 }, (_, i) => noticeEvent(from + i));
    h.tel().receive({ type: 'events', events: batch(1, 3000) });
    h.tel().receive({ type: 'events', events: batch(3001, 6000) });
    const events = h.store.getEvents();
    expect(events).toHaveLength(5000);
    expect(events[0]?.seq).toBe(1001);
    expect(events[4999]?.seq).toBe(6000);
  });
});

describe('stale data', () => {
  const stateMessage = (extra = {}) => ({ type: 'state', ...robotState('cr3', 6, extra) });

  it('is stale before any state, then fresh, and stale again after 300 ms of silence (S2)', async () => {
    const h = setup();
    await goLive(h);
    expect(h.store.isStale('cr3')).toBe(true);
    h.tel().receive(stateMessage());
    expect(h.store.isStale('cr3')).toBe(false);
    const listener = vi.fn();
    h.store.subscribe('stale:cr3', listener);
    await vi.advanceTimersByTimeAsync(250);
    expect(h.store.isStale('cr3')).toBe(false);
    await vi.advanceTimersByTimeAsync(150);
    expect(h.store.isStale('cr3')).toBe(true);
    expect(listener).toHaveBeenCalledTimes(1);
    h.tel().receive(stateMessage());
    expect(h.store.isStale('cr3')).toBe(true); // an outage ends only when data flows again
    await vi.advanceTimersByTimeAsync(100);
    h.tel().receive(stateMessage());
    expect(h.store.isStale('cr3')).toBe(false);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  /** Makes `performance.now()` jump forward, as if the main thread had been blocked. */
  function blockMainThread(): (ms: number) => void {
    const realNow = performance.now.bind(performance);
    let offsetMs = 0;
    vi.spyOn(performance, 'now').mockImplementation(() => realNow() + offsetMs);
    return (ms) => {
      offsetMs += ms;
    };
  }

  it('does not count time the page itself was blocked as silence from the server', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    const block = blockMainThread();
    // Long blocks while data keeps flowing: the tick after each block must not judge; the
    // queued message arrives before the next tick.
    for (let i = 0; i < 5; i += 1) {
      block(600);
      await vi.advanceTimersByTimeAsync(100);
      expect(h.store.isStale('cr3')).toBe(false);
      h.tel().receive(stateMessage());
      await vi.advanceTimersByTimeAsync(100);
      expect(h.store.isStale('cr3')).toBe(false);
    }
  });

  it('shows a real loss within 300 ms plus one tick after a single long block', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    const block = blockMainThread();
    block(600);
    await vi.advanceTimersByTimeAsync(100);
    expect(h.store.isStale('cr3')).toBe(false);
    await vi.advanceTimersByTimeAsync(100);
    expect(h.store.isStale('cr3')).toBe(true);
  });

  it('shows a real loss within 300 ms plus one tick when ticks are on time', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    await vi.advanceTimersByTimeAsync(300);
    expect(h.store.isStale('cr3')).toBe(false);
    await vi.advanceTimersByTimeAsync(100);
    expect(h.store.isStale('cr3')).toBe(true);
  });

  it('shows a real loss under steady late ticks within 300 ms plus two tick intervals', async () => {
    const h = setup();
    await goLive(h);
    const block = blockMainThread();
    // Steady load: every tick about 250 ms after the last (100 ms plus 150 ms of lateness).
    for (let i = 0; i < 4; i += 1) {
      block(150);
      await vi.advanceTimersByTimeAsync(100);
      h.tel().receive(stateMessage());
    }
    expect(h.store.isStale('cr3')).toBe(false);
    const lossAt = performance.now();
    let detectedAfterMs = -1;
    for (let i = 0; i < 20 && detectedAfterMs < 0; i += 1) {
      block(150);
      await vi.advanceTimersByTimeAsync(100);
      if (h.store.isStale('cr3')) detectedAfterMs = performance.now() - lossAt;
    }
    expect(detectedAfterMs).toBeGreaterThan(0);
    // Bound: 300 ms + 2 tick intervals of 250 ms = 800 ms (every second tick judges).
    expect(detectedAfterMs).toBeLessThanOrEqual(800);
  });

  it('one outage is one stale period however the stream recovers', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    const flips: boolean[] = [];
    h.store.subscribe('stale:cr3', () => flips.push(h.store.isStale('cr3')));
    await vi.advanceTimersByTimeAsync(1000); // silence
    expect(flips).toEqual([true]);
    // A first late batch (several messages at once), a pause below the limit, then steady data.
    h.tel().receive(stateMessage());
    expect(h.store.isStale('cr3')).toBe(true);
    await vi.advanceTimersByTimeAsync(200);
    for (let i = 0; i < 20; i += 1) {
      h.tel().receive(stateMessage());
      await vi.advanceTimersByTimeAsync(100);
    }
    expect(h.store.isStale('cr3')).toBe(false);
    expect(flips).toEqual([true, false]);
  });

  it('a pause longer than the limit during recovery keeps stale and still gives one period', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    const flips: boolean[] = [];
    h.store.subscribe('stale:cr3', () => flips.push(h.store.isStale('cr3')));
    await vi.advanceTimersByTimeAsync(1000);
    h.tel().receive(stateMessage());
    await vi.advanceTimersByTimeAsync(500); // a long pause right after the first message
    for (let i = 0; i < 10; i += 1) {
      h.tel().receive(stateMessage());
      await vi.advanceTimersByTimeAsync(100);
    }
    expect(h.store.isStale('cr3')).toBe(false);
    expect(flips).toEqual([true, false]);
  });

  it('is stale while the telemetry socket is not open (S1) and recovers', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage());
    h.tel().serverClose(1006);
    expect(h.store.isStale('cr3')).toBe(true);
    expect(h.store.getState('cr3')?.robot_id).toBe('cr3'); // keeps its last values
    await vi.advanceTimersByTimeAsync(500);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ events_reset: false }));
    h.tel().receive(stateMessage());
    await vi.advanceTimersByTimeAsync(100);
    h.tel().receive(stateMessage()); // data flowing again: a second message ends the outage
    expect(h.store.isStale('cr3')).toBe(false);
  });

  it('is stale when feedback is null or not fresh (S3) and recovers', async () => {
    const h = setup();
    await goLive(h);
    h.tel().receive(stateMessage({ feedback: null }));
    expect(h.store.isStale('cr3')).toBe(true);
    h.tel().receive(stateMessage({ feedback: feedback(6, { fresh: false }) }));
    expect(h.store.isStale('cr3')).toBe(true);
    h.tel().receive(stateMessage());
    expect(h.store.isStale('cr3')).toBe(false);
  });

  it('calls onState for every message', async () => {
    const h = setup();
    await goLive(h);
    const listener = vi.fn();
    h.store.onState('cr3', listener);
    for (let i = 0; i < 5; i++) h.tel().receive(stateMessage({ seq: i }));
    expect(listener).toHaveBeenCalledTimes(5);
  });
});

describe('plots', () => {
  it('passes batches to listeners and subscribes while any owner wants plots', async () => {
    const h = setup();
    await goLive(h);
    const listener = vi.fn();
    h.store.onPlot('cr3', listener);
    h.tel().receive(plotMessage('cr3', 1));
    expect(listener).toHaveBeenCalledTimes(1);
    h.store.setPlotsWanted('a', true);
    h.store.setPlotsWanted('b', true);
    h.store.setPlotsWanted('a', false);
    h.store.setPlotsWanted('b', false);
    expect(h.tel().sent.slice(1)).toEqual([
      { type: 'subscribe', robots: null, plots: true },
      { type: 'subscribe', robots: null, plots: false },
    ]);
  });
});

describe('pings and the self-test', () => {
  const pingTimes = (h: Harness): number[] =>
    h
      .ctl()
      .sent.filter((m) => m.type === 'ping')
      .map((m) => m.t_ms as number);

  it('sends five pings 50 ms apart, then one a second', async () => {
    const h = setup();
    await goLive(h);
    const start = performance.now();
    await vi.advanceTimersByTimeAsync(210);
    expect(pingTimes(h).map((t) => Math.round(t - start))).toEqual([0, 50, 100, 150, 200]);
    await vi.advanceTimersByTimeAsync(3000);
    expect(pingTimes(h)).toHaveLength(5 + 3);
  });

  it('switches to the self-test interval and sends a report a second', async () => {
    const h = setup();
    await goLive(h);
    await vi.advanceTimersByTimeAsync(1300);
    const before = pingTimes(h).length;
    h.store.setSelfTestVisibility({ plotsVisible: true, viewerVisible: false });
    h.tel().receive({
      type: 'events',
      events: [
        noticeEvent(1, {
          kind: 'selftest',
          data: { what: 'started', test_id: 't', verdict: null },
        } as never),
      ],
    });
    expect(h.store.getSelfTestRunning()).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(pingTimes(h).length - before).toBeGreaterThanOrEqual(9);
    expect(pingTimes(h).length - before).toBeLessThanOrEqual(11);
    const reports = h.ctl().sent.filter((m) => m.type === 'selftest_report');
    expect(reports).toHaveLength(1);
    expect(reports[0]).toMatchObject({
      document_visible: true,
      plots_visible: true,
      viewer_visible: false,
    });
    h.tel().receive({
      type: 'events',
      events: [
        noticeEvent(2, {
          kind: 'selftest',
          data: { what: 'finished', test_id: 't', verdict: 'pass' },
        } as never),
      ],
    });
    expect(h.store.getSelfTestRunning()).toBe(false);
    const count = h.ctl().sent.length;
    await vi.advanceTimersByTimeAsync(2500);
    // back to one ping a second, no more reports
    expect(h.ctl().sent.length - count).toBeLessThanOrEqual(3);
    expect(
      h
        .ctl()
        .sent.slice(count)
        .some((m) => m.type === 'selftest_report'),
    ).toBe(false);
  });

  it('starts at the self-test interval when the welcome says one is running', async () => {
    const h = setup();
    h.store.start();
    await vi.advanceTimersByTimeAsync(0);
    h.tel().open();
    h.tel().receive(telemetryWelcome({ selftest_running: true }));
    h.ctl().open();
    h.ctl().receive(controlWelcome({ selftest_running: true }));
    expect(h.store.getSelfTestRunning()).toBe(true);
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.ctl().sent.filter((m) => m.type === 'selftest_report')).toHaveLength(1);
  });

  it('records the pong age and time sync', async () => {
    const h = setup();
    await goLive(h);
    h.ctl().receive({ type: 'pong', n: 0, t_ms: 0, server_t_ms: 5, age_ms: 7, time_synced: true });
    expect(h.store.getConnection().lastPongAgeMs).toBe(7);
    expect(h.store.getConnection().timeSynced).toBe(true);
  });
});

describe('control lock (Phase 2)', () => {
  const lock = {
    available: true,
    holder_client_id: 'client-1',
    holder_label: 'Tab',
    since_ms: 1,
  };

  it('keeps the newest control_state per robot and tells its topic', async () => {
    const h = setup();
    await goLive(h);
    const heard = vi.fn();
    h.store.subscribe('control:cr3', heard);
    expect(h.store.getControl('cr3')).toBeNull();
    h.ctl().receive({
      type: 'control_state',
      robot_id: 'cr3',
      lock,
      you_hold: true,
      code: null,
      message: '',
    });
    expect(h.store.getControl('cr3')).toEqual({ lock, youHold: true, code: null, message: '' });
    expect(heard).toHaveBeenCalledTimes(1);
    h.ctl().receive({
      type: 'control_state',
      robot_id: 'cr3',
      lock: { ...lock, holder_client_id: 'other', holder_label: 'Bench' },
      you_hold: false,
      code: 'lock_held',
      message: 'Bench has control.',
    });
    expect(h.store.getControl('cr3')?.youHold).toBe(false);
    expect(h.store.getControl('cr3')?.code).toBe('lock_held');
    expect(heard).toHaveBeenCalledTimes(2);
  });

  it('sends one message per call, never repeats it and never queues', async () => {
    const h = setup();
    await goLive(h);
    const before = h.ctl().sent.length;
    h.store.requestLock('cr3');
    h.store.takeOver('cr3');
    h.store.releaseLock('cr3');
    const sent = h.ctl().sent.slice(before);
    expect(sent.map((m) => [m.type, m.robot_id])).toEqual([
      ['lock_request', 'cr3'],
      ['take_over', 'cr3'],
      ['lock_release', 'cr3'],
    ]);
    expect(sent.every((m) => typeof m.t_ms === 'number')).toBe(true);
    await vi.advanceTimersByTimeAsync(500);
    expect(h.ctl().sent.filter((m) => m.type === 'take_over')).toHaveLength(1);
  });

  it('sends nothing while the control socket is not open, and does not queue it', async () => {
    const h = setup();
    h.store.start();
    await vi.advanceTimersByTimeAsync(0);
    h.store.requestLock('cr3');
    h.ctl().open();
    h.ctl().receive(controlWelcome());
    expect(h.ctl().sent.filter((m) => m.type === 'lock_request')).toHaveLength(0);
  });
});
