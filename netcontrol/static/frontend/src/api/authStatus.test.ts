import { afterEach, describe, expect, it, vi } from 'vitest';

import { authStatusQueryOptions, type AuthStatus } from './auth';
import { getCsrfToken, setCsrfToken } from './client';

type StatusFn = (context: { signal: AbortSignal }) => Promise<AuthStatus>;
const fetchStatus = authStatusQueryOptions.queryFn as unknown as StatusFn;

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

describe('the auth status query and the CSRF token', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it('caches the token of the reply and clears it for a signed-out reply', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ authenticated: true, csrf_token: 'fresh' })));
    await fetchStatus({ signal: new AbortController().signal });
    expect(getCsrfToken()).toBe('fresh');

    vi.stubGlobal('fetch', vi.fn(async () => json({ authenticated: false })));
    await fetchStatus({ signal: new AbortController().signal });
    expect(getCsrfToken()).toBeNull();
  });

  it('leaves the token alone when the request was cancelled before its reply was read', async () => {
    setCsrfToken('current');
    const controller = new AbortController();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        // A newer request replaced this one while its reply was on the way.
        controller.abort();
        return json({ authenticated: false });
      }),
    );

    await fetchStatus({ signal: controller.signal });

    expect(getCsrfToken()).toBe('current');
  });
});
