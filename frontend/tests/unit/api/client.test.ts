import { describe, expect, it, vi } from 'vitest';
import { ApiError, createApiClient, newClientId } from '../../../src/api/client.ts';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('ApiClient', () => {
  it('sends the three headers on every request', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(jsonResponse(200, { ok: 1 })));
    const api = createApiClient({ fetch: fetchMock, token: 'tok', buildId: 'b1' });
    await api.get('/bootstrap');
    await api.send('POST', '/diagnostics', { note: 'x' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const call of fetchMock.mock.calls as unknown as [string, RequestInit][]) {
      const headers = call[1].headers as Record<string, string>;
      expect(headers['X-CR3-Token']).toBe('tok');
      expect(headers['X-CR3-Build']).toBe('b1');
      expect(headers['X-CR3-Client']).toBe(api.clientId);
    }
    const [url, init] = (fetchMock.mock.calls as unknown as [string, RequestInit][])[1] ?? [];
    expect(url).toBe('/api/v1/diagnostics');
    expect(init?.method).toBe('POST');
    expect(init?.body).toBe('{"note":"x"}');
  });

  it('maps an error body to ApiError', async () => {
    const error = {
      code: 'build_mismatch',
      message: 'old page',
      robot_id: null,
      details: { server_ui_build_id: 'a', client_build_id: 'b' },
    };
    const api = createApiClient({
      fetch: () => Promise.resolve(jsonResponse(409, { error })),
      token: 't',
      buildId: 'b',
    });
    const err = await api.get('/bootstrap').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(409);
    expect((err as ApiError).body).toEqual(error);
  });

  it('maps an unparseable error answer to code internal', async () => {
    const api = createApiClient({
      fetch: () => Promise.resolve(new Response('<html>boom</html>', { status: 502 })),
      token: 't',
      buildId: 'b',
    });
    const err = (await api.get('/x').catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(502);
    expect(err.body.code).toBe('internal');
  });

  it('maps a network failure to ApiError with status 0', async () => {
    const api = createApiClient({
      fetch: () => Promise.reject(new TypeError('failed')),
      token: 't',
      buildId: 'b',
    });
    const err = (await api.get('/x').catch((e: unknown) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(0);
  });

  it('never repeats a send, even after a failure', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new TypeError('down')));
    const api = createApiClient({ fetch: fetchMock, token: 't', buildId: 'b' });
    await api.send('POST', '/robots/cr3/recordings', {}).catch(() => undefined);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('returns undefined for 204', async () => {
    const api = createApiClient({
      fetch: () => Promise.resolve(new Response(null, { status: 204 })),
      token: 't',
      buildId: 'b',
    });
    await expect(api.send('DELETE', '/x')).resolves.toBeUndefined();
  });

  it('keeps the client id in sessionStorage and replaces it on request', () => {
    const api = createApiClient({ fetch: vi.fn(), token: 't', buildId: 'b' });
    const first = api.clientId;
    expect(createApiClient({ fetch: vi.fn() }).clientId).toBe(first);
    const second = newClientId();
    expect(second).not.toBe(first);
    expect(api.clientId).toBe(second);
  });

  it('reads the token from the page meta tag', () => {
    const meta = document.createElement('meta');
    meta.setAttribute('name', 'cr3-token');
    meta.setAttribute('content', 'from-page');
    document.head.append(meta);
    expect(createApiClient({ fetch: vi.fn() }).token).toBe('from-page');
    meta.remove();
  });
});
