import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import type { SecurityCheck } from '@/api/settings';

import { type SecurityCheckQuery, SecurityCheckTab, SecurityCheckView } from './SecurityCheckTab';

const state = vi.hoisted(() => ({ query: null as unknown }));

vi.mock('@/api/settings', () => ({ useSecurityCheck: () => state.query }));

const PAYLOAD: SecurityCheck = {
  ok: true,
  transport: { https_enabled: true, https_redirect: false, hsts_enabled: true, hsts_max_age: 31536000 },
  cookies: { session_cookie_secure: true, session_cookie_httponly: true, session_cookie_samesite: 'strict' },
  cors: { allow_origins: ['https://plexus.example.com'], allow_credentials: true },
  auth: { csrf_protected_methods: ['DELETE', 'PATCH', 'POST', 'PUT'], api_token_required: false, api_token_configured: true },
  warnings: [
    'APP_HTTPS_REDIRECT is false: plaintext HTTP requests are not redirected to HTTPS at the app level.',
    'LDAP default role is admin: every account that signs in through it becomes an administrator.',
  ],
};

function query(overrides: Partial<SecurityCheckQuery> = {}): SecurityCheckQuery {
  return {
    data: PAYLOAD,
    error: null,
    isError: false,
    isFetching: false,
    dataUpdatedAt: Date.UTC(2026, 0, 2, 3, 4, 5),
    refetch: () => {},
    ...overrides,
  };
}

const render = () => renderToStaticMarkup(<SecurityCheckTab />);

/** Every element in a tree the view returned, without rendering it. */
function elements(node: ReactNode): { type: unknown; props: Record<string, unknown> }[] {
  if (Array.isArray(node)) return node.flatMap(elements);
  if (!isValidElement(node)) return [];
  const props = node.props as Record<string, unknown>;
  return [{ type: node.type, props }, ...elements(props.children as ReactNode)];
}

describe('SecurityCheckTab', () => {
  beforeEach(() => {
    state.query = query();
  });

  it('lists the warnings first, with their count', () => {
    const html = render();
    expect(html).toContain('2 warnings');
    expect(html).toContain('<li style="overflow-wrap:anywhere">APP_HTTPS_REDIRECT is false');
    expect(html).toContain('LDAP default role is admin');
    expect(html.indexOf('2 warnings')).toBeLessThan(html.indexOf('Transport'));
  });

  it('says there is nothing to fix when there are no warnings', () => {
    state.query = query({ data: { ...PAYLOAD, warnings: [] } });
    const html = render();
    expect(html).toContain('No warnings: nothing to fix.');
    expect(html).not.toContain('<ul');
  });

  it('shows every setting as a labelled row in plain words', () => {
    const html = render();
    expect(html).toContain('<h3 style="margin:0 0 var(--space-3) 0">Session cookie</h3>');
    expect(html).toContain('<dt class="text-muted" style="overflow-wrap:anywhere">HTTPS (APP_HTTPS)</dt><dd style="margin:0;overflow-wrap:anywhere">Yes</dd>');
    expect(html).toContain('Redirect HTTP to HTTPS (APP_HTTPS_REDIRECT)</dt><dd style="margin:0;overflow-wrap:anywhere">No</dd>');
    expect(html).toContain('31,536,000 seconds');
    expect(html).toContain('>strict<');
    expect(html).toContain('>https://plexus.example.com<');
    expect(html).toContain('>DELETE, PATCH, POST, PUT<');
    expect(html).not.toContain('{');
    expect(html).not.toContain('>ok<');
  });

  it('keeps a field or group the page does not know, under its key', () => {
    state.query = query({
      data: {
        ...PAYLOAD,
        transport: { ...PAYLOAD.transport, tls_min_version: '1.2' },
        listeners: { syslog_open: false },
        build: 'abc123',
      },
    });
    const html = render();
    expect(html).toContain('<dt class="text-muted" style="overflow-wrap:anywhere">tls_min_version</dt><dd style="margin:0;overflow-wrap:anywhere">1.2</dd>');
    expect(html).toContain('>listeners</h3>');
    expect(html).toContain('<dt class="text-muted" style="overflow-wrap:anywhere">syslog_open</dt><dd style="margin:0;overflow-wrap:anywhere">No</dd>');
    expect(html).toContain('>Other settings</h3>');
    expect(html).toContain('<dt class="text-muted" style="overflow-wrap:anywhere">build</dt><dd style="margin:0;overflow-wrap:anywhere">abc123</dd>');
  });

  it('shows a failed check with Retry, and asks for admin access on 403', () => {
    state.query = query({ data: undefined, isError: true, error: new Error('Server unavailable') });
    let html = render();
    expect(html).toContain('Failed to load the security check: Server unavailable');
    expect(html).toContain('>Retry<');
    expect(html).not.toContain('Check again');

    state.query = query({ data: undefined, isError: true, error: new ApiError(403, null, 'Forbidden') });
    html = render();
    expect(html).toContain('Admin access is required to run the security check.');
  });

  it('keeps the last result on screen when a new check fails', () => {
    state.query = query({ isError: true, error: new Error('Server unavailable') });
    const html = render();
    expect(html).toContain('Failed to load the security check');
    expect(html).toContain('2 warnings');
  });

  it('runs the check again from its button and shows when it last ran', () => {
    const refetch = vi.fn();
    const tree = SecurityCheckView({ query: query({ refetch }) });
    const button = elements(tree).find((e) => e.props.children === 'Check again');
    expect(button).toBeDefined();
    (button!.props.onClick as () => void)();
    expect(refetch).toHaveBeenCalledTimes(1);

    expect(render()).toMatch(/Last checked [^<]*2026/);
    state.query = query({ isFetching: true });
    expect(render()).toContain('Checking…');
  });
});
