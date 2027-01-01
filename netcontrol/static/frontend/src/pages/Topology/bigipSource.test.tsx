// @vitest-environment jsdom
/** Exercise password-based device sources with real API hooks and local responses. */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DialogContext } from '@/components/DialogProvider-context';

import { SourcesModal } from './SourcesModal';

vi.mock('./MerakiAlertsSettings', () => ({ MerakiAlertsSettings: () => null }));
vi.mock('./CatoAlertsSettings', () => ({ CatoAlertsSettings: () => null }));
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer: ReactNode }) => <div>{children}{footer}</div>,
}));

const providers = [
  {
    provider: 'bigip', label: 'F5 BIG-IP', prefix: 'bigip', devices: '2 BIG-IP devices',
    base_url: 'https://bigip-a.example.com', options: { username: 'reader', login_provider: 'tmos', ca_pem: '' },
    login: 'Check the BIG-IP login provider.', rights: 'Check the BIG-IP partition access.',
  },
  {
    provider: 'cisco_sdwan', label: 'Cisco Catalyst SD-WAN', prefix: 'sdwan', devices: '2 SD-WAN devices',
    base_url: 'https://manager.example.com', options: { username: 'reader', ca_pem: '' },
    login: 'Check the local Manager account and password.', rights: 'Check Controller read permission.',
  },
  {
    provider: 'cisco_aci', label: 'Cisco ACI', prefix: 'aci', devices: '2 ACI devices',
    base_url: 'https://apic.example.com', options: { username: 'reader', ca_pem: '' },
    login: 'APIC rejected the user name or password.', rights: 'APIC denied permission to read fabricNode.',
  },
];
let source: (typeof providers)[number];
const org = {
  id: 7, name: 'East pair',
  org_id: '', has_api_key: true, auto_collect: true, collect_interval_seconds: 900,
};
const row = {
  id: 7, key: 'org:7', name: org.name, can_collect: true, enabled: true,
  collecting: false, status: 'success', snapshot_id: 42, warning_count: 0,
};
const device = {
  key: 'd:east', name: 'east.example.com', ip: '192.0.2.11', device_type: 'icmp_only',
  capabilities: { config_backup: false, snmp_polling: false },
};
const confirm = vi.fn(async () => true);
const alert = vi.fn(async () => {});
let host: HTMLElement;
let root: Root;
let client: QueryClient;
let requests: { route: string; body: unknown }[];
let failure: { reason: string; message: string } | null;
let saved: boolean;
let demo: boolean;
let changedAccess: boolean;
let scheduled: 'completed' | 'failed' | 'conflict' | null;
let chassisId: string;

function reply(route: string) {
  const { provider, base_url, options } = source;
  const record = { ...org, provider, base_url, options, org_id: chassisId, has_api_key: !demo };
  switch (route) {
    case 'GET /api/auth/status': return { role: 'admin', authenticated: true };
    case 'GET /api/topology/sources': return { sources: saved ? [{
      ...row, type: provider, demo, can_collect: !demo, status: scheduled ? 'never' : row.status,
    }] : [] };
    case 'GET /api/sources': return { orgs: saved ? [record] : [] };
    case 'GET /api/sources/schedule': return { config: { enabled: true, interval_seconds: 3600 } };
    case 'GET /api/sources/snapshots': return { snapshots: [] };
    case 'POST /api/sources':
    case 'PUT /api/sources/7':
      saved = true;
      return { org: record };
    case 'DELETE /api/sources/7':
      saved = false;
      return { ok: true };
    case 'POST /api/sources/7/validate':
      return { ok: !failure, organizations: [], message: 'Read access confirmed', ...failure };
    case 'POST /api/sources/7/build': return { job_id: scheduled ? 'scheduled' : 'first' };
    case 'GET /api/sources/builds/scheduled':
      return scheduled === 'failed'
        ? { status: 'failed', error: 'The Cisco ACI source changed. Reopen it and try again.' }
        : { status: 'completed', result: { summary: { devices: 2 }, warning_count: 0, snapshot_id: 42 } };
    case 'GET /api/sources/builds/first':
      return { status: 'completed', result: { summary: { devices: 2 }, warning_count: 0, snapshot_id: 42 } };
    case 'GET /api/sources/7/importable-devices':
      if (changedAccess) return {
        provider, devices: [], snapshot_id: null, reason: 'Access changed. Choose Collect Now before importing devices.',
      };
      return {
        devices: [
          provider === 'cisco_aci' ? { ...device, key: 'topology/pod-1/node-101' } : device,
          { ...device, key: 'd:west', name: 'west.example.com', ip: '192.0.2.12', existing: { host_id: 8 } },
          ...(provider === 'cisco_sdwan' ? [{
            ...device, key: 'd:north', name: 'north.example.com', ip: '192.0.2.13',
            conflict: 'Another inventory host uses this system IP. No link was made.',
          }] : []),
        ],
        provider, suggested_group_name: 'East pair', max_devices: 500,
      };
    case 'POST /api/sources/7/import-devices':
      return {
        counts: { added: 1, skipped: 0, errors: 0 }, errors: [], group: { name: 'East pair', created: true },
        snmp_profile: { status: 'none' }, backup_policy: { status: 'none' }, monitoring_enabled: true,
      };
    case `POST /api/sources/sample?provider=${provider}`:
      saved = true;
      demo = true;
      return { ok: true, org_ref: 7 };
    default: return [];
  }
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  saved = false;
  demo = false;
  changedAccess = false;
  scheduled = null;
  chassisId = '';
  failure = null;
  requests = [];
  confirm.mockClear();
  alert.mockClear();
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
    const route = `${init.method} ${url}`;
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    requests.push({ route, body });
    if (route === 'POST /api/sources/7/build' && scheduled === 'conflict') {
      return new Response(JSON.stringify({ detail: 'A topology build is already running for this organization' }),
        { status: 409, headers: { 'content-type': 'application/json' } });
    }
    if (route === 'PUT /api/sources/7' && typeof body.org_id === 'string') chassisId = body.org_id;
    if (route === 'PUT /api/sources/7' && source.provider !== 'bigip' && body.api_key) changedAccess = true;
    return new Response(JSON.stringify(reply(route)), { headers: { 'content-type': 'application/json' } });
  });
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  vi.unstubAllGlobals();
});

async function until(ready: () => boolean) {
  await vi.waitFor(async () => {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1)); });
    expect(ready()).toBe(true);
  });
}

async function open() {
  await act(async () => root.render(
    <QueryClientProvider client={client}>
      <DialogContext.Provider value={{ confirm, alert }}>
        <MemoryRouter>
          <SourcesModal isOpen onClose={() => {}} onDiscoverNeighbors={() => {}} />
        </MemoryRouter>
      </DialogContext.Provider>
    </QueryClientProvider>,
  ));
}

function button(text: string) {
  return [...host.querySelectorAll('button')].find((b) => b.textContent?.trim() === text);
}

async function click(text: string) {
  await until(() => button(text)?.disabled === false);
  await act(async () => button(text)!.click());
}

function field(key: string) {
  return host.querySelector<HTMLInputElement>(`#${source.prefix}-${key}`)!;
}

async function enter(key: string, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(field(key), value);
    field(key).dispatchEvent(new Event('input', { bubbles: true }));
  });
}

const sent = (route: string) => requests.find((r) => r.route === route);

async function add() {
  await open();
  await click('Add Source');
  await click(source.label);
  expect(button(`Add ${source.label}`)?.disabled).toBe(true);
  await enter('name', org.name);
  await enter('base-url', source.base_url);
  await enter('username', 'reader');
  expect(field('secret').type).toBe('password');
  await enter('secret', ' sample password ');
  await enter('collect-interval-minutes', '15');
  await click(`Add ${source.label}`);
}

describe.each(providers)('$label in Map Sources', (config) => {
  beforeEach(() => { source = config; });

  it('adds, checks, schedules and collects, then imports only the selected new appliance on request', async () => {
    await add();
    await until(() => !!button('Import 1 device'));
    expect(sent('POST /api/sources')?.body).toMatchObject({
      provider: config.provider, name: org.name, base_url: config.base_url, options: config.options,
      api_key: ' sample password ', auto_collect: true, collect_interval_seconds: 900,
    });
    expect(sent('POST /api/sources/7/validate')).toBeDefined();
    expect(sent('POST /api/sources/7/build')).toBeDefined();
    expect(host.textContent).toContain(config.devices);
    expect(host.textContent).toContain('Scheduled collection is on');
    expect(host.textContent).toContain('Use source status');
    if (config.provider === 'cisco_sdwan') {
      await click('Select all new');
      expect(host.textContent).toContain('Another inventory host uses this system IP');
      expect(host.querySelector('[aria-label="Import north.example.com"]')).toMatchObject({ disabled: true, checked: false });
    }
    expect(host.textContent).not.toContain('Plexus pings them');
    expect(sent('POST /api/sources/7/import-devices')).toBeUndefined();
    await click('Import 1 device');
    await until(() => !!host.textContent?.includes('Import finished'));
    expect(sent('POST /api/sources/7/import-devices')?.body).toEqual({
      device_keys: [config.provider === 'cisco_aci' ? 'topology/pod-1/node-101' : 'd:east'], new_group_name: org.name,
    });
  });

  it.each([
    ['password', 'The user name or password was refused', config.login],
    ['certificate', 'The server certificate is not trusted', 'Supply the issuing CA certificate.'],
    ['permission', 'The account cannot read the inventory', config.rights],
  ])('shows the %s fix and lets the user correct the saved source', async (reason, title, message) => {
    failure = { reason, message };
    await add();
    await until(() => !!host.textContent?.includes(title));
    expect(host.textContent).toContain(message);
    await click('Edit source');
    expect(field('secret').value).toBe('');
    expect(field('username').value).toBe('reader');
    await click('Save and check again');
    await until(() => !!host.textContent?.includes(title));
    expect(host.textContent).toContain(message);
    expect(sent('PUT /api/sources/7')?.body).not.toHaveProperty('api_key');
    expect(sent('POST /api/sources/7/build')).toBeUndefined();
  });

  it('collects a saved source on demand without starting another login check or import', async () => {
    saved = true;
    await open();
    await click('Collect Now');
    await until(() => !!sent('GET /api/sources/builds/first'));
    expect(sent('POST /api/sources/7/build')).toBeDefined();
    expect(sent('POST /api/sources/7/validate')).toBeUndefined();
    expect(sent('POST /api/sources/7/import-devices')).toBeUndefined();
  });

  if (config.provider === 'cisco_aci') it.each(['completed', 'failed', 'conflict'] as const)(
    'settles setup when the scheduler overlaps the first login (%s)', async (outcome) => {
      scheduled = outcome;
      await add();
      if (outcome !== 'completed') {
        await until(() => !!button('Retry'));
        expect(host.textContent).toContain('The first collection failed');
        expect(sent('GET /api/sources/7/importable-devices')).toBeUndefined();
        scheduled = null;
        await click('Retry');
      }
      await until(() => !!button('Import 1 device'));
      if (outcome !== 'conflict') expect(sent('GET /api/sources/builds/scheduled')).toBeDefined();
      expect(sent('POST /api/sources/7/import-devices')).toBeUndefined();
    },
  );

  if (config.provider !== 'bigip') it('drops the old picker after a login edit and asks for a fresh collection', async () => {
    saved = true;
    const key = ['meraki', 'importable-devices', org.id];
    const summary = ['topology-availability-summary', null, null, null, 7];
    const detail = ['topology-entity-detail', config.provider, org.id, 'device', 'topology/pod-1/node-101', 7];
    const other = ['topology-availability-summary', config.provider, 8, null, 7];
    if (config.provider === 'cisco_aci') {
      client.setQueryData(summary, { entities: [device] });
      client.setQueryData(detail, device);
      client.setQueryData(other, { entities: [] });
    }
    client.setQueryData(key, reply('GET /api/sources/7/importable-devices'));
    await open();
    await click('Edit');
    await enter('secret', 'replacement');
    await click('Save');
    await until(() => !button('Save'));
    expect(client.getQueryData(key)).toBeUndefined();
    if (config.provider === 'cisco_aci') {
      expect(client.getQueryData(summary)).toBeUndefined();
      expect(client.getQueryData(detail)).toBeUndefined();
      expect(client.getQueryData(other)).toEqual({ entities: [] });
    }
    await click('Import Devices');
    await until(() => !!host.textContent?.includes('Choose Collect Now before importing devices'));
    expect(host.textContent).not.toContain(device.name);
    expect(button('Import 1 device')).toBeUndefined();
  });

  if (config.provider === 'bigip') it('keeps a chassis ID recorded while Edit was open, but sends an intentional clear', async () => {
    saved = true;
    await open();
    await click('Edit');
    expect(field('org-id').value).toBe('');
    // The first scheduled collection finishes while the interval form is open.
    chassisId = 'invented-chassis-a';
    await act(async () => { await client.invalidateQueries({ queryKey: ['meraki', 'orgs'] }); });
    await enter('collect-interval-minutes', '30');
    await click('Save');
    await until(() => !button('Save'));
    expect(sent('PUT /api/sources/7')?.body).not.toHaveProperty('org_id');
    await click('Edit');
    expect(field('org-id').value).toBe('invented-chassis-a');
    await enter('org-id', '');
    await click('Save');
    await until(() => !button('Save'));
    expect(requests.filter((r) => r.route === 'PUT /api/sources/7').at(-1)?.body).toHaveProperty('org_id', '');
    expect(chassisId).toBe('');
  });

  it('tests a saved login, edits the interval, and removes the source only after confirmation', async () => {
    saved = true;
    await open();
    await click('Test Login');
    await until(() => alert.mock.calls.length === 1);
    expect(alert).toHaveBeenCalledWith(expect.objectContaining({ message: 'Read access confirmed' }));
    await click('Edit');
    expect(field('secret').value).toBe('');
    expect(field('collect-interval-minutes').value).toBe('15');
    await enter('collect-interval-minutes', '30');
    await click('Save');
    await until(() => !button('Save'));
    expect(sent('PUT /api/sources/7')?.body).toMatchObject({ collect_interval_seconds: 1800, options: config.options });
    expect(sent('PUT /api/sources/7')?.body).not.toHaveProperty('api_key');
    confirm.mockResolvedValueOnce(false);
    await click('Delete');
    expect(sent('DELETE /api/sources/7')).toBeUndefined();
    await click('Delete');
    await until(() => !button('Test Login'));
    expect(sent('DELETE /api/sources/7')).toBeDefined();
  });

  it('loads and reloads a sample without credentials and can import its devices', async () => {
    await open();
    await click('Load Sample');
    await click(config.label);
    await click('Reload Sample');
    expect(requests.filter((r) => r.route === `POST /api/sources/sample?provider=${config.provider}`)).toHaveLength(2);
    expect(button('Test Login')?.disabled).toBe(true);
    expect(sent('POST /api/sources/7/validate')).toBeUndefined();
    await click('Import Devices');
    await until(() => !!button('Import 1 device'));
  });
});
