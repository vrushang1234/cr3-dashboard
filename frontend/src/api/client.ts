import type { ErrorBody, ErrorResponse } from './types.ts';

/** A non-2xx answer, or no answer at all (`status` 0). `body` is always a well-formed error body. */
export class ApiError extends Error {
  readonly status: number;
  readonly body: ErrorBody;

  constructor(status: number, body: ErrorBody) {
    super(body.message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
  }
}

export interface ApiClient {
  /** The tab's current client id; changes after `newClientId()`. */
  readonly clientId: string;
  readonly buildId: string;
  /** The per-start token the server put into the page (`<meta name="cr3-token">`). */
  readonly token: string;
  /** May be retried by the caller. */
  get<T>(path: string): Promise<T>;
  /** Sent exactly once: this client never repeats a request that changes something. */
  send<T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T>;
}

export const API_BASE = '/api/v1';
const CLIENT_ID_KEY = 'cr3-client-id';

let memoryId: string | null = null;

function readStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

/** The tab's client id: kept in sessionStorage so a reload keeps it. */
function currentClientId(): string {
  const stored = readStorage()?.getItem(CLIENT_ID_KEY) ?? null;
  if (stored !== null && stored !== '') return stored;
  return memoryId ?? newClientId();
}

/** Draws a new client id and stores it (after close code 4410). Returns it. */
export function newClientId(): string {
  const id = crypto.randomUUID();
  memoryId = id;
  try {
    readStorage()?.setItem(CLIENT_ID_KEY, id);
  } catch {
    /* storage unavailable: the id lives as long as this page */
  }
  return id;
}

function readToken(): string {
  const meta = document.querySelector('meta[name="cr3-token"]');
  return meta?.getAttribute('content') ?? '';
}

function internalBody(message: string): ErrorBody {
  return { code: 'internal', message, robot_id: null, details: {} };
}

function isErrorBody(value: unknown): value is ErrorBody {
  if (typeof value !== 'object' || value === null) return false;
  const v = value as Record<string, unknown>;
  return typeof v.code === 'string' && typeof v.message === 'string';
}

async function toApiError(response: Response): Promise<ApiError> {
  try {
    const parsed = (await response.json()) as Partial<ErrorResponse> | null;
    if (parsed !== null && typeof parsed === 'object' && isErrorBody(parsed.error)) {
      const { code, message, robot_id: robotId, details } = parsed.error;
      return new ApiError(response.status, {
        code,
        message,
        robot_id: robotId,
        details: details,
      });
    }
  } catch {
    /* fall through to the internal error below */
  }
  return new ApiError(response.status, internalBody(`HTTP ${String(response.status)}`));
}

export interface ApiClientOptions {
  /** For tests. Defaults to the global `fetch`. */
  fetch?: typeof fetch;
  token?: string;
  buildId?: string;
}

export function createApiClient(options: ApiClientOptions = {}): ApiClient {
  const doFetch = options.fetch ?? ((input, init) => fetch(input, init));
  const token = options.token ?? readToken();
  const buildId = options.buildId ?? __BUILD_ID__;

  async function request<T>(method: string, path: string, body: unknown): Promise<T> {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      'X-CR3-Token': token,
      'X-CR3-Client': currentClientId(),
      'X-CR3-Build': buildId,
    };
    const init: RequestInit = { method, headers };
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    let response: Response;
    try {
      response = await doFetch(`${API_BASE}${path}`, init);
    } catch {
      throw new ApiError(0, internalBody('The dashboard server did not answer.'));
    }
    if (!response.ok) throw await toApiError(response);
    if (response.status === 204) return undefined as T;
    try {
      return (await response.json()) as T;
    } catch {
      throw new ApiError(response.status, internalBody('The answer could not be read.'));
    }
  }

  return {
    get clientId(): string {
      return currentClientId();
    },
    buildId,
    token,
    get: <T>(path: string) => request<T>('GET', path, undefined),
    send: <T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', path: string, body?: unknown) =>
      request<T>(method, path, body),
  };
}
