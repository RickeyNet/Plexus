// Pure helpers of the Wireless tab (Monitoring -> Devices -> Wireless) and the device
// page's access point panel.
import type { AccessPoint, AccessPointRadio, AccessPointSample, AccessPointState } from '@/api/wireless';
import type { TimeSeries, TimeSeriesPoint } from '@/lib/echart';
import type { Tone } from '@/lib/severity';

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

/** "Down" with why, for an AP not joined. */
export function stateDetail(ap: AccessPoint): string {
  if (ap.state === 'up' || !ap.raw_status) return '';
  return ap.raw_status;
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
