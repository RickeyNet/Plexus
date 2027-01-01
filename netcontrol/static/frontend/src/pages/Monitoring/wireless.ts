// Pure helpers of the Wireless tab (Monitoring -> Devices -> Wireless), the client
// search beside it and the device page's access point panel.
import type { AccessPoint, AccessPointRadio, AccessPointSample, AccessPointState, ClientFailures } from '@/api/wireless';
import type { TimeSeries, TimeSeriesPoint } from '@/lib/echart';
import type { Tone } from '@/lib/severity';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';

import { subjectAlertsPath } from './helpers';

export const AP_STATE_LABELS: Record<AccessPointState, string> = {
  up: 'Joined',
  down: 'Down',
  disabled: 'Disabled',
  joining: 'Joining',
  unknown: 'Unknown',
};

export const AP_STATE_TONES: Record<AccessPointState, Tone> = {
  up: 'success',
  down: 'danger',
  disabled: 'neutral',
  joining: 'info',
  unknown: 'neutral',
};

export const AP_STATE_FILTERS: { key: AccessPointState | ''; label: string }[] = [
  { key: '', label: 'All' },
  { key: 'up', label: 'Joined' },
  { key: 'down', label: 'Down' },
  { key: 'disabled', label: 'Disabled' },
];

export const VENDOR_LABELS: Record<string, string> = {
  cisco: 'Cisco',
  aruba: 'Aruba',
  ruckus: 'Ruckus',
  extreme: 'Extreme',
  ubiquiti: 'Ubiquiti',
  meraki: 'Meraki',
};

/** The key of an AP's controller, as `WirelessController.key`. */
export function controllerKey(ap: Pick<AccessPoint, 'host_id' | 'org_ref'>): string {
  return ap.host_id != null ? `host:${ap.host_id}` : `meraki:${ap.org_ref}`;
}

export interface AccessPointFilter {
  controller: string;
  state: AccessPointState | '';
  search: string;
}

/** The APs a filter keeps: one controller, one state, and a search on name, MAC, model, serial, location and network. */
export function filterAccessPoints(aps: AccessPoint[], filter: AccessPointFilter): AccessPoint[] {
  const needle = filter.search.trim().toLowerCase();
  return aps.filter((ap) => {
    if (filter.controller && controllerKey(ap) !== filter.controller) return false;
    if (filter.state && ap.state !== filter.state) return false;
    if (!needle) return true;
    return [ap.name, ap.mac, ap.model, ap.serial, ap.location, ap.network, ap.controller].some((v) =>
      v.toLowerCase().includes(needle),
    );
  });
}

/** How many APs each state filter keeps (`''`: all). */
export function apStateCounts(aps: AccessPoint[]): Record<AccessPointState | '', number> {
  const counts: Record<AccessPointState | '', number> = { '': aps.length, up: 0, down: 0, disabled: 0, joining: 0, unknown: 0 };
  for (const ap of aps) counts[ap.state] += 1;
  return counts;
}

/** "5 GHz ch 36: 42%" (parts left out when not read); "5 GHz: off" for a radio that is off. */
export function radioText(radio: AccessPointRadio): string {
  if (radio.enabled === false) return `${radio.band || `Radio ${radio.slot}`}: off`;
  const where = [radio.band, radio.channel != null ? `ch ${radio.channel}` : ''].filter(Boolean).join(' ');
  const util = radio.utilization != null ? `${Math.round(radio.utilization)}%` : '';
  if (where && util) return `${where}: ${util}`;
  return where || util || '-';
}

/** The tone of a utilization value against the alert threshold. */
export function utilizationTone(value: number | null, threshold: number): Tone {
  if (value == null) return 'neutral';
  if (value >= threshold) return 'danger';
  if (value >= threshold * 0.75) return 'warning';
  return 'success';
}

export function clientPoints(samples: AccessPointSample[]): TimeSeriesPoint[] {
  return samples.filter((s) => s.clients != null).map((s) => ({ time: s.sampled_at, value: s.clients as number }));
}

/** One utilization series per radio (by band and slot), in time order. */
export function utilizationSeries(samples: AccessPointSample[]): TimeSeries[] {
  const bySlot = new Map<string, TimeSeries>();
  for (const sample of samples) {
    for (const radio of sample.radios) {
      if (radio.utilization == null) continue;
      const key = `${radio.band}|${radio.slot}`;
      let series = bySlot.get(key);
      if (!series) {
        series = { name: radio.band || `Radio ${radio.slot}`, data: [] };
        bySlot.set(key, series);
      }
      series.data.push({ time: sample.sampled_at, value: radio.utilization });
    }
  }
  const out = [...bySlot.values()];
  // Two radios on one band (a dual 5 GHz AP) are told apart by slot.
  const names = out.map((s) => s.name);
  for (const [key, series] of bySlot) {
    if (names.filter((n) => n === series.name).length > 1) series.name = `${series.name} (radio ${key.split('|')[1]})`;
  }
  return out.sort((a, b) => a.name.localeCompare(b.name));
}

/** The query parameter of the open access point detail (its id), on the Wireless tab and a controller's device page. */
export const AP_PARAM = 'ap';

/** Wireless tab filters kept in the URL. */
export const AP_CONTROLLER_PARAM = 'controller';
export const AP_STATE_PARAM = 'state';
export const AP_SEARCH_PARAM = 'q';

/** An access point id from the URL: a positive whole number, else null. */
export function parseApId(value: string | null): number | null {
  if (!value || !/^\d{1,12}$/.test(value)) return null;
  const n = Number(value);
  return n > 0 ? n : null;
}

/** A state filter from the URL, else null (all states). */
export function parseApState(value: string | null): AccessPointState | null {
  return AP_STATE_FILTERS.some((f) => f.key && f.key === value) ? (value as AccessPointState) : null;
}

/** The thresholds an AP's reasons are measured against (`WirelessSettings`). */
export interface ApThresholds {
  utilThreshold: number;
  /** 0 or absent: no client count alert. */
  clientsThreshold?: number;
}

/**
 * Why an access point is listed as down or busy, one plain line per reason:
 * what was read, against what, since when, and whether an alert is open
 * (`alerting`, the open wireless alerts of the AP). Empty for an AP that is
 * joined and within its thresholds.
 */
export function apReasons(ap: AccessPoint, limits: ApThresholds, now: number = Date.now()): string[] {
  const lines: string[] = [];
  const alerting = new Set(ap.alerting ?? []);
  const alerted = (kind: string) => (alerting.has(kind) ? 'alert open' : '');
  const since = ap.state_since ? `since ${formatBackendDateTime(ap.state_since)} (${formatRelativeTime(ap.state_since, now)})` : '';
  if (ap.state === 'down' || ap.state === 'joining' || ap.missing) {
    const what = ap.missing
      ? 'Not in the controller\'s last read'
      : ap.state === 'joining'
        ? 'Joining its controller'
        : 'Down';
    const said = ap.raw_status ? `controller reports "${ap.raw_status}"` : '';
    lines.push([what, said, since, alerted('down')].filter(Boolean).join(' · '));
  } else if (ap.state === 'disabled') {
    lines.push(['Disabled on its controller', ap.raw_status ? `controller reports "${ap.raw_status}"` : '', since].filter(Boolean).join(' · '));
  }
  const util = ap.max_utilization;
  if (alerting.has('util') || (util != null && util >= limits.utilThreshold)) {
    const value = util != null ? `${Math.round(util)}%` : 'high';
    lines.push(
      [`Busiest radio channel utilization ${value} against ${Math.round(limits.utilThreshold)}%`, alerted('util')]
        .filter(Boolean)
        .join(' · '),
    );
  }
  const maxClients = limits.clientsThreshold ?? 0;
  if (alerting.has('clients') || (maxClients > 0 && ap.clients != null && ap.clients >= maxClients)) {
    const against = maxClients > 0 ? ` against ${maxClients}` : '';
    lines.push([`${ap.clients ?? '-'} clients${against}`, alerted('clients')].filter(Boolean).join(' · '));
  }
  return lines;
}

/**
 * The alerts of an access point, every state: its own down, channel
 * utilization and clients alerts, by the AP's id (the server turns it into
 * their keys), not by its name.
 */
export function apAlertsLink(ap: Pick<AccessPoint, 'id' | 'name' | 'mac'>): string {
  return subjectAlertsPath('ap', ap.id, ap.name || ap.mac);
}

/** How many clients one search shows. */
export const CLIENT_LIMIT = 200;

export const FAILURE_STEP_LABELS = {
  association: 'Association',
  authentication: 'Authentication',
  dhcp: 'DHCP',
} as const;

/** "Association 1", "DHCP 2": the steps a client failed at, in join order; empty when it had none. */
export function failureCounts(failures: ClientFailures): string[] {
  return (['association', 'authentication', 'dhcp'] as const)
    .filter((step) => failures[step] > 0)
    .map((step) => `${FAILURE_STEP_LABELS[step]} ${failures[step]}`);
}

/** The latest failure in one line: the step, the vendor's type and when; '' when there is none. */
export function lastFailureText(failures: ClientFailures): string {
  const last = failures.last;
  if (!last) return '';
  return ['Latest: ' + FAILURE_STEP_LABELS[last.step], last.type, last.at ? formatBackendDateTime(last.at) : '']
    .filter(Boolean)
    .join(' · ');
}
