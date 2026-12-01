import { describe, expect, it } from 'vitest';

import type { TopologySource } from '@/api/meraki';

import {
  type SetupInputs,
  SETUP_LINKS,
  buildSetupSteps,
  hasCollected,
  isConnectedSource,
  notSetUpEntries,
  panelVisibility,
  setupProgress,
} from './setupGuide';

const NOW = Date.parse('2026-03-10T12:00:00Z');
const NOT_PENDING = { flowStatus: false, backupSummary: false };
const ALL = { topology: true, inventory: true, configBackups: true, trafficAnalysis: true };

function source(over: Partial<TopologySource> = {}): TopologySource {
  return {
    key: 'org:1',
    type: 'meraki',
    id: 1,
    name: 'Example Org',
    status: 'success',
    last_collected_at: new Date(NOW - 60_000).toISOString(),
    message: '',
    detail: '',
    warning_count: 0,
    collecting: false,
    can_collect: true,
    enabled: true,
    demo: false,
    ...over,
  };
}

// The two sources every install lists, never collected.
const BUILT_IN = [
  source({ key: 'neighbors', type: 'neighbors', id: null, status: 'never', last_collected_at: null }),
  source({ key: 'inventory', type: 'inventory', id: null, status: 'never', last_collected_at: null }),
];

function fresh(over: Partial<SetupInputs> = {}): SetupInputs {
  return {
    isAdmin: true,
    can: ALL,
    sources: BUILT_IN,
    totalHosts: 0,
    polledDevices: 0,
    pollingEnabled: false,
    snmpDevices: 0,
    serviceCredentialSet: false,
    snmpProfiles: 0,
    backupPolicies: 0,
    backups: 0,
    notificationChannels: 0,
    flowCollectorEnabled: false,
    ...over,
  };
}

const keys = (inp: SetupInputs) => buildSetupSteps(inp, NOW).map((s) => s.key);
const doneKeys = (inp: SetupInputs) =>
  buildSetupSteps(inp, NOW)
    .filter((s) => s.done)
    .map((s) => s.key);

describe('connected sources', () => {
  it('ignores the built-in, demo and disabled sources', () => {
    expect(BUILT_IN.some(isConnectedSource)).toBe(false);
    expect(isConnectedSource(source({ demo: true }))).toBe(false);
    expect(isConnectedSource(source({ type: 'aws', enabled: false }))).toBe(false);
    expect(isConnectedSource(source({ type: 'cato' }))).toBe(true);
    expect(isConnectedSource(source({ type: 'azure' }))).toBe(true);
  });

  it('counts a success or partial collection, not a failed or missing one', () => {
    expect(hasCollected(source(), NOW)).toBe(true);
    expect(hasCollected(source({ status: 'partial' }), NOW)).toBe(true);
    expect(hasCollected(source({ status: 'failed' }), NOW)).toBe(false);
    expect(hasCollected(source({ status: 'never', last_collected_at: null }), NOW)).toBe(false);
    expect(hasCollected({ ...BUILT_IN[1], status: 'success', last_collected_at: new Date(NOW).toISOString() }, NOW)).toBe(false);
  });
});

describe('buildSetupSteps', () => {
  it('lists every step for an admin on a fresh install, none done', () => {
    expect(keys(fresh())).toEqual([
      'source',
      'collection',
      'devices',
      'polling',
      'snmp',
      'credential',
      'backups',
      'notifications',
    ]);
    expect(doneKeys(fresh())).toEqual([]);
  });

  it('marks steps done from the data', () => {
    const inp = fresh({
      sources: [...BUILT_IN, source({ type: 'cato', status: 'never', last_collected_at: null })],
      totalHosts: 3,
      backupPolicies: 1,
    });
    expect(doneKeys(inp)).toEqual(['source', 'devices', 'backups']);
    const all = fresh({
      sources: [source()],
      totalHosts: 3,
      polledDevices: 2,
      pollingEnabled: true,
      snmpDevices: 1,
      serviceCredentialSet: true,
      snmpProfiles: 1,
      backupPolicies: 1,
      notificationChannels: 1,
    });
    expect(setupProgress(buildSetupSteps(all, NOW))).toEqual({ done: 8, total: 8, complete: true });
  });

  it('leaves out admin-only steps for other users', () => {
    expect(keys(fresh({ isAdmin: false }))).toEqual(['devices', 'backups']);
  });

  it('leaves out steps behind a feature the user lacks', () => {
    const can = { topology: false, inventory: false, configBackups: false, trafficAnalysis: false };
    expect(keys(fresh({ can }))).toEqual(['polling', 'credential', 'notifications']);
  });

  it('leaves out steps whose state is unknown', () => {
    const inp = fresh({
      sources: undefined,
      notificationChannels: undefined,
      backupPolicies: undefined,
      pollingEnabled: undefined,
      serviceCredentialSet: undefined,
    });
    expect(keys(inp)).toEqual(['devices', 'snmp']);
    expect(keys(fresh({ snmpDevices: undefined }))).not.toContain('snmp');
  });

  it('turns polling on in place, with the polling settings as the fallback', () => {
    const step = (on: boolean) => buildSetupSteps(fresh({ pollingEnabled: on }), NOW).find((s) => s.key === 'polling');
    expect(step(false)).toMatchObject({
      title: 'Turn on polling',
      done: false,
      action: { to: SETUP_LINKS.monitoring, enablePolling: true },
    });
    expect(step(true)?.done).toBe(true);
  });

  it('asks for an SNMP profile until one exists, then for its assignment', () => {
    const snmp = (profiles: number, devices = 0) =>
      buildSetupSteps(fresh({ snmpProfiles: profiles, snmpDevices: devices }), NOW).find((s) => s.key === 'snmp');
    expect(snmp(0)?.title).toBe('Poll devices with SNMP');
    expect(snmp(0)?.action).toEqual({ to: SETUP_LINKS.snmpProfiles, label: 'Create an SNMP profile' });
    expect(snmp(2)?.action).toEqual({ to: SETUP_LINKS.snmpProfiles, label: 'Assign a profile to a group' });
    expect(snmp(2)?.why).toMatch(/inventory group/);
    expect(snmp(2, 3)?.done).toBe(true);
  });

  it('links the service credential step to the Authentication settings', () => {
    const step = (set: boolean) =>
      buildSetupSteps(fresh({ serviceCredentialSet: set }), NOW).find((s) => s.key === 'credential');
    expect(step(false)?.title).toBe('Set a service credential');
    expect(step(false)?.action.to).toBe(SETUP_LINKS.authentication);
    expect(step(true)?.done).toBe(true);
  });

  it('is complete with no steps at all', () => {
    expect(setupProgress([]).complete).toBe(true);
  });
});

describe('panelVisibility', () => {
  it('hides what is not set up', () => {
    const vis = panelVisibility(fresh(), NOT_PENDING);
    expect(vis).toEqual({
      overview: 'hidden',
      groups: 'hidden',
      response: 'hidden',
      bandwidth: 'hidden',
      devices: 'hidden',
      health: 'hidden',
      talkers: 'hidden',
      backups: 'hidden',
    });
  });

  it('shows panels once set up', () => {
    const vis = panelVisibility(
      fresh({ polledDevices: 1, snmpDevices: 1, flowCollectorEnabled: true, backupPolicies: 0, backups: 4 }),
      NOT_PENDING,
    );
    expect(Object.values(vis).every((v) => v === 'shown')).toBe(true);
  });

  it('hides only Busiest Interfaces when no polled device has SNMP data', () => {
    const vis = panelVisibility(fresh({ polledDevices: 3, snmpDevices: 0 }), NOT_PENDING);
    expect(vis.bandwidth).toBe('hidden');
    expect([vis.overview, vis.groups, vis.response, vis.devices, vis.health]).toEqual([
      'shown',
      'shown',
      'shown',
      'shown',
      'shown',
    ]);
    // An unknown SNMP count keeps the panel.
    expect(panelVisibility(fresh({ polledDevices: 3, snmpDevices: undefined }), NOT_PENDING).bandwidth).toBe('shown');
  });

  it('waits on a loading prerequisite and keeps a panel whose check failed', () => {
    const loading = fresh({ flowCollectorEnabled: undefined, backupPolicies: undefined, backups: undefined });
    const vis = panelVisibility(loading, { flowStatus: true, backupSummary: true });
    expect([vis.talkers, vis.backups]).toEqual(['pending', 'pending']);
    const failed = panelVisibility(loading, NOT_PENDING);
    expect([failed.talkers, failed.backups]).toEqual(['shown', 'shown']);
  });

  it('drops panels behind a feature the user lacks', () => {
    const can = { ...ALL, configBackups: false, trafficAnalysis: false };
    const vis = panelVisibility(fresh({ can }), NOT_PENDING);
    expect([vis.talkers, vis.backups]).toEqual(['absent', 'absent']);
  });
});

describe('notSetUpEntries', () => {
  it('groups the hidden panels by what they need', () => {
    const inp = fresh();
    const entries = notSetUpEntries(panelVisibility(inp, NOT_PENDING), inp);
    expect(entries.map((e) => e.key)).toEqual(['polling', 'flows', 'backups']);
    expect(entries[0].panels).toEqual([
      'Overall Health',
      'Group Health',
      'Average Response Time',
      'Busiest Interfaces',
      'Devices',
      'Device Health',
    ]);
    expect(entries[0].needs).toBe(
      'Inventory devices, with polling switched on. The first poll runs within one poll interval (5 minutes by default).',
    );
    expect(entries.map((e) => e.action?.to)).toEqual([
      SETUP_LINKS.monitoring,
      SETUP_LINKS.netflow,
      SETUP_LINKS.backupPolicy,
    ]);
  });

  it('points the polling entry at what is missing', () => {
    const action = (over: Partial<SetupInputs>) => {
      const inp = fresh(over);
      return notSetUpEntries(panelVisibility(inp, NOT_PENDING), inp).find((e) => e.key === 'polling')?.action;
    };
    expect(action({ pollingEnabled: false, totalHosts: 4 })?.to).toBe(SETUP_LINKS.monitoring);
    expect(action({ pollingEnabled: true, totalHosts: 0 })).toEqual({ to: SETUP_LINKS.discovery, label: 'Discover devices' });
    expect(action({ pollingEnabled: undefined, totalHosts: 0 })?.to).toBe(SETUP_LINKS.discovery);
    // Polling on and devices in inventory: the first poll is on its way.
    expect(action({ pollingEnabled: true, totalHosts: 4 })).toBeUndefined();
  });

  it('lists Busiest Interfaces under SNMP when devices answer ping only', () => {
    const inp = fresh({ polledDevices: 3, snmpDevices: 0, snmpProfiles: 1, flowCollectorEnabled: true, backupPolicies: 1 });
    expect(notSetUpEntries(panelVisibility(inp, NOT_PENDING), inp)).toEqual([
      {
        key: 'snmp',
        panels: ['Busiest Interfaces'],
        needs: 'An SNMP profile assigned to an inventory group.',
        action: { to: SETUP_LINKS.snmpProfiles, label: 'Assign a profile to a group' },
        askAdmin: false,
      },
    ]);
    const noProfile = { ...inp, snmpProfiles: 0 };
    expect(notSetUpEntries(panelVisibility(noProfile, NOT_PENDING), noProfile)[0].action?.label).toBe(
      'Create an SNMP profile',
    );
  });

  it('offers no admin-only link to other users', () => {
    const inp = fresh({ isAdmin: false });
    const entries = notSetUpEntries(panelVisibility(inp, NOT_PENDING), inp);
    expect(entries.map((e) => e.action?.to)).toEqual([SETUP_LINKS.discovery, undefined, SETUP_LINKS.backupPolicy]);
    expect(entries.map((e) => e.askAdmin)).toEqual([false, true, false]);
    const snmp = fresh({ isAdmin: false, polledDevices: 3, snmpDevices: 0 });
    const snmpEntry = notSetUpEntries(panelVisibility(snmp, NOT_PENDING), snmp).find((e) => e.key === 'snmp');
    expect(snmpEntry).toMatchObject({ action: undefined, askAdmin: true });
  });

  it('is empty when everything is set up', () => {
    const inp = fresh({ polledDevices: 1, snmpDevices: 1, flowCollectorEnabled: true, backupPolicies: 1 });
    expect(notSetUpEntries(panelVisibility(inp, NOT_PENDING), inp)).toEqual([]);
  });
});
