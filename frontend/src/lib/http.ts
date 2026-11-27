import { getClientEnv } from '@/lib/env';
import { getAccessToken } from '@/lib/supabase';

export class ApiError extends Error {
  status: number;
  detail: string;
  retryAfterSeconds: number | null;
  isNetworkError: boolean;

  constructor(
    message: string,
    opts: {
      status?: number;
      detail?: string;
      retryAfterSeconds?: number | null;
      isNetworkError?: boolean;
    } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = opts.status ?? 0;
    this.detail = opts.detail ?? message;
    this.retryAfterSeconds = opts.retryAfterSeconds ?? null;
    this.isNetworkError = opts.isNetworkError ?? false;
  }
}

export interface HttpOptions extends RequestInit {
  timeoutMs?: number;
}

export async function requestJson<T>(path: string, opts: HttpOptions = {}): Promise<T> {
  const { apiBaseUrl } = getClientEnv();
  const token = await getAccessToken();
  const headers = new Headers(opts.headers);
  if (!headers.has('Content-Type') && opts.body !== undefined) {
    headers.set('Content-Type', 'application/json');
  }
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  const controller = new AbortController();
  const timeout = opts.timeoutMs ?? 20_000;
  const timer = globalThis.setTimeout(() => controller.abort(), timeout);

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}${path}`, {
      ...opts,
      headers,
      signal: opts.signal ?? controller.signal,
    });
  } catch (err) {
    globalThis.clearTimeout(timer);
    throw new ApiError(
      err instanceof Error ? err.message : 'Network failure reaching Footnote API.',
      { status: 0, isNetworkError: true },
    );
  } finally {
    globalThis.clearTimeout(timer);
  }

  if (!response.ok) {
    const retryHeader = response.headers.get('Retry-After');
    const retrySec = retryHeader ? Number.parseInt(retryHeader, 10) : NaN;
    let detail = response.statusText || 'Request failed';
    try {
      const payload = (await response.json()) as { detail?: string };
      if (typeof payload.detail === 'string') {
        detail = payload.detail;
      }
    } catch {
      // Ignore non-JSON error body cleanly
    }
    throw new ApiError(detail, {
      status: response.status,
      detail,
      retryAfterSeconds: Number.isFinite(retrySec) ? retrySec : null,
      isNetworkError: false,
    });
  }

  return (await response.json()) as T;
}
