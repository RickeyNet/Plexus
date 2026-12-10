import type { DashboardChecks } from '@/api/dashboard';
import type { Tone } from '@/lib/severity';

import { countTone } from '../Monitoring/helpers';

// The Dashboard checks row (ChecksPanel): one tile per kind of check the
// caller has (GET /api/dashboard/checks), each showing how many are in
// trouble and linking to the page that lists them. Pure, so it is unit
// tested (checks.test.ts).

export type CheckKey = 'services' | 'probes' | 'path_tests' | 'sla' | 'software';

/** The page each tile opens (none of them takes a state filter). */
export const CHECK_LINKS: Record<CheckKey, string> = {
  services: '/monitoring/services',
  probes: '/monitoring/services/probes',
  path_tests: '/monitoring/services/path-tests',
  sla: '/monitoring/availability/sla',
  software: '/software',
};

export interface CheckTile {
  key: CheckKey;
  /** What `value` counts: "Services down or degraded". */
  label: string;
  /** The problem count. */
  value: number;
  /** Danger or warning while there is a problem; none for a healthy 0. */
  tone: Tone | undefined;
  /** The other counts: "10 up, 1 degraded, 1 down". */
  hint: string;
  /** The page that lists these checks. */
  link: string;
  /** Where the count goes, for screen readers and the tooltip. */
  linkLabel: string;
  /** Critical or high (software only): shown as a badge. */
  critical?: number;
}

/** "10 up, 1 degraded": the non-zero parts in the order given; `empty` when every part is 0. */
export function countsText(parts: readonly [number, string][], empty = 'none'): string {
  const shown = parts.filter(([n]) => n > 0).map(([n, word]) => `${n} ${word}`);
  return shown.length ? shown.join(', ') : empty;
}

/** Danger while `danger` > 0, else warning while `warning` > 0, else none. */
export function problemTone(danger: number, warning: number): Tone | undefined {
  return countTone(danger, 'danger') ?? countTone(warning, 'warning');
}

function tile(
  key: CheckKey,
  label: string,
  value: number,
  tone: Tone | undefined,
  hint: string,
  page: string,
): CheckTile {
  return {
    key,
    label,
    value,
    tone,
    hint,
    link: CHECK_LINKS[key],
    linkLabel: `${label}: ${value} (${hint}). Open ${page}`,
  };
}

/**
 * The tiles to show, in a fixed order: a kind of check is left out when the
 * response has no section for it (the caller lacks its feature) or there
 * are none of them (no service, probe or path test created, no host with an
 * evaluated SLA target, no tracked software).
 */
export function checkTiles(checks: DashboardChecks | undefined): CheckTile[] {
  if (!checks) return [];
  const tiles: CheckTile[] = [];
  const { services, probes, path_tests: paths, sla, software } = checks;
  if (services && services.total > 0) {
    tiles.push(
      tile(
        'services',
        'Services down or degraded',
        services.down + services.degraded,
        problemTone(services.down, services.degraded),
        countsText([
          [services.up, 'up'],
          [services.degraded, 'degraded'],
          [services.down, 'down'],
          [services.unknown, 'unknown'],
          [services.disabled, 'disabled'],
        ]),
        'Services',
      ),
    );
  }
  if (probes && probes.total > 0) {
    tiles.push(
      tile(
        'probes',
        'Probes down',
        probes.down,
        countTone(probes.down, 'danger'),
        countsText([
          [probes.up, 'up'],
          [probes.down, 'down'],
          [probes.unknown, 'unknown'],
          [probes.disabled, 'disabled'],
        ]),
        'Probes',
      ),
    );
  }
  if (paths && paths.total > 0) {
    tiles.push(
      tile(
        'path_tests',
        'Path tests failing',
        paths.unreached + paths.error,
        problemTone(paths.unreached, paths.error),
        countsText([
          [paths.reached, 'reached'],
          [paths.unreached, 'unreached'],
          [paths.error, 'error'],
          [paths.unknown, 'unknown'],
          [paths.disabled, 'disabled'],
        ]),
        'Path tests',
      ),
    );
  }
  if (sla && sla.hosts > 0) {
    tiles.push(
      tile(
        'sla',
        'Devices breaching SLA',
        sla.breach,
        problemTone(sla.breach, sla.warn),
        countsText([
          [sla.met, 'met'],
          [sla.warn, 'warning'],
          [sla.breach, 'breach'],
          [sla.no_data, 'no data'],
        ]),
        'SLA',
      ),
    );
  }
  if (software && software.tracked > 0) {
    const t = tile(
      'software',
      'Devices with open advisories',
      software.with_open,
      problemTone(software.with_critical, software.with_open),
      `of ${software.tracked} tracked`,
      'Software',
    );
    const critical = software.with_critical;
    tiles.push({
      ...t,
      critical,
      linkLabel: `${t.label}: ${t.value}, ${critical} critical or high (${t.hint}). Open Software`,
    });
  }
  return tiles;
}
