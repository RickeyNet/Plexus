import { describe, expect, it } from 'vitest';

import type { IpamIpHistoryEntry, IpamSubnetForecast, IpamUtilizationSnapshot } from '@/api/ipam';
import { formatBackendDate, formatBackendDateTime } from '@/lib/datetime';

import {
  fillAlertText,
  forecastText,
  historySourceLabel,
  historyStatus,
  historyVrf,
  ownerAtText,
  snapshotInUsePct,
  snapshotScheduleText,
  snapshotSummary,
  utilizationPoints,
  vrfLabel,
} from './addressHistory';

function snap(over: Partial<IpamUtilizationSnapshot>): IpamUtilizationSnapshot {
  return {
    id: 1,
    subnet: '192.0.2.0/24',
    vrf_name: '',
    total: 254,
    used: 30,
    reserved: 2,
    pending: 0,
    free: 222,
    utilization_pct: 12.598,
    captured_at: '2026-07-07T12:00:00.123456',
    ...over,
  };
}

function holder(over: Partial<IpamIpHistoryEntry>): IpamIpHistoryEntry {
  return {
    id: 1,
    address: '192.0.2.20',
    vrf_name: '',
    hostname: 'printer-01',
    source_type: 'host',
    source_ref: '7',
    started_at: '2026-07-01T08:00:00',
    ended_at: null,
    recorded_by: '',
    note: 'host added',
    ...over,
  };
}

describe('utilizationPoints', () => {
  it('turns newest-first snapshots into oldest-first in-use points read as UTC', () => {
    const points = utilizationPoints([
      snap({ id: 3, captured_at: '2026-07-09 12:00:00', in_use_pct: 20 }),
      snap({ id: 2, captured_at: '2026-07-08T12:00:00', in_use_pct: 15.04 }),
      snap({ id: 1, captured_at: '2026-07-07T12:00:00.123456', in_use_pct: 12.598 }),
    ]);
    expect(points).toEqual([
      { time: '2026-07-07T12:00:00.123Z', value: 12.6 },
      { time: '2026-07-08T12:00:00.000Z', value: 15 },
      { time: '2026-07-09T12:00:00.000Z', value: 20 },
    ]);
  });

  it('leaves out a snapshot without a readable time', () => {
    expect(utilizationPoints([snap({ captured_at: null }), snap({ captured_at: 'not a time' })])).toEqual([]);
    expect(utilizationPoints([])).toEqual([]);
  });
});

describe('snapshotSummary', () => {
  it('names the percent and every count', () => {
    expect(snapshotSummary(snap({}))).toBe('11.8% in use · 30 used, 2 reserved, 0 pending, 222 free of 254');
  });

  it('takes the in-use percent from the row, else works it out', () => {
    expect(snapshotInUsePct(snap({ in_use_pct: 40.5 }))).toBe(40.5);
    expect(snapshotInUsePct(snap({ used: 127 }))).toBe(50);
    expect(snapshotInUsePct(snap({ total: 0 }))).toBe(0);
  });
});

function forecast(over: Partial<IpamSubnetForecast>): IpamSubnetForecast {
  return {
    basis: 'in_use_pct',
    target_pct: 90,
    lookback_days: 30,
    points: 6,
    current_pct: 70,
    slope_pct_per_day: 1.5,
    days_to_target: 13.4,
    projected_at: '2026-08-01T12:00:00',
    reached: false,
    ...over,
  };
}

describe('forecastText', () => {
  it('says when the subnet reaches the target', () => {
    expect(forecastText(forecast({}))).toBe(
      `Reaches 90% in about 13 days (${formatBackendDate('2026-08-01T12:00:00')}), from 6 snapshots over 30 days.`,
    );
    expect(forecastText(forecast({ days_to_target: 0.4 }))).toContain('Reaches 90% within a day');
  });

  it('names a full, a steady and an unknown subnet', () => {
    expect(forecastText(forecast({ reached: true, days_to_target: null }))).toBe('At or above 90% now.');
    expect(forecastText(forecast({ slope_pct_per_day: 0, days_to_target: null, projected_at: null }))).toBe(
      'Not filling: use is flat or falling over the last 30 days.',
    );
    // It rose in the window and has stood still since.
    expect(forecastText(forecast({ days_to_target: null, projected_at: null }))).toBe(
      'Not filling: use is no higher than a week ago.',
    );
    expect(forecastText(null)).toBe('No forecast yet: it needs two weeks of snapshots in the last 30 days.');
  });
});

describe('fillAlertText', () => {
  it('names the level, since when and why', () => {
    expect(
      fillAlertText({ level: 'critical', reason: 'threshold', in_use_pct: 93.06, days_to_target: null, since: null }),
    ).toBe('Critical fill alert: 93.1% in use.');
    expect(
      fillAlertText({
        level: 'warning',
        reason: 'forecast',
        in_use_pct: 61,
        days_to_target: 20.2,
        since: '2026-07-09T08:00:00',
      }),
    ).toBe(`Warning fill alert since ${formatBackendDateTime('2026-07-09T08:00:00')}: 61% in use, forecast to fill in about 20 days.`);
  });
});

describe('snapshotScheduleText', () => {
  it('says how often snapshots are taken', () => {
    expect(snapshotScheduleText({ enabled: true, interval_hours: 24 })).toBe('Plexus takes one every 24 hours.');
    expect(snapshotScheduleText({ enabled: true, interval_hours: 1 })).toBe('Plexus takes one every hour.');
    expect(snapshotScheduleText({ enabled: false, interval_hours: 24 })).toBe('Scheduled snapshots are off.');
    expect(snapshotScheduleText(undefined)).toBe('');
  });
});

describe('history labels', () => {
  it('names the record a holder came from', () => {
    expect(historySourceLabel('host')).toBe('Inventory host');
    expect(historySourceLabel('ipam_allocation')).toBe('Local allocation');
    expect(historySourceLabel('netbox')).toBe('netbox');
    expect(historySourceLabel('')).toBe('Unknown');
  });

  it('says whether the address is still held', () => {
    expect(historyStatus({ ended_at: null })).toBe('Current');
    expect(historyStatus({ ended_at: '2026-07-02T08:00:00' })).toBe('Ended');
  });

  it('labels the VRF', () => {
    expect(vrfLabel('blue')).toBe('VRF blue');
    expect(vrfLabel('')).toBe('No VRF');
  });

  it("reads a row's history under its own VRF, else the subnet's", () => {
    expect(historyVrf({ vrf_name: 'blue' }, '')).toBe('blue');
    expect(historyVrf({ vrf_name: '' }, 'red')).toBe('');
    expect(historyVrf({}, 'red')).toBe('red');
  });
});

describe('ownerAtText', () => {
  it('says nobody held it', () => {
    expect(ownerAtText(null)).toBe('Nobody held it then.');
  });

  it('names a current holder and its source', () => {
    const text = ownerAtText(holder({}));
    expect(text).toMatch(/^printer-01 \(Inventory host\), from .+ and still holds it\.$/);
  });

  it('names when an ended holder gave it up', () => {
    const text = ownerAtText(holder({ hostname: '', source_type: 'ipam_allocation', ended_at: '2026-07-02T08:00:00' }));
    expect(text).toMatch(/^A holder with no name \(Local allocation\), from .+ until .+\.$/);
  });
});
