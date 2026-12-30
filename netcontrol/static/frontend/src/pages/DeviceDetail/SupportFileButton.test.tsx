// @vitest-environment jsdom
// The device page's Make support file: offered to an administrator for a
// device of unknown type only, shown whole before it is saved, and saved by
// the browser alone. The API client and the download are mocked.
import { notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { SupportFile } from '@/api/deviceDefinitions';

import { SupportFileButton } from './SupportFileButton';

const state = vi.hoisted(() => ({ admin: true, request: vi.fn(), download: vi.fn() }));
vi.mock('@/api/auth', () => ({ useIsAdmin: () => state.admin }));
vi.mock('@/api/client', async (original) => ({
  ...await original<typeof import('@/api/client')>(), apiRequest: state.request,
}));
vi.mock('@/lib/csv', async (original) => ({
  ...await original<typeof import('@/lib/csv')>(), downloadText: state.download,
}));

const file: SupportFile = {
  file_name: 'plexus-support-walk.json',
  content: '{\n  "walk": {"1.3.6.1.2.1.1.5.0": "device-1.example.com"},\n  "identity": {},\n  "expected": {}\n}',
  rows: 1,
  incomplete: false,
  replaced: { names: 1, addresses: 2 },
};
let root: Root;
let client: QueryClient;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  notifyManager.setScheduler(queueMicrotask);
  document.body.replaceChildren();
  root = createRoot(document.body.appendChild(document.createElement('div')));
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  state.admin = true;
  state.request.mockReset().mockResolvedValue(file);
  state.download.mockReset();
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  notifyManager.setScheduler(callback => setTimeout(callback, 0));
  vi.unstubAllGlobals();
});

async function render(deviceType: string | undefined) {
  await act(async () => root.render(
    <QueryClientProvider client={client}><SupportFileButton hostId={7} deviceType={deviceType} /></QueryClientProvider>,
  ));
}

function button(label: string) {
  return [...document.querySelectorAll('button')].find(b => b.textContent === label);
}

async function click(label: string) {
  expect(button(label), label).toBeTruthy();
  await act(async () => button(label)!.click());
}

it('is offered only to an administrator, for a device of unknown type', async () => {
  for (const type of ['fortinet', undefined]) {
    await render(type);
    expect(button('Make support file'), String(type)).toBeUndefined();
  }
  state.admin = false;
  await render('unknown');
  expect(button('Make support file')).toBeUndefined();
  state.admin = true;
  for (const type of ['unknown', '', ' Unknown ']) {
    await render(type);
    expect(button('Make support file'), type).toBeTruthy();
  }
});

it('shows the whole file before it is saved, and saves it only on request', async () => {
  await render('unknown');
  await click('Make support file');
  expect(state.request).toHaveBeenCalledTimes(1);
  expect(state.request).toHaveBeenCalledWith('/device-definitions/support-file', { method: 'POST', body: { host_id: 7 } });
  expect(document.querySelector('textarea')!.value).toBe(file.content);
  expect(document.querySelector('textarea')!.readOnly).toBe(true);
  expect(document.body.textContent).toContain('1 row.');
  expect(document.body.textContent).toContain('1 names, 2 addresses');
  expect(document.body.textContent).not.toContain('Part of the walk is missing');
  expect(state.download).not.toHaveBeenCalled();
  await click('Save file');
  expect(state.download).toHaveBeenCalledWith(file.file_name, file.content, 'application/json');
  expect(state.request).toHaveBeenCalledTimes(1);
});

it('discards the file without saving it, and says when part of the walk is missing', async () => {
  state.request.mockResolvedValue({ ...file, incomplete: true, replaced: {} });
  await render('unknown');
  await click('Make support file');
  expect(document.body.textContent).toContain('Part of the walk is missing');
  expect(document.body.textContent).toContain('Nothing private was found to replace.');
  await click('Discard');
  expect(document.querySelector('textarea')).toBeNull();
  expect(state.download).not.toHaveBeenCalled();
});

it('says why no file was made', async () => {
  state.request.mockRejectedValue(new Error('SNMP read failed. Check the device profile and connectivity.'));
  await render('unknown');
  await click('Make support file');
  expect(document.querySelector('[role="alert"]')!.textContent).toContain('No support file: SNMP read failed.');
  expect(document.querySelector('textarea')).toBeNull();
});
