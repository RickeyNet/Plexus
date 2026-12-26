import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { matchFilterBody, monitoringAlertsExportPath, type AlertGroup } from '@/api/monitoring';

import { alertGroupName, alertGroupSearch, parseAlertsGroupBy } from './alertGrouping';
import { AlertGroups } from './AlertGroups';
import { alertMatchFilter, alertsFilter, resolveAllMatchingMessage } from './helpers';

const state = vi.hoisted(() => ({ groups: [] as AlertGroup[], args: [] as unknown[] }));

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringAlertGroups: (groupBy: string, filter: unknown) => {
    state.args.push([groupBy, filter]);
    return { data: { groups: state.groups, total: state.groups.reduce((n, g) => n + g.total, 0) }, error: null };
  },
}));

// What silences a group is tested in StopMonitoring.test.tsx: the mock prints what it is given.
vi.mock('./AlertGroupActions', () => ({
  AlertGroupActions: ({ total, filter }: { total: number; filter: { group_by?: string; group_key?: string } }) =>
    `actions ${filter.group_by}:${filter.group_key} (${total})`,
}));

const GROUP: AlertGroup = {
  key: '7',
  name: 'Depot North',
  total: 3,
  critical: 1,
  warning: 2,
  info: 0,
  oldest: '2026-01-02 03:04:05',
};

function render() {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/monitoring/alerts?group_by=site&severity=warning']}>
      <AlertGroups groupBy="site" filter={{ state: 'open', severity: 'warning', q: '', metric: '', source: '' }} ackFilter="open" emptyMessage="No open alerts." />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.args = [];
  state.groups = [GROUP, { ...GROUP, key: 'none', name: '', total: 1, critical: 0, warning: 1 }];
});

describe('AlertGroups', () => {
  it('lists each group with its count, severities and oldest, linked to its alerts', () => {
    const html = render();
    expect(state.args[0]).toEqual(['site', { state: 'open', severity: 'warning', q: '', metric: '', source: '' }]);
    expect(html).toContain('4 alerts in 2 groups by site');
    expect(html).toContain('href="/monitoring/alerts?group_by=site&amp;severity=warning&amp;group_key=7&amp;group_name=Depot+North"');
    expect(html).toContain('1 critical');
    expect(html).toContain('2 warning');
    expect(html).not.toContain('0 info');
    expect(html).toContain('Oldest since');
    expect(html).toContain('No site');
    // Each group's actions keep to that group.
    expect(html).toContain('actions site:7 (3)');
    expect(html).toContain('actions site:none (1)');
  });

  it('shows the empty message with no group', () => {
    state.groups = [];
    expect(render()).toContain('No open alerts.');
  });
});

describe('alert grouping helpers', () => {
  it('reads only the groupings there are', () => {
    expect(parseAlertsGroupBy('device_type')).toBe('device_type');
    expect(parseAlertsGroupBy('owner')).toBeNull();
    expect(parseAlertsGroupBy(null)).toBeNull();
  });

  it('names groups', () => {
    expect(alertGroupName('type', { key: 'host_down', name: '' })).toBe('Host down');
    expect(alertGroupName('source', { key: 'probe', name: '' })).toBe('Probes');
    expect(alertGroupName('source', { key: 'service', name: '' })).toBe('Services');
    expect(alertGroupName('device', { key: 'none', name: '' })).toBe('No device');
    expect(alertGroupName('device', { key: '4', name: '' })).toBe('Device #4');
    expect(alertGroupSearch('?group_by=type', 'cpu', 'Cpu')).toBe('?group_by=type&group_key=cpu&group_name=Cpu');
  });

  it('carries the opened group to the export and to the actions on every match', () => {
    const group = { group_by: 'site', group_key: '7' } as const;
    expect(monitoringAlertsExportPath(group)).toContain('group_by=site&group_key=7');
    const match = alertMatchFilter({
      ...alertsFilter({ ackFilter: 'open', severity: '', search: '', routeChurnOnly: false, source: '' }),
      ...group,
    });
    expect(matchFilterBody(match)).toMatchObject(group);
    // Never worded as an action on every alert.
    expect(resolveAllMatchingMessage('open', 2, match)).toContain('matching the current filters');
  });
});
