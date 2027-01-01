import { describe, expect, it } from 'vitest';

import { merakiAlertsPath, type MerakiAlert } from '@/api/merakiAlerts';
import { vendorAlertsPath, type VendorAlert } from '@/api/vendorAlerts';

import { sortRows } from '@/lib/useTableSort';

import {
  EMPTY_FEED_FILTER,
  FEED_COMPARATORS,
  alertViaText,
  feedCountText,
  feedFilterActive,
  feedServerParams,
  feedSourceOptions,
  feedSources,
  feedStatusText,
  feedTieBreak,
  feedTotal,
  filterFeedRows,
  merakiAlertRow,
  pollSummary,
  backupFailureNote,
  vendorAlertRow,
  type AlertFeedRow,
} from './alertFeed';
import { vendorAlertFeedText } from './vendorAlertFeeds';

const cato: VendorAlert = {
  id: 1,
  provider: 'cato',
  alert_key: 'cato:7:uplink:1002:WAN 02:disconnected',
  org_ref: 7,
  org_name: 'Example Cato',
  entity_type: 'uplink',
  entity_id: '1002:WAN 02',
  entity_name: 'Branch-Madison WAN 02',
  site: 'Branch-Madison',
  serial: 'X1500-0003-CCCC',
  condition: 'disconnected',
  event_type: 'Connectivity',
  event_sub_type: 'Disconnected',
  title: 'Disconnected',
  message: 'Disconnected (demo)',
  severity: 'warning',
  status: 'open',
  auto_expire: false,
  started_at: '2026-11-20 08:00:00',
  resolved_at: '',
  first_seen: '2026-11-20 08:00:05',
  last_seen: '2026-11-20 08:00:05',
  occurrences: 1,
  host_id: null,
  alert_via: 'notification',
  muted: false,
};

describe('Azure backup failure notes', () => {
  const azure: VendorAlert = { ...cato, provider: 'azure', title: 'Backup failure', message: 'Fires when a scheduled backup fails' };
  it('says what failed and what Azure reported, apart from the rule description', () => {
    const detail = {
      backup_vault: 'example-vault',
      backup_item: 'app-vm-01',
      backup_operation: 'Backup',
      backup_job_id: 'job-1',
      backup_error_code: '400042',
      backup_error_message: 'The VM agent is not responding',
      rule_description: 'Fires when a scheduled backup fails',
    };
    const row = vendorAlertRow({ ...azure, detail });
    expect(row.note).toBe('Item: app-vm-01 · Operation: Backup · Job: job-1 · Azure reported: 400042 The VM agent is not responding');
    expect(row.message).toBe('Fires when a scheduled backup fails');
    expect(row.note).not.toContain('Fires when');
  });

  it('says Azure gave no reason for a sparse alert, and adds nothing to any other alert', () => {
    expect(backupFailureNote({ backup_vault: 'example-vault', rule_description: 'x' })).toBe(
      "Azure gave no specific reason; see the vault's Backup Jobs view",
    );
    expect(backupFailureNote({ rule_description: 'x' })).toBe('');
    expect(backupFailureNote(undefined)).toBe('');
    expect(vendorAlertRow(cato).note).toBe('');
  });
});

describe('alert feed rows', () => {
  it('keeps acknowledgement and age visible for an unconfirmed ACI fault', () => {
    const row = vendorAlertRow({
      ...cato, provider: 'cisco_aci', event_sub_type: 'major',
      detail: { confirmed: false, ack: true, age_seconds: 90000, occur: 3 },
    });
    expect(row.via).toBe('major');
    expect(row.note).toBe('Unconfirmed · Open for 1d 1h · Acknowledged in APIC · APIC occurrences: 3');
  });

  it('maps a vendor alert to a table row', () => {
    const row = vendorAlertRow(cato);
    expect(row.subject).toBe('Branch-Madison WAN 02');
    expect(row.where).toBe('Branch-Madison');
    expect(row.source).toBe('Example Cato');
    expect(row.orgRef).toBe(7);
    expect(row.via).toBe('Disconnected');
    expect(row.lastAt).toBe('2026-11-20 08:00:05');
    // Searched in the columns the server searches: the serial is not one of them.
    expect(row.searchText).toContain('1002:wan 02');
    expect(row.searchText).toContain('connectivity');
    expect(row.searchText).not.toContain('x1500');
    const site = vendorAlertRow({ ...cato, entity_name: 'Branch-Madison', status: 'resolved', resolved_at: '2026-11-20 09:00:00' });
    expect(site.where).toBe('');
    expect(site.lastAt).toBe('2026-11-20 09:00:00');
    // The entity it is about, for its detail view ('' from an older server).
    expect(row.entityKey).toBe('');
    expect(vendorAlertRow({ ...cato, entity_key: 'cato:7:uplink:x' }).entityKey).toBe('cato:7:uplink:x');
  });

  it('maps a Meraki alert to the same row shape', () => {
    const meraki = {
      alert_key: 'meraki:5:d:Q2XX:device_down',
      org_ref: 5,
      org_name: '',
      network_name: 'Lobby',
      device_serial: 'Q2XX',
      device_name: '',
      alert_type: 'stopped_reporting',
      category: 'connectivity',
      title: 'APs went down',
      message: 'APs went down',
      severity: 'critical',
      status: 'open',
      started_at: '2026-11-20 08:00:00',
      resolved_at: '',
      last_seen: '2026-11-20 08:01:00',
      seen_via: ['poll', 'webhook'],
      alert_via: 'muted',
      muted: true,
    } as unknown as MerakiAlert;
    const row = merakiAlertRow(meraki);
    expect(row.subject).toBe('Q2XX');
    expect(row.source).toBe('5');
    expect(row.orgRef).toBe(5);
    expect(row.searchText).toContain('stopped_reporting');
    // The organization id is shown for an unnamed one but not searched, as on the server.
    expect(row.searchText).not.toContain('5');
    expect(row.via).toBe('poll, webhook');
    expect(row.muted).toBe(true);
    expect(merakiAlertRow({ ...meraki, entity_key: 'meraki:5:device:d:Q2XX' }).entityKey).toBe('meraki:5:device:d:Q2XX');
  });

  it('labels how Plexus alerted and the feed status', () => {
    expect(alertViaText('topology', 'critical')).toBe('Already notified (availability)');
    expect(alertViaText('', 'info')).toBe('Listed only');
    expect(alertViaText('', 'warning')).toBe('-');
    expect(feedStatusText('positioned')).toBe('Started (reads from now on)');
    expect(feedStatusText('')).toBe('Not polled yet');
    expect(feedStatusText('something_new')).toBe('something_new');
  });

  it('summarises Poll Now', () => {
    expect(pollSummary({ ok: true, polled: 2, new: 1, resolved: 0 }, 'account')).toBe('Polled 2 account(s): 1 new, 0 resolved.');
    expect(pollSummary({ ok: false, polled: 0, error: 'unknown provider' }, 'account')).toBe('Poll failed: unknown provider.');
    expect(pollSummary({ ok: false, polled: 3, failed: 1 }, 'organization')).toContain('1 failed');
    expect(pollSummary({ ok: false, polled: 1, failed: 1 }, 'subscription', 'Cloud Visibility > Accounts')).toContain(
      'See Cloud Visibility > Accounts',
    );
  });

  it('names the feeds and a partial read', () => {
    expect(feedStatusText('partial')).toBe('Reading, in part');
    expect(vendorAlertFeedText('aws').settingsWhere).toBe('Cloud Visibility > Accounts');
    expect(vendorAlertFeedText('azure').sourceNoun).toBe('subscription');
    expect(vendorAlertFeedText('cato').securityEvents).toBe(true);
    expect(vendorAlertFeedText('other').title).toBe('other alerts');
  });
});

// Invented feed rows: two organizations, one muted and one resolved alert.
function feedRow(over: Partial<AlertFeedRow>): AlertFeedRow {
  const row: AlertFeedRow = {
    key: over.title ?? 'k',
    severity: 'warning',
    status: 'open',
    title: 'Alert',
    message: '',
    subject: 'sw-01',
    where: 'Lobby',
    source: 'Example Org A',
    orgRef: 1,
    startedAt: '2026-11-20 08:00:00',
    lastAt: '2026-11-20 08:00:00',
    via: 'poll',
    alertVia: 'notification',
    muted: false,
    hostId: null,
    searchText: '',
    ...over,
  };
  row.searchText = [row.title, row.message, row.subject, row.where, row.source, row.via].join('\n').toLowerCase();
  return row;
}

const FEED: AlertFeedRow[] = [
  feedRow({ title: 'APs went down', subject: 'ap-lobby-02', severity: 'critical', lastAt: '2026-11-20 09:00:00' }),
  feedRow({ title: 'Uplink down', subject: 'mx-branch', where: 'Branch-West', source: 'Example Org B', orgRef: 2 }),
  feedRow({ title: 'Port flapping', subject: 'sw-02', severity: 'info', muted: true }),
  feedRow({ title: 'VPN down', subject: 'mx-hq', severity: 'critical', status: 'resolved', lastAt: '2026-11-20 10:00:00' }),
];

const titles = (rows: AlertFeedRow[]) => rows.map((r) => r.title);

describe('alert feed search and filters', () => {
  it('hides muted alerts unless asked and searches name, device, network, source and event', () => {
    expect(titles(filterFeedRows(FEED, EMPTY_FEED_FILTER))).toEqual(['APs went down', 'Uplink down', 'VPN down']);
    expect(filterFeedRows(FEED, { ...EMPTY_FEED_FILTER, showMuted: true })).toHaveLength(4);
    const search = (q: string) => titles(filterFeedRows(FEED, { ...EMPTY_FEED_FILTER, search: q }));
    expect(search('  aps WENT ')).toEqual(['APs went down']);
    expect(search('ap-lobby')).toEqual(['APs went down']);
    expect(search('branch-west')).toEqual(['Uplink down']);
    expect(search('org b')).toEqual(['Uplink down']);
    expect(search('port')).toEqual([]);
    expect(search('nothing like it')).toEqual([]);
  });

  it('narrows by severity and by organization, and says when it narrows', () => {
    const critical = { ...EMPTY_FEED_FILTER, severity: 'critical' };
    expect(titles(filterFeedRows(FEED, critical))).toEqual(['APs went down', 'VPN down']);
    const orgB = { ...EMPTY_FEED_FILTER, orgRef: 2 };
    expect(titles(filterFeedRows(FEED, orgB))).toEqual(['Uplink down']);
    expect(feedSources(FEED)).toEqual([
      { org_ref: 1, org_name: 'Example Org A' },
      { org_ref: 2, org_name: 'Example Org B' },
    ]);
    expect(feedFilterActive(EMPTY_FEED_FILTER)).toBe(false);
    expect(feedFilterActive({ ...EMPTY_FEED_FILTER, showMuted: true })).toBe(false);
    expect(feedFilterActive({ ...EMPTY_FEED_FILTER, search: '  ' })).toBe(false);
    expect(feedFilterActive(orgB)).toBe(true);
  });

  it('sorts open before resolved, most severe first, then by name, device or time', () => {
    const sorted = (key: keyof typeof FEED_COMPARATORS, dir: 'asc' | 'desc' = 'asc') =>
      titles(sortRows(FEED, FEED_COMPARATORS, { key, dir }, feedTieBreak));
    expect(sorted('severity')).toEqual(['APs went down', 'Uplink down', 'Port flapping', 'VPN down']);
    expect(sorted('title')).toEqual(['APs went down', 'Port flapping', 'Uplink down', 'VPN down']);
    expect(sorted('subject')).toEqual(['APs went down', 'Uplink down', 'VPN down', 'Port flapping']);
    expect(sorted('last', 'desc')).toEqual(['VPN down', 'APs went down', 'Uplink down', 'Port flapping']);
    expect(sorted('source', 'desc')[0]).toBe('Uplink down');
  });
});

describe('alert feed search on the server', () => {
  it('sends the debounced search, the severity and the organization id', () => {
    const filter = { ...EMPTY_FEED_FILTER, search: 'typing more', severity: 'warning', orgRef: 7, showMuted: true };
    expect(feedServerParams(filter, '  lobby ')).toEqual({ q: 'lobby', severity: 'warning', org_ref: 7 });
    expect(vendorAlertsPath('cato', false, { q: 'lobby', severity: 'warning', org_ref: 7 })).toBe(
      '/monitoring/vendor-alerts?provider=cato&include_resolved=false&q=lobby&severity=warning&org_ref=7',
    );
    expect(vendorAlertsPath('aws', true)).toBe('/monitoring/vendor-alerts?provider=aws&include_resolved=true');
    expect(merakiAlertsPath(false, feedServerParams(EMPTY_FEED_FILTER, ''))).toBe(
      '/monitoring/meraki-alerts?include_resolved=false',
    );
    expect(merakiAlertsPath(true, { q: '50% loss' })).toBe('/monitoring/meraki-alerts?include_resolved=true&q=50%25+loss');
  });

  it('offers the sources the server lists, else those of the rows, and keeps the chosen one', () => {
    const server = [
      { org_ref: 9, org_name: 'Example Org C', count: 4 },
      { org_ref: 3, org_name: '', count: 1 },
    ];
    expect(feedSourceOptions(server, FEED, null)).toEqual([
      { value: 9, label: 'Example Org C' },
      { value: 3, label: '3' },
    ]);
    expect(feedSourceOptions(undefined, FEED, null).map((o) => o.label)).toEqual(['Example Org A', 'Example Org B']);
    expect(feedSourceOptions(server, FEED, 2).at(-1)).toEqual({ value: 2, label: 'Example Org B' });
    expect(feedTotal(server)).toBe(5);
    expect(feedTotal(undefined)).toBeUndefined();
    expect(feedTotal([{ org_ref: 1, org_name: 'Example Org A' }])).toBeUndefined();
  });

  it('says when the list is cut off, else how many of the feed a filter shows', () => {
    const base = { shown: 480, returned: 500, total: 1200, feedTotal: 1500, narrowed: false };
    expect(feedCountText(base)).toBe(
      `Showing the first 500 of ${(1200).toLocaleString()} matching alerts - narrow the search.`,
    );
    expect(feedCountText({ ...base, total: 500 })).toBe('');
    expect(feedCountText({ shown: 3, returned: 3, total: 3, feedTotal: 40, narrowed: true })).toBe('Showing 3 of 40 alerts.');
    // An older server sends no total.
    expect(feedCountText({ shown: 3, returned: 10, total: undefined, feedTotal: 10, narrowed: true })).toBe(
      'Showing 3 of 10 alerts.',
    );
  });
});
