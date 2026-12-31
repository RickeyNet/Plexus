// @vitest-environment jsdom
// Exercise the editor, real query hooks and permission gates with an invented catalogue.
import { notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import type { DeviceDefinition } from '@/api/deviceDefinitions';

import { DeviceDefinitionsTab } from './DeviceDefinitionsTab';

const state = vi.hoisted(() => ({ role: 'admin', confirm: vi.fn(), request: vi.fn() }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: state.role } }) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm: state.confirm }) }));
vi.mock('@/api/client', async (original) => ({
  ...await original<typeof import('@/api/client')>(), apiRequest: state.request,
}));

const base = '/device-definitions';
const yaml = 'schema: 1\nkey: gateway\nrevision: 1\ntitle: Gateway\nvendor: Example\ndevice_type: edge\nmatch: {sys_descr_any: [edge]}\n';
const row: DeviceDefinition = {
  source: 'custom', key: 'gateway', title: 'Gateway', revision: 1, enabled: true,
  types: ['edge', 'gateway_ha'], active_types: ['edge', 'gateway_ha'], updated_at: 'first',
  based_on_revision: 1, builtin_revision: 2, same_match: [], replaced_by: {}, problem: null,
};
const hosts = [
  { id: 1, hostname: 'edge-a', ip_address: '192.0.2.1', device_type: 'gateway_ha' },
  { id: 2, hostname: 'edge-b', ip_address: '192.0.2.2', device_type: 'other_edge' },
];
let root: Root;
let client: QueryClient;
let definitions: DeviceDefinition[];

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  notifyManager.setScheduler(queueMicrotask);
  document.body.replaceChildren();
  root = createRoot(document.body.appendChild(document.createElement('div')));
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  definitions = [row];
  state.role = 'admin';
  state.confirm.mockReset().mockResolvedValue(true);
  state.request.mockReset().mockImplementation(async (path: string, options: { method?: string }) => {
    if (path === base && !options.method) return { definitions, hosts };
    if (path === `${base}/compare/gateway`) return { diff: '-revision: 1\n+revision: 2' };
    if (path === `${base}/test`) return {
      matched: true, reason: 'Reported edge', cpu_percent: 41, identity: {}, readings: [], tables: {}, poll_only_readers: [],
    };
    return options.method ? { key: 'gateway' } : yaml;
  });
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  notifyManager.setScheduler(callback => setTimeout(callback, 0));
  vi.unstubAllGlobals();
});

async function render() {
  await act(async () => root.render(
    <QueryClientProvider client={client}><MemoryRouter><DeviceDefinitionsTab /></MemoryRouter></QueryClientProvider>,
  ));
}

async function click(label: string) {
  const button = [...document.querySelectorAll('button')].find(b => b.textContent === label);
  expect(button, label).toBeTruthy();
  await act(async () => button!.click());
}

async function edit(text: string) {
  const field = document.querySelector('textarea')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, text);
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

it('tests an unsaved definition, then creates it disabled and confirms activation for exact types', async () => {
  definitions = [{ ...row, enabled: false, active_types: [] }];
  await render();
  await click('Add definition');
  await edit(yaml);
  const target = document.querySelector('select')!;
  await act(async () => {
    target.value = '2';
    target.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await click('Test');
  expect(state.request).toHaveBeenCalledWith(`${base}/test`, { method: 'POST', body: { body: yaml, host_id: 2 } });
  expect(document.body.textContent).toContain('CPU: 41%');
  expect(state.request.mock.calls.filter(([, options]) => options.method)).toHaveLength(1);
  await click('Save disabled');
  expect(state.request).toHaveBeenCalledWith(base, { method: 'POST', body: { body: yaml } });
  state.confirm.mockResolvedValueOnce(false);
  await click('Enable');
  expect(state.confirm).toHaveBeenCalledWith(expect.objectContaining({ message: expect.stringContaining('1 device?') }));
  expect(state.request.mock.calls.some(([path]) => path.endsWith('/enabled'))).toBe(false);
  await click('Enable');
  expect(state.request).toHaveBeenCalledWith(`${base}/gateway/enabled`, {
    method: 'POST', body: { enabled: true, updated_at: 'first' },
  });
});

it('lists the effective devices, exports the custom copy and compares it with an upgraded built-in', async () => {
  await render();
  expect(document.body.textContent).toContain('Used by 1 device');
  expect(document.querySelector('details a')?.textContent).toContain('edge-a');
  expect(document.body.textContent).not.toContain('edge-b');
  expect(document.querySelector('a[download="gateway.yaml"]')?.getAttribute('href')).toBe(`/api${base}/custom/gateway`);
  expect(document.body.textContent).toContain('built-in changed since your copy');
  await click('Compare with built-in');
  expect(document.body.textContent).toContain('+revision: 2');
  expect(state.request.mock.calls.some(([, options]) => options.method)).toBe(false);
});

it('retains a rejected import for correction and sends the corrected YAML through create', async () => {
  definitions = [];
  await render();
  const upload = document.querySelector('input[type=file]')!;
  const file = { size: 10, arrayBuffer: async () => new TextEncoder().encode('schema: 9').buffer };
  Object.defineProperty(upload, 'files', { value: [file] });
  await act(async () => { upload.dispatchEvent(new Event('change', { bubbles: true })); });
  state.request.mockRejectedValueOnce(new Error('line 1: schema: needs a newer Plexus'));
  await click('Save disabled');
  expect(document.body.textContent).toContain('line 1: schema');
  expect(document.querySelector('textarea')?.value).toBe('schema: 9');
  await edit(yaml);
  await click('Save disabled');
  expect(state.request).toHaveBeenCalledWith(base, { method: 'POST', body: { body: yaml } });
  expect(document.querySelector('textarea')).toBeNull();
});

it('keeps the draft and original edit token when another administrator changes the definition', async () => {
  await render();
  await click('Edit');
  expect(document.querySelector('textarea')?.value).toBe(yaml);
  const changed = yaml.replace('revision: 1', 'revision: 3');
  await edit(changed);
  definitions = [{ ...row, updated_at: 'second' }];
  state.request.mockRejectedValueOnce(new Error('Changed by another administrator'));
  await click('Save changes');
  expect(state.request).toHaveBeenCalledWith(`${base}/gateway`, {
    method: 'PUT', body: { body: changed, updated_at: 'first' },
  });
  expect(document.body.textContent).toContain('Changed by another administrator');
  expect(document.querySelector('textarea')?.value).toBe(changed);
});

it('shows a monitoring reader usage without any draft or mutation controls', async () => {
  state.role = 'user';
  await render();
  expect(document.body.textContent).toContain('Used by 1 device');
  expect(document.body.textContent).not.toMatch(/Add definition|Import YAML|Edit|Disable|Delete/);
});
