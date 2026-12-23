// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';

import { DhcpSyncSchedule } from './DhcpSyncSchedule';

const request = vi.hoisted(() => vi.fn());
const alert = vi.hoisted(() => vi.fn());
const state = vi.hoisted(() => ({ isAdmin: true }));
vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiRequest: request,
}));
vi.mock('@/api/auth', () => ({ useIsAdmin: () => state.isAdmin }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert }) }));

let root: Root;
let host: HTMLElement;
let saved: { enabled: boolean; interval_seconds: number };

// Lets the query or mutation settle.
const settle = () => act(async () => new Promise((r) => setTimeout(r, 0)));

const render = async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () =>
    root.render(
      <QueryClientProvider client={client}>
        <DhcpSyncSchedule />
      </QueryClientProvider>,
    ),
  );
  await settle();
};

const toggle = () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
const interval = () =>
  host.querySelector<HTMLInputElement>('input[aria-label="Sync interval in minutes"]')!;
const saveButton = () => host.querySelector<HTMLButtonElement>('button[type="submit"]');

const setMinutes = (value: string) =>
  act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(interval(), value);
    interval().dispatchEvent(new Event('input', { bubbles: true }));
  });

const save = async () => {
  await act(async () => saveButton()!.click());
  await settle();
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.isAdmin = true;
  saved = { enabled: true, interval_seconds: 1800 };
  alert.mockReset();
  request.mockReset();
  request.mockImplementation(async (_path: string, options?: { method?: string; body?: typeof saved }) => {
    if (options?.method === 'PUT') saved = options.body!;
    return { config: saved };
  });
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('DhcpSyncSchedule', () => {
  it('saves the switch and the interval with PUT, then shows the saved values', async () => {
    await render();
    expect(toggle().checked).toBe(true);
    expect(interval().value).toBe('30');
    expect(saveButton()!.disabled).toBe(true);

    await act(async () => toggle().click());
    await setMinutes('45');
    await save();

    expect(request).toHaveBeenCalledWith('/dhcp/sync-config', {
      method: 'PUT',
      body: { enabled: false, interval_seconds: 2700 },
    });
    expect(toggle().checked).toBe(false);
    expect(interval().value).toBe('45');
    expect(saveButton()!.disabled).toBe(true);
    expect(alert).not.toHaveBeenCalled();
  });

  it('says why a save was refused and keeps what was entered', async () => {
    await render();
    await setMinutes('45');
    request.mockRejectedValueOnce(new ApiError(403, null, 'Admin access required'));
    await save();

    expect(alert).toHaveBeenCalledWith({ message: 'Admin access required', variant: 'error' });
    expect(interval().value).toBe('45');
    expect(saveButton()!.disabled).toBe(false);
    expect(saved.interval_seconds).toBe(1800);
  });

  it('keeps stored seconds that are not whole minutes when only the switch changes', async () => {
    saved = { enabled: true, interval_seconds: 330 };
    await render();
    await act(async () => toggle().click());
    await save();

    expect(saved).toEqual({ enabled: false, interval_seconds: 330 });
  });

  it('shows everyone else the schedule without a way to change it', async () => {
    state.isAdmin = false;
    await render();
    expect(toggle().disabled).toBe(true);
    expect(interval().disabled).toBe(true);
    expect(saveButton()).toBeNull();
    expect(host.textContent).toContain('Only admins can change this.');
  });

  it('says when the schedule could not be read', async () => {
    request.mockRejectedValue(new ApiError(500, null, 'boom'));
    await render();
    expect(host.textContent).toContain('Failed to load DHCP sync schedule');
    expect(toggle()).toBeNull();
  });
});
