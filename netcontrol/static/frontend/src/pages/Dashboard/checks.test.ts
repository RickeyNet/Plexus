import { describe, expect, it } from 'vitest';

import type { DashboardChecks } from '@/api/dashboard';

import { CHECK_LINKS, checkTiles, countsText, problemTone } from './checks';

const FULL: DashboardChecks = {
  services: {
    total: 13,
    disabled: 1,
    up: 10,
    degraded: 1,
    down: 1,
    unknown: 0,
  },
  probes: { total: 6, disabled: 0, up: 5, down: 0, unknown: 1 },
  path_tests: {
    total: 3,
    disabled: 0,
    reached: 2,
    unreached: 0,
    error: 1,
    unknown: 0,
  },
  sla: {
    met: 8,
    warn: 1,
    breach: 0,
    no_data: 2,
    hosts: 11,
    evaluated_at: '2026-01-02 00:00:00',
  },
  software: { tracked: 40, with_open: 3, with_critical: 2 },
};

describe('checkTiles', () => {
  it('shows a tile per kind of check, in a fixed order, each linking to its page', () => {
    const tiles = checkTiles(FULL);
    expect(tiles.map((t) => t.key)).toEqual(['services', 'probes', 'path_tests', 'sla', 'software']);
    expect(tiles.map((t) => t.link)).toEqual([
      '/monitoring/services',
      '/monitoring/services/probes',
      '/monitoring/services/path-tests',
      '/monitoring/availability/sla',
      '/software',
    ]);
    for (const t of tiles) expect(t.link).toBe(CHECK_LINKS[t.key]);
  });

  it('counts the problems and colours them; a healthy zero is not red', () => {
    const [services, probes, paths, sla, software] = checkTiles(FULL);
    expect([services.value, services.tone]).toEqual([2, 'danger']);
    expect(services.hint).toBe('10 up, 1 degraded, 1 down, 1 disabled');
    expect([probes.value, probes.tone]).toEqual([0, undefined]);
    expect(probes.hint).toBe('5 up, 1 unknown');
    // An error (the run could not be made) is a warning; unreached is danger.
    expect([paths.value, paths.tone]).toEqual([1, 'warning']);
    // No breach: the count is 0, a host in warning still tints it.
    expect([sla.value, sla.tone, sla.hint]).toEqual([0, 'warning', '8 met, 1 warning, 2 no data']);
    expect([software.value, software.tone, software.critical, software.hint]).toEqual([
      3,
      'danger',
      2,
      'of 40 tracked',
    ]);
  });

  it('labels each link for screen readers', () => {
    const [services, , , , software] = checkTiles(FULL);
    expect(services.linkLabel).toBe(
      'Services down or degraded: 2 (10 up, 1 degraded, 1 down, 1 disabled). Open Services',
    );
    expect(software.linkLabel).toBe(
      'Devices with open advisories: 3, 2 critical or high (of 40 tracked). Open Software',
    );
  });

  it('leaves out a section the caller lacks and a kind of check with none', () => {
    expect(checkTiles(undefined)).toEqual([]);
    expect(checkTiles({})).toEqual([]);
    const empty: DashboardChecks = {
      services: {
        total: 0,
        disabled: 0,
        up: 0,
        degraded: 0,
        down: 0,
        unknown: 0,
      },
      probes: { total: 0, disabled: 0, up: 0, down: 0, unknown: 0 },
      path_tests: {
        total: 0,
        disabled: 0,
        reached: 0,
        unreached: 0,
        error: 0,
        unknown: 0,
      },
      sla: {
        met: 0,
        warn: 0,
        breach: 0,
        no_data: 0,
        hosts: 0,
        evaluated_at: null,
      },
      software: { tracked: 0, with_open: 0, with_critical: 0 },
    };
    expect(checkTiles(empty)).toEqual([]);
    expect(checkTiles({ software: FULL.software }).map((t) => t.key)).toEqual(['software']);
  });

  it('keeps a tile whose checks are all disabled', () => {
    const tiles = checkTiles({
      probes: { total: 2, disabled: 2, up: 0, down: 0, unknown: 0 },
    });
    expect(tiles).toHaveLength(1);
    expect([tiles[0].value, tiles[0].tone, tiles[0].hint]).toEqual([0, undefined, '2 disabled']);
  });
});

describe('countsText / problemTone', () => {
  it('lists the non-zero parts, or the empty text', () => {
    expect(
      countsText([
        [1, 'up'],
        [0, 'down'],
        [2, 'unknown'],
      ]),
    ).toBe('1 up, 2 unknown');
    expect(countsText([[0, 'up']])).toBe('none');
  });

  it('prefers danger over warning and is none at zero', () => {
    expect(problemTone(1, 1)).toBe('danger');
    expect(problemTone(0, 1)).toBe('warning');
    expect(problemTone(0, 0)).toBeUndefined();
  });
});
