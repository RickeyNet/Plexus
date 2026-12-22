import { describe, expect, it } from 'vitest';

import type { ApPlacement } from '@/api/apPlanner';
import { toCsv } from '@/lib/csv';

import {
  apCsvRows,
  apTooltip,
  draftsToRadios,
  isValidChannel,
  nameChange,
  observedLabel,
  plannedDiffers,
  positionSourceLabel,
  radioDraft,
  radioDraftErrors,
  radioDrafts,
  VALID_CHANNELS,
  VALID_WIDTHS,
} from './radios';

const AP: ApPlacement = {
  id: 7,
  floor_id: 3,
  org_ref: 1,
  serial: 'Q2XX-AAAA-0001',
  name: 'AP-Lobby-01',
  vendor_name: 'AP-Lobby-01',
  name_state: 'same',
  model: 'MR46',
  mac: '00:00:5e:00:53:01',
  x_pct: 0.25,
  y_pct: 0.5,
  position_source: 'vendor',
  locked: false,
  needs_review: false,
  lat: null,
  lng: null,
  radios: [
    { band: '2.4', enabled: true, channel: 6, width_mhz: 20, power_dbm: 11 },
    { band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 },
  ],
  observed: [
    { band: '2.4', enabled: true, channel: 1, width_mhz: 20, power_dbm: 11 },
    { band: '5', enabled: true, channel: 36, width_mhz: 40, power_dbm: 14 },
  ],
  observed_at: '2026-12-01T10:00:00',
  rf_profile: 'Basic Indoor',
  notes: '',
  status: 'online',
  clients: 12,
  utilization: [],
  created_at: '2026-12-01T10:00:00',
  updated_at: '2026-12-01T10:00:00',
};

describe('valid channels and widths', () => {
  it('lists the channels of each band', () => {
    expect(VALID_CHANNELS['2.4']).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]);
    expect(VALID_CHANNELS['5']).toHaveLength(28);
    for (const ch of [36, 64, 100, 144, 149, 165, 177]) expect(isValidChannel('5', ch)).toBe(true);
    for (const ch of [34, 68, 96, 148, 181]) expect(isValidChannel('5', ch)).toBe(false);
    expect(VALID_CHANNELS['6'][0]).toBe(1);
    expect(VALID_CHANNELS['6'].at(-1)).toBe(233);
    expect(VALID_CHANNELS['6']).toHaveLength(59);
    expect(isValidChannel('6', 3)).toBe(false);
    expect(VALID_WIDTHS['2.4']).toEqual([20, 40]);
    expect(VALID_WIDTHS['6']).toEqual([20, 40, 80, 160]);
  });
});

describe('radio drafts', () => {
  it('has a row per band, a missing band off', () => {
    const drafts = radioDrafts(AP.radios);
    expect(drafts.map((d) => d.band)).toEqual(['2.4', '5', '6']);
    expect(drafts[1]).toEqual({ band: '5', enabled: true, channel: '36', width: '40', power: '14' });
    expect(drafts[2]).toEqual({ band: '6', enabled: false, channel: '', width: '', power: '' });
  });

  it('checks the channel, width and power of the band', () => {
    expect(radioDraftErrors({ band: '5', enabled: true, channel: '36', width: '80', power: '20' })).toEqual({});
    expect(radioDraftErrors({ band: '5', enabled: true, channel: '', width: '', power: '' })).toEqual({});
    const bad = radioDraftErrors({ band: '2.4', enabled: true, channel: '36', width: '80', power: '40' });
    expect(Object.keys(bad).sort()).toEqual(['channel', 'power', 'width']);
    expect(radioDraftErrors({ band: '5', enabled: true, channel: '37', width: '', power: '-1' })).toHaveProperty('channel');
  });

  it('turns the rows into the full radios array, in band order', () => {
    const drafts = [
      { band: '6' as const, enabled: true, channel: '37', width: '160', power: '' },
      radioDraft('2.4', AP.radios[0]),
    ];
    expect(draftsToRadios(drafts)).toEqual([
      { band: '2.4', enabled: true, channel: 6, width_mhz: 20, power_dbm: 11 },
      { band: '5', enabled: false, channel: null, width_mhz: null, power_dbm: null },
      { band: '6', enabled: true, channel: 37, width_mhz: 160, power_dbm: null },
    ]);
  });
});

describe('Meraki readings', () => {
  it('labels what Meraki last reported for a band', () => {
    expect(observedLabel(AP, '5')).toBe('Meraki: ch 36 · 40 MHz · 14 dBm');
    expect(observedLabel(AP, '6')).toBe('Meraki: not read');
    expect(observedLabel({ ...AP, observed_at: null }, '5')).toBe('Meraki: not read');
    const off = { ...AP, observed: [{ band: '5' as const, enabled: false, channel: null, width_mhz: null, power_dbm: null }] };
    expect(observedLabel(off, '5')).toBe('Meraki: off');
  });

  it('marks a planned radio that differs from the reading', () => {
    expect(plannedDiffers(AP.radios[1], AP.observed[1])).toBe(false);
    expect(plannedDiffers(AP.radios[0], AP.observed[0])).toBe(true);
    expect(plannedDiffers(AP.radios[0], undefined)).toBe(false);
    expect(plannedDiffers(undefined, AP.observed[0])).toBe(true);
  });
});

describe('display', () => {
  it('describes the position source', () => {
    expect(positionSourceLabel(AP)).toBe('Meraki floor plan');
    expect(positionSourceLabel({ ...AP, x_pct: null })).toBe('Not placed');
    expect(positionSourceLabel({ ...AP, position_source: 'manual' })).toBe('Placed by hand');
  });

  it('puts name, serial, model, status, clients and the band radio in the tooltip', () => {
    expect(apTooltip(AP, '5').split('\n')).toEqual([
      'AP-Lobby-01',
      'Serial: Q2XX-AAAA-0001',
      'Model: MR46',
      'Status: Online',
      'Clients: 12',
      '5 GHz: ch 36 · 40 MHz · 14 dBm',
    ]);
    expect(apTooltip({ ...AP, locked: true, status: '' }, '6')).toContain('Status: Unknown');
    expect(apTooltip({ ...AP, locked: true }, '6')).toContain('6 GHz: not set\nPosition locked');
    for (const name_state of ['differs', 'kept'] as const) {
      const ap: ApPlacement = { ...AP, vendor_name: 'HQ-AP7', name_state };
      expect(apTooltip(ap, '5')).toContain('AP-Lobby-01\nMeraki name: HQ-AP7\nSerial');
    }
  });
});

describe('nameChange', () => {
  it('leaves an unchanged name out of the save', () => {
    expect(nameChange(null, 'AP-Lobby-01')).toEqual({});
    expect(nameChange('AP-Lobby-01', 'AP-Lobby-01')).toEqual({});
    expect(nameChange(' AP-Lobby-01 ', 'AP-Lobby-01')).toEqual({});
  });

  it('gives the trimmed new name, or why it cannot be saved', () => {
    expect(nameChange(' Lobby door ', 'AP-Lobby-01')).toEqual({ name: 'Lobby door' });
    expect(nameChange('  ', 'AP-Lobby-01')).toEqual({ error: 'The AP needs a name.' });
    expect(nameChange('x'.repeat(201), 'AP-Lobby-01')).toEqual({ error: 'At most 200 characters.' });
  });
});

describe('apCsvRows', () => {
  it('writes a header and a row per AP with planned and Meraki values per band', () => {
    const planned: ApPlacement = { ...AP, id: 8, serial: null, name: 'AP-Plan-02', x_pct: null, y_pct: null, observed: [], observed_at: null, radios: [] };
    const rows = apCsvRows([AP, planned]);
    expect(rows[0]).toHaveLength(7 + 3 * 7);
    expect(rows[0].slice(0, 9)).toEqual([
      'name',
      'serial',
      'model',
      'status',
      'x %',
      'y %',
      'position source',
      '2.4 GHz planned enabled',
      '2.4 GHz planned channel',
    ]);
    expect(rows[1].slice(0, 7)).toEqual(['AP-Lobby-01', 'Q2XX-AAAA-0001', 'MR46', 'online', 25, 50, 'vendor']);
    // 2.4 GHz planned (on, 6, 20, 11) then Meraki (1, 20, 11).
    expect(rows[1].slice(7, 14)).toEqual([true, 6, 20, 11, 1, 20, 11]);
    expect(rows[2].slice(0, 7)).toEqual(['AP-Plan-02', '', 'MR46', 'online', null, null, '']);
    expect(rows[2].slice(7)).toEqual(Array(21).fill(null));
    expect(toCsv(rows).split('\r\n')[1]).toBe(
      'AP-Lobby-01,Q2XX-AAAA-0001,MR46,online,25,50,vendor,yes,6,20,11,1,20,11,yes,36,40,14,36,40,14,,,,,,,',
    );
  });
});
