// Configure > Rules, Kind Design checks: the list with each check's state,
// the form that builds a check with the preview of its devices, a result
// with both values side by side, the suggestions, and what a user who may
// not change the checks is shown. Rendered without a DOM; the API hooks are
// mocked with invented data.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api/client';
import {
  designConflict,
  type DesignCheck,
  type DesignCheckResult,
  type DesignSuggestion,
  type SuggestionsAccepted,
} from '@/api/designChecks';

import { DesignCheckModal } from './DesignCheckModal';
import { DesignCheckResultsModal } from './DesignCheckResultsModal';
import {
  EMPTY_DESIGN_CHECK_FORM,
  acceptChosen,
  bodyFromDesignCheckForm,
  canExcept,
  changeFromDesignCheckForm,
  coveredDevices,
  dateAhead,
  decisionSummary,
  describeSelection,
  designCheckState,
  endValueLines,
  exceptionEnd,
  formFromDesignCheck,
  questionFromForm,
  subjectTitle,
  DESIGN_KINDS,
  type DesignCheckForm,
} from './designChecks';
import { DesignChecksTab } from './DesignChecksTab';
import { DesignSuggestionsModal } from './DesignSuggestionsModal';

const { query, mutation, state } = vi.hoisted(() => ({
  query: (data: unknown) => ({ isError: false, isPending: false, isFetching: false, data, error: null, refetch: () => {} }),
  mutation: () => ({ mutate: () => {}, mutateAsync: async () => ({}), isPending: false }),
  state: {
    checks: [] as unknown[],
    auth: {} as Record<string, unknown>,
    results: {} as unknown,
    exceptions: [] as unknown[],
    history: {} as unknown,
    preview: undefined as unknown,
    suggestions: {} as unknown,
    rejected: [] as unknown[],
  },
}));

// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
// The criteria builder reads tags and custom fields through its own queries.
vi.mock('@/components/DynamicGroupFilterBuilder', () => ({ DynamicGroupFilterBuilder: () => 'criteria-builder' }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([{ id: 7, name: 'Distribution' }]),
}));
vi.mock('@/api/dynamicGroups', () => ({
  useDynamicGroups: () => query([{ id: 3, name: 'Core and distribution', description: '', object_type: 'host', filter: {} }]),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useOpenAlertCountsByRule: () => query({ by_rule: {}, by_metric: { design_check_9: 1 } }),
}));
vi.mock('@/api/designChecks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/designChecks')>()),
  useDesignChecks: () => query(state.checks),
  useDesignCheckResults: () => query(state.results),
  useDesignCheckHistory: () => query(state.history),
  useDesignCheckExceptions: () => query(state.exceptions),
  useDesignCheckPreview: () => query(state.preview),
  useDesignSuggestions: () => query(state.suggestions),
  useRejectedSuggestions: () => query(state.rejected),
  useCreateDesignCheck: mutation,
  useUpdateDesignCheck: mutation,
  useCopyDesignCheck: mutation,
  useDeleteDesignCheck: mutation,
  useRunDesignCheck: mutation,
  useGrantDesignException: mutation,
  useEndDesignException: mutation,
  useAcceptSuggestions: mutation,
  useRejectSuggestions: mutation,
  useOfferSuggestionAgain: mutation,
}));

const CHECK: DesignCheck = {
  id: 9,
  revision: 4,
  name: 'Core trunks',
  description: 'Speed and duplex of every core link',
  enabled: true,
  kind: 'link_speed_duplex',
  params: { one_end: false },
  selection: { dynamic_group_id: 3 },
  second_selection: null,
  max_age_hours: 48,
  severity: 'critical',
  interval_minutes: 60,
  alert_not_read: false,
  alert_metric: 'design_check_9',
  selection_deleted: false,
  device_count: 12,
  second_device_count: null,
  last_run_at: '2026-12-30T10:00:00Z',
  evaluated: true,
  counts: { fail: 1, not_read: 2, excepted: 0, pass: 20 },
};
const UPLINKS: DesignCheck = {
  ...CHECK,
  id: 10,
  name: 'Two uplinks',
  description: '',
  kind: 'linked_to',
  params: { min_links: 2 },
  selection: { all: true },
  second_selection: { dynamic_group_id: 3 },
  second_device_count: 4,
  enabled: false,
  last_run_at: null,
  alert_metric: 'design_check_10',
  counts: { fail: 0, not_read: 0, excepted: 0, pass: 0 },
};

const FAILED: DesignCheckResult = {
  subject_key: 'link:41:te1/0/1|42:te1/0/2',
  subject_kind: 'link',
  host_ids: [41, 42],
  result: 'fail',
  summary: 'Speed differs: 10000 and 1000 Mb/s',
  difference_key: 'speed:10000|1000',
  ends: [
    { host_id: 41, device: 'dist-01.example.com', port: 'Te1/0/1', value: { speed_mbps: 10000, duplex: 'full' }, read_at: '2026-12-30T09:50:00Z', reason: '' },
    { host_id: 42, device: 'dist-02.example.com', port: 'Te1/0/2', value: { speed_mbps: 1000, duplex: 'full' }, read_at: '2026-12-30T09:55:00Z', reason: '' },
  ],
  path: [],
  reply_path: [],
  to_confirm: false,
  absent_since: null,
  checked_at: '2026-12-30T10:00:00Z',
  status_since: '2026-12-29T10:00:00Z',
  differing_since: '2026-12-29T10:00:00Z',
};
const UNREAD: DesignCheckResult = {
  ...FAILED,
  subject_key: 'link:41:te1/0/3|43:te1/0/1',
  host_ids: [41, 43],
  result: 'not_read',
  summary: 'access-07.example.com: the speed of Te1/0/1 was not read',
  difference_key: '',
  ends: [
    { host_id: 41, device: 'dist-01.example.com', port: 'Te1/0/3', value: { speed_mbps: 10000, duplex: 'full' }, read_at: '2026-12-30T09:50:00Z', reason: '' },
    { host_id: 43, device: 'access-07.example.com', port: 'Te1/0/1', value: { speed_mbps: null, duplex: 'full' }, read_at: null, reason: 'the speed of Te1/0/1 was not read' },
  ],
  differing_since: null,
};

const SUGGESTION: DesignSuggestion = {
  key: 'a1b2',
  family: 'neighbors',
  name: 'Access switches have two uplinks',
  kind: 'linked_to',
  params: { min_links: 2 },
  selection: { role_id: [5] },
  second_selection: { role_id: [6] },
  devices: 'Role Access',
  second_devices: 'Role Distribution',
  counts: { pass: 11, fail: 1, not_read: 0 },
  consistent: false,
  standing: '11 of 12 devices already agree; 1 differs.',
  differs: [{ subject_key: 'linked_to:43', host_ids: [43], summary: 'access-07.example.com has links to 1 of the 2 devices needed' }],
  differs_truncated: false,
};
const LINKS_SUGGESTION: DesignSuggestion = {
  ...SUGGESTION, key: 'c3d4', family: 'links', name: 'Link MTU agrees', kind: 'link_mtu', params: { one_end: false },
  selection: { all: true }, second_selection: null, devices: 'every device', second_devices: null,
  counts: { pass: 30, fail: 0, not_read: 2 }, consistent: true, standing: '30 links already agree.', differs: [],
};

const ADMIN = { role: 'admin' };
const WRITER = { role: 'user', feature_access: ['monitoring', 'monitoring.write', 'topology'] };
const VIEWER = { role: 'user', feature_access: ['monitoring', 'topology'] };
/** May modify monitoring, but only reads some inventory groups: a check is not theirs to change. */
const LIMITED = { ...WRITER, object_scope: { restricted: true, read_only: false, write_group_ids: [7] } };

const at = (node: ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
const count = (html: string, text: string) => html.split(text).length - 1;

beforeEach(() => {
  state.checks = [CHECK, UPLINKS];
  state.auth = ADMIN;
  state.results = { id: 9, evaluated: true, last_run_at: CHECK.last_run_at, counts: { fail: 1, not_read: 1, excepted: 0, pass: 0 }, results: [FAILED, UNREAD] };
  state.exceptions = [];
  state.history = { id: 9, last_run_at: CHECK.last_run_at, devices: [], history: [] };
  state.preview = undefined;
  state.suggestions = { suggestions: [SUGGESTION, LINKS_SUGGESTION], inconsistent: 1, truncated: false, rejected: 0, read_at: '2026-12-30T10:00:00Z' };
  state.rejected = [];
});

describe('the list of design checks', () => {
  it('shows what each check compares, its devices, when it runs, its state and its open alerts', () => {
    const html = at(<DesignChecksTab />);
    for (const text of [
      'aria-label="Design checks"', 'Core trunks', 'Speed and duplex of every core link', 'Link speed and duplex',
      'Dynamic group Core and distribution', '12 devices', 'Every 60 min', '1 fail', '2 not read', '20 pass', '1 open',
      'Two uplinks', 'Minimum links', 'Every device', 'Linked to: Dynamic group Core and distribution', '12 devices, 4 in the second selection',
      'Switched off', '(disabled)', 'Not run yet', 'aria-label="Results and history of Core trunks"',
      'Suggest Checks', '+ New Check', 'href="/help/Design-Checks"',
    ]) expect(html).toContain(text);
    expect(html).not.toContain('0 excepted');
    expect(count(html, 'Run now')).toBe(2);
  });

  it('says why a check has no counts', () => {
    expect(designCheckState(CHECK)).toBeNull();
    expect(designCheckState(UPLINKS)?.label).toBe('Switched off');
    expect(designCheckState({ ...CHECK, selection_deleted: true })?.label).toBe('Selection deleted');
    expect(designCheckState({ ...CHECK, kind: 'same_value', evaluated: false })?.label).toBe('Not evaluated yet');
    expect(designCheckState({ ...CHECK, last_run_at: null })?.label).toBe('Not run yet');
    expect(coveredDevices({ ...CHECK, selection_deleted: true })).toBe('Selection deleted');
    expect(coveredDevices({ ...CHECK, device_count: 1 })).toBe('1 device');
  });

  it('names a selection in words', () => {
    const names = new Map([[3, 'Core and distribution']]);
    expect(describeSelection({ all: true }, names)).toBe('Every device');
    expect(describeSelection({ dynamic_group_id: 8 }, names)).toBe('Dynamic group #8');
    expect(describeSelection({ platforms: ['cisco_ios'] }, names)).toBe('platform cisco_ios');
  });

  it('says so when there is none', () => {
    state.checks = [];
    expect(at(<DesignChecksTab />)).toContain('No design checks');
  });
});

describe('a user who may not change the checks', () => {
  it.each([
    ['without Modify on monitoring', VIEWER],
    ['limited to some inventory groups', LIMITED],
  ])('%s sees the checks and their results and no write control', (_name, auth) => {
    state.auth = auth;
    const html = at(<DesignChecksTab />);
    for (const text of ['Core trunks', '1 fail', 'aria-label="Results and history of Core trunks"', '1 open']) expect(html).toContain(text);
    for (const text of ['Run now', '>Edit<', 'Copy', 'Disable', 'Enable', 'Delete', '+ New Check', 'Suggest Checks']) expect(html).not.toContain(text);
  });

  it('can read a failed result, its history and its exceptions, and accepts and ends nothing', () => {
    state.auth = VIEWER;
    state.exceptions = [{
      id: 1, check_id: 9, subject_key: 'link:41:te1/0/5|44:te1/0/1', difference_key: 'duplex:full|half', reason: 'Replaced in March',
      granted_by: 'netadmin', granted_at: '2026-12-01T10:00:00Z', ends_at: '2027-03-01T23:59:59Z', ended_at: null, ended_by: '', holds: true, ends_soon: false,
    }];
    const html = at(<DesignCheckResultsModal check={CHECK} canWrite={false} onClose={() => {}} />);
    expect(html).toContain('Speed differs: 10000 and 1000 Mb/s');
    expect(html).not.toContain('Accept this failure');
    expect(html).not.toContain('>End<');
  });

  it('lets a user who may change the checks accept a failure', () => {
    state.auth = WRITER;
    expect(at(<DesignCheckResultsModal check={CHECK} canWrite onClose={() => {}} />)).toContain('Accept this failure');
  });
});

describe('building a link check', () => {
  const built: DesignCheckForm = {
    ...EMPTY_DESIGN_CHECK_FORM,
    name: '  Core trunks ',
    kind: 'link_vlans',
    one_end: true,
    require_defined: true,
    selection: { ...EMPTY_DESIGN_CHECK_FORM.selection, mode: 'group', groupId: '3' },
    severity: 'critical',
    interval_minutes: '30',
  };

  it('sends the kind, its settings, the devices chosen, the severity and the schedule', () => {
    expect(bodyFromDesignCheckForm(built)).toEqual({
      ok: true,
      value: {
        name: 'Core trunks',
        description: '',
        enabled: true,
        kind: 'link_vlans',
        params: { one_end: true, require_defined: true },
        selection: { dynamic_group_id: 3 },
        second_selection: null,
        max_age_hours: 48,
        severity: 'critical',
        interval_minutes: 30,
        alert_not_read: false,
      },
    });
  });

  it('keeps only the settings of the kind chosen', () => {
    const speed = questionFromForm({ ...built, kind: 'link_speed_duplex' });
    expect(speed).toMatchObject({ ok: true, value: { kind: 'link_speed_duplex', params: { one_end: true } } });
    const ospf = questionFromForm({ ...built, kind: 'link_ospf', same_cost: true });
    expect(ospf).toMatchObject({ ok: true, value: { params: { one_end: true, same_cost: true } } });
  });

  it('asks for the devices before anything is previewed or saved', () => {
    expect(questionFromForm(EMPTY_DESIGN_CHECK_FORM)).toEqual({ ok: false, problem: 'Devices: add at least one criterion, or choose Every device' });
    expect(questionFromForm({ ...built, selection: { ...built.selection, groupId: '' } })).toEqual({ ok: false, problem: 'Devices: choose a dynamic group' });
    expect(questionFromForm({ ...built, selection: { ...built.selection, mode: 'all' } })).toMatchObject({ ok: true, value: { selection: { all: true } } });
    // Criteria are the filter of a dynamic group, written into the check.
    const criteria = { ...EMPTY_DESIGN_CHECK_FORM.selection.criteria, platforms: 'cisco_ios' };
    expect(questionFromForm({ ...built, selection: { mode: 'criteria', groupId: '', criteria } })).toMatchObject({
      ok: true, value: { selection: { platforms: ['cisco_ios'] } },
    });
  });

  it('asks a kind with two selections for both, by what each holds', () => {
    const uplinks: DesignCheckForm = { ...built, kind: 'linked_to', min_links: '2' };
    expect(questionFromForm(uplinks)).toEqual({ ok: false, problem: 'Linked to: add at least one criterion, or choose Every device' });
    const both = questionFromForm({ ...uplinks, second: { ...uplinks.second, mode: 'all' } });
    expect(both).toEqual({
      ok: true,
      value: { kind: 'linked_to', params: { min_links: 2 }, selection: { dynamic_group_id: 3 }, second_selection: { all: true } },
    });
    expect(questionFromForm({ ...uplinks, min_links: 'two', second: { ...uplinks.second, mode: 'all' } })).toEqual({
      ok: false, problem: 'Links needed: type a whole number',
    });
  });

  it('builds the settings of the other families', () => {
    const all = { ...built.selection, mode: 'all' as const };
    const traffic = questionFromForm({
      ...built, kind: 'traffic_denied', selection: all, second: all, traffic_protocol: 'tcp', port: '23', from_zone: ' guest ', to_networks: '198.51.100.0/24, 203.0.113.0/24',
    });
    expect(traffic).toMatchObject({
      ok: true,
      value: { params: { protocol: 'tcp', port: 23, from_zone: 'guest', to_zone: '', from_networks: [], to_networks: ['198.51.100.0/24', '203.0.113.0/24'] } },
    });
    // Only tcp and udp traffic has a port.
    expect(questionFromForm({ ...built, kind: 'traffic_allowed', selection: all, second: all, traffic_protocol: 'icmp', port: '23' })).toMatchObject({
      ok: true, value: { params: { protocol: 'icmp', port: null } },
    });
    expect(questionFromForm({ ...built, kind: 'root_in_set', selection: all, second: all, vlans: '10, 20', split_by: 'site' })).toMatchObject({
      ok: true, value: { params: { vlans: [10, 20], split_by: 'site' } },
    });
    expect(questionFromForm({ ...built, kind: 'route_path', selection: all, second: all, network: ' default ' })).toMatchObject({
      ok: true, value: { params: { network: 'default', backup_via: null } },
    });
    expect(questionFromForm({ ...built, kind: 'pair_alike', selection: all, compare: ['model', 'gateways'] })).toMatchObject({
      ok: true, value: { params: { compare: ['gateways', 'model'] } },
    });
  });

  it('offers every kind, by family, and the settings of a link check', () => {
    const html = at(<DesignCheckModal check={null} onClose={() => {}} />);
    for (const kind of DESIGN_KINDS) expect(html).toContain(`>${kind.label}</option>`);
    for (const text of [
      'Create Design Check', '<optgroup label="Both ends of a link">', '<optgroup label="Traffic">', 'One end is enough',
      'Devices compared', 'A saved dynamic group', 'Every device', 'criteria-builder', 'Devices covered now',
      'Devices: add at least one criterion, or choose Every device.', 'Oldest reading accepted (hours)', 'Run every (min)',
      'Also alert on missing data', 'Create Check', 'href="/help/Design-Checks#the-kinds"',
    ]) expect(html).toContain(text);
    // The second selection belongs to other kinds.
    expect(html).not.toContain('Linked to');
  });

  it('previews the devices of each selection as they resolve now, with what cannot be compared', () => {
    state.preview = {
      kind: 'linked_to', params: { min_links: 2 }, selection: { all: true }, second_selection: { dynamic_group_id: 3 },
      devices: { count: 2, truncated: false, hosts: [
        { id: 43, hostname: 'access-07.example.com', ip_address: '192.0.2.43', group_name: 'Access' },
        { id: 44, hostname: 'access-08.example.com', ip_address: '192.0.2.44', group_name: 'Access' },
      ] },
      second_devices: { count: 0, truncated: false, hosts: [] },
      warnings: ['No device is covered now: the devices to be linked to match none'],
    };
    const html = at(<DesignCheckModal check={UPLINKS} onClose={() => {}} />);
    for (const text of [
      'Edit Design Check', 'Devices checked', 'Linked to', 'Links needed', '2 devices', 'access-07.example.com', 'href="/devices/43"',
      '0 devices', 'No device is covered now: the devices to be linked to match none', 'Save Check',
    ]) expect(html).toContain(text);
  });
});

describe('changing a check', () => {
  it('sends only what was changed, from the revision it was changed from', () => {
    const form = formFromDesignCheck(CHECK);
    expect(changeFromDesignCheckForm(CHECK, form)).toEqual({ ok: true, value: { revision: 4 } });
    expect(changeFromDesignCheckForm(CHECK, { ...form, severity: 'warning', interval_minutes: '0' })).toEqual({
      ok: true, value: { revision: 4, severity: 'warning', interval_minutes: 0 },
    });
    expect(changeFromDesignCheckForm(CHECK, { ...form, one_end: true })).toEqual({ ok: true, value: { revision: 4, params: { one_end: true } } });
  });

  it('never sends back a selection the form did not change', () => {
    // A stored filter with two values of one custom field: the form shows the first only.
    const stored: DesignCheck = { ...CHECK, selection: { custom_fields: { floor: ['1', '2'] } } };
    const change = changeFromDesignCheckForm(stored, { ...formFromDesignCheck(stored), name: 'Renamed' });
    expect(change).toEqual({ ok: true, value: { revision: 4, name: 'Renamed' } });
  });

  it('reads the settings and both selections of a stored check back into the form', () => {
    const form = formFromDesignCheck(UPLINKS);
    expect(form).toMatchObject({ kind: 'linked_to', min_links: '2', enabled: false, selection: { mode: 'all' }, second: { mode: 'group', groupId: '3' } });
    expect(bodyFromDesignCheckForm(form)).toMatchObject({
      ok: true, value: { kind: 'linked_to', params: { min_links: 2 }, selection: { all: true }, second_selection: { dynamic_group_id: 3 } },
    });
  });

  it('tells a change made on an older revision from one that ends exceptions', () => {
    const body = (detail: unknown) => new ApiError(409, { ok: false, error: { code: 'http_error', message: 'x' }, detail }, 'x');
    expect(designConflict(body({ message: 'Someone else changed this check', check: CHECK }))).toEqual({ check: CHECK, exceptions: undefined });
    expect(designConflict(body({ message: 'This ends 2 exceptions', exceptions: 2, confirm_with: 'end_exceptions' }))).toEqual({ check: undefined, exceptions: 2 });
    expect(designConflict(new ApiError(400, { detail: 'name: Type a name' }, 'x'))).toBeNull();
    expect(designConflict(new Error('offline'))).toBeNull();
  });
});

describe('a failed result', () => {
  it('shows both values side by side, each with its age, and links to both devices and the map', () => {
    const html = at(<DesignCheckResultsModal check={CHECK} canWrite onClose={() => {}} />);
    for (const text of [
      'Results: Core trunks', '>Fail<', 'dist-01.example.com Te1/0/1 ↔ dist-02.example.com Te1/0/2', 'Speed differs: 10000 and 1000 Mb/s',
      'Speed (Mb/s): 10000', 'Speed (Mb/s): 1000', 'Duplex: full',
      'href="/devices/41"', 'href="/devices/42"', 'href="/topology?host=41&amp;neighbors=1"', 'href="/topology?host=42&amp;neighbors=1"',
      'Differs since', '1 fail', '1 not read', 'Accept this failure',
    ]) expect(html).toContain(text);
    expect(count(html, 'Show on map')).toBe(4);
    expect(count(html, '>Read ')).toBe(3);
  });

  it('says why a device was not read, and offers no exception for what is not a failure', () => {
    const html = at(<DesignCheckResultsModal check={CHECK} canWrite onClose={() => {}} />);
    for (const text of ['>Not read<', 'Not read: the speed of Te1/0/1 was not read', 'Speed (Mb/s): not read', 'No reading']) expect(html).toContain(text);
    expect(count(html, 'Accept this failure')).toBe(1);
    expect(canExcept(FAILED)).toBe(true);
    expect(canExcept(UNREAD)).toBe(false);
    expect(canExcept({ result: 'fail', difference_key: '' })).toBe(false);
  });

  it('hides the map link from a user who may not open the map', () => {
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    const html = at(<DesignCheckResultsModal check={CHECK} canWrite={false} onClose={() => {}} />);
    expect(html).toContain('href="/devices/41"');
    expect(html).not.toContain('Show on map');
  });

  it('shows who accepted a failure, why and until when', () => {
    state.results = { id: 9, evaluated: true, last_run_at: CHECK.last_run_at, counts: { fail: 0, not_read: 0, excepted: 1, pass: 0 }, results: [{ ...FAILED, result: 'excepted' }] };
    state.exceptions = [{
      id: 1, check_id: 9, subject_key: FAILED.subject_key, difference_key: FAILED.difference_key, reason: 'Replaced in March',
      granted_by: 'netadmin', granted_at: '2026-12-01T10:00:00Z', ends_at: '2027-03-01T23:59:59Z', ended_at: null, ended_by: '', holds: true, ends_soon: false,
    }];
    const html = at(<DesignCheckResultsModal check={CHECK} canWrite onClose={() => {}} />);
    for (const text of ['>Excepted<', 'Accepted by netadmin until', 'Replaced in March', '1 excepted']) expect(html).toContain(text);
    expect(html).not.toContain('Accept this failure');
  });

  it('says so when a kind is not evaluated and when nothing was stored', () => {
    state.results = { id: 9, evaluated: false, last_run_at: null, counts: { fail: 0, not_read: 0, excepted: 0, pass: 0 }, results: [] };
    const html = at(<DesignCheckResultsModal check={{ ...CHECK, kind: 'same_value' }} canWrite onClose={() => {}} />);
    for (const text of ['Not evaluated yet', 'No results', 'Not run yet.']) expect(html).toContain(text);
  });

  it('reads the values of every kind of result', () => {
    expect(endValueLines({ speed_mbps: 10000, duplex: 'full' })).toEqual(['Speed (Mb/s): 10000', 'Duplex: full']);
    expect(endValueLines({ running: true, neighbors: ['core-01.example.com', 'core-02.example.com'] })).toEqual([
      'Running: yes', 'Neighbors: core-01.example.com, core-02.example.com',
    ]);
    expect(endValueLines({ protocol: 'bgp', next_hops: [] })).toEqual(['Protocol: bgp', 'Next hops: none']);
    expect(endValueLines('0.0.0.0')).toEqual(['0.0.0.0']);
    expect(endValueLines(null)).toEqual([]);
    expect(subjectTitle({ ends: [{ host_id: 41, device: 'dist-01.example.com' }], subject_key: 'k', path: [] })).toBe('dist-01.example.com');
    expect(subjectTitle({ ends: [], subject_key: 'vlan:20', path: [] })).toBe('vlan:20');
  });

  it('ends an exception at the end of the day chosen, at most a year ahead', () => {
    const now = Date.parse('2026-12-31T12:00:00Z');
    expect(dateAhead(30, now)).toBe('2027-01-30');
    expect(exceptionEnd('2027-01-30')).toBe('2027-01-30T23:59:59Z');
  });
});

describe('accepting a suggestion', () => {
  it('lists each suggestion with how it stands and where the network already differs', () => {
    const html = at(<DesignSuggestionsModal onClose={() => {}} />);
    for (const text of [
      'Suggested Design Checks', 'Access switches have two uplinks', 'Minimum links · Role Access, with Role Distribution',
      '11 of 12 devices already agree; 1 differs.', '1 differ now', 'access-07.example.com has links to 1 of the 2 devices needed',
      'Link MTU agrees', 'Link MTU · every device', '30 links already agree.',
      'aria-label="Choose Access switches have two uplinks"', 'Accept selected', 'Reject selected', 'Nothing is checked or alerts until you accept it',
    ]) expect(html).toContain(text);
    expect(html).not.toContain('Rejected</h3>');
  });

  it('sends the suggestions chosen, in the order listed, and says which checks were added', async () => {
    const sent: string[][] = [];
    const accept = async (keys: string[]): Promise<SuggestionsAccepted> => {
      sent.push(keys);
      return { accepted: [{ key: 'a1b2', check_id: 11, name: SUGGESTION.name, kind: 'linked_to' }], skipped: [] };
    };
    const said = await acceptChosen(new Set(['a1b2']), [SUGGESTION, LINKS_SUGGESTION], accept);
    expect(sent).toEqual([['a1b2']]);
    expect(said).toEqual(['Added 1 check: Access switches have two uplinks.']);
  });

  it('says which suggestion someone else decided on meanwhile', async () => {
    const accept = async (): Promise<SuggestionsAccepted> => ({
      accepted: [{ key: 'c3d4', check_id: 12, name: LINKS_SUGGESTION.name, kind: 'link_mtu' }],
      skipped: [{ key: 'a1b2', reason: 'Someone accepted or rejected this suggestion meanwhile' }],
    });
    // A key chosen before the list changed is not sent.
    expect(await acceptChosen(new Set(['c3d4', 'a1b2', 'gone']), [SUGGESTION, LINKS_SUGGESTION], accept)).toEqual([
      'Added 1 check: Link MTU agrees.',
      'Access switches have two uplinks was skipped: Someone accepted or rejected this suggestion meanwhile',
    ]);
  });

  it('sends nothing when none is chosen', async () => {
    let calls = 0;
    const accept = async (): Promise<SuggestionsAccepted> => {
      calls += 1;
      return { accepted: [], skipped: [] };
    };
    expect(await acceptChosen(new Set(), [SUGGESTION], accept)).toEqual([]);
    expect(calls).toBe(0);
  });

  it('says what was rejected, and lists the rejected ones to offer again', () => {
    expect(decisionSummary([{ key: 'a1b2', name: SUGGESTION.name }, { key: 'c3d4', name: LINKS_SUGGESTION.name }], [], [SUGGESTION, LINKS_SUGGESTION], 'Rejected')).toEqual([
      'Rejected 2 suggestions: Access switches have two uplinks, Link MTU agrees.',
    ]);
    state.rejected = [{ key: 'e5f6', name: 'Core has a pair', kind: 'pair_health', rejected_by: 'netadmin', rejected_at: '2026-12-20T10:00:00Z' }];
    const html = at(<DesignSuggestionsModal onClose={() => {}} />);
    for (const text of ['Rejected</h3>', 'Core has a pair', 'Pair health · by netadmin', 'aria-label="Offer Core has a pair again"']) expect(html).toContain(text);
  });

  it('says so when there is nothing to suggest', () => {
    state.suggestions = { suggestions: [], inconsistent: 0, truncated: false, rejected: 0, read_at: '2026-12-30T10:00:00Z' };
    expect(at(<DesignSuggestionsModal onClose={() => {}} />)).toContain('Nothing to suggest');
  });
});
