/**
 * Monitoring modes of inventory groups and hosts (the backend's
 * `netcontrol.monitoring_mode`): `full` pings and reads SNMP and SSH, `ping`
 * only pings, `source` takes up/down from the topology source the host was
 * imported from, `off` keeps the host in inventory only. A host inherits its
 * group's mode unless it has its own. Pure, so it is unit tested
 * (monitoringMode.test.ts).
 */
import type { MonitoredBy, MonitoringMode, MonitoringPoll, MonitoringSource } from '@/api/monitoring';
import { type Tone, vendorDownWord } from '@/lib/severity';

export const MONITORING_MODES: MonitoringMode[] = ['full', 'ping', 'source', 'off'];

export const MONITORING_MODE_LABELS: Record<MonitoringMode, string> = {
  full: 'Full (ping, SNMP, SSH)',
  ping: 'Ping only',
  source: 'From topology source',
  off: 'Off (inventory only)',
};

/** The select value of a host that inherits its group's mode. */
export const INHERIT_MODE = '';

/** The options of the "Monitoring" select of a group or a host. */
export function monitoringModeOptions(
  kind: 'group' | 'host',
  groupMode?: MonitoringMode | null,
): { value: string; label: string }[] {
  const options = MONITORING_MODES.map((mode) => ({ value: mode, label: MONITORING_MODE_LABELS[mode] }));
  if (kind === 'group') return options;
  const inherited = groupMode ? ` (${MONITORING_MODE_LABELS[groupMode]})` : '';
  return [{ value: INHERIT_MODE, label: `Inherit from group${inherited}` }, ...options];
}

/** A select value as the mode to send: null (inherit) for the inherit option. */
export function parseMonitoringMode(value: string): MonitoringMode | null {
  return (MONITORING_MODES as string[]).includes(value) ? (value as MonitoringMode) : null;
}

/**
 * The `monitoring_mode` a host or group form sends: on a create the value
 * when one is set; on an edit only a change (undefined leaves the stored
 * value alone).
 */
export function monitoringModeToSend(
  saved: MonitoringMode | null | undefined,
  value: MonitoringMode | null,
  isEdit: boolean,
): MonitoringMode | null | undefined {
  if (!isEdit) return value ?? undefined;
  return (saved ?? null) === value ? undefined : value;
}

export const MONITORED_BY_FILTERS: { value: MonitoredBy | ''; label: string }[] = [
  { value: '', label: 'Monitored by: any' },
  { value: 'poll', label: 'Poll (central)' },
  { value: 'remote', label: 'Remote poller' },
  { value: 'ping', label: 'Ping only' },
  { value: 'source', label: 'Topology source' },
  { value: 'off', label: 'Off' },
];

const PROVIDER_LABELS: Record<string, string> = {
  meraki: 'Meraki',
  cato: 'Cato',
  fmc: 'Cisco FMC',
  panorama: 'Panorama',
  appgate: 'Appgate',
  opnsense: 'OPNsense',
  vsphere: 'VMware vSphere',
  bigip: 'F5 BIG-IP',
  cisco_sdwan: 'Cisco Catalyst SD-WAN',
  cisco_aci: 'Cisco ACI',
  hyperv: 'Microsoft Hyper-V',
  aws: 'AWS',
  azure: 'Azure',
  gcp: 'GCP',
};

/** The display name of a topology source provider key. */
export function providerLabel(provider: string): string {
  return PROVIDER_LABELS[provider] ?? provider;
}

type MonitoredRow = Pick<
  MonitoringPoll,
  'monitored_by' | 'effective_monitoring_mode' | 'poller' | 'source' | 'source_linked'
>;

/**
 * The Devices tab's "Monitored by" text: `Poll`, `Remote poller <name>`,
 * `Ping only`, `Source: <provider> <source name>` (or `Source: no source
 * link`) and `Off`. A row from an older server (no `monitored_by`) is `Poll`.
 */
export function monitoredByLabel(row: MonitoredRow): string {
  const by = row.monitored_by ?? 'poll';
  if (by === 'off') return 'Off';
  if (by === 'source') {
    if (!row.source_linked) return 'Source: no source link';
    if (!row.source) return 'Source: no state collected yet';
    return `Source: ${providerLabel(row.source.provider)} ${row.source.org_name}`.trim();
  }
  if (by === 'remote') {
    const name = row.poller?.name ?? 'remote poller';
    return row.effective_monitoring_mode === 'ping' ? `Remote poller ${name} (ping only)` : `Remote poller ${name}`;
  }
  return by === 'ping' ? 'Ping only' : 'Poll';
}

/** The badge of a `source` host's entity state; null for other hosts. */
export function sourceStateBadge(row: Pick<MonitoringPoll, 'monitored_by' | 'source'>): { tone: Tone; label: string } | null {
  if (row.monitored_by !== 'source' || !row.source) return null;
  return sourceDeviceBadge(row.source);
}

/** The badge of a linked topology source device's stored state, whatever the host's mode. */
export function sourceDeviceBadge(source: MonitoringSource): { tone: Tone; label: string } {
  switch (source.state) {
    case 'up':
      return { tone: 'success', label: 'Up (source)' };
    case 'degraded':
      return { tone: 'warning', label: 'Degraded (source)' };
    case 'down':
      return { tone: 'danger', label: `${vendorDownWord(source.provider, source.raw_status, source.state) ?? 'Down'} (source)` };
    default:
      return { tone: 'neutral', label: source.missing ? 'Not in last collection' : 'Unknown (source)' };
  }
}

/** Whether a row shows poll metrics: not for a host the poller leaves out. */
export function showsPollMetrics(row: Pick<MonitoringPoll, 'monitored_by'>): boolean {
  return row.monitored_by !== 'source' && row.monitored_by !== 'off';
}
