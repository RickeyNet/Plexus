import type { DeviceHealth } from '@/api/dashboard';
import { reasonLine } from '@/lib/healthReason';

import { USAGE_THRESHOLDS, classifyDeviceHealth, problemDownInterfaces } from './helpers';

// Why a Dashboard device row is listed (monitoring-ux rule 2), one plain
// line: the server's top reason (`health.top_reason`, written by
// lib/healthReason.ts), else what the last poll measured against the
// Dashboard's thresholds. Pure, so it is unit tested (deviceReason.test.ts).

/** "CPU 97% (critical from 90%)" and the like, for what the last poll measured over a threshold. */
function measuredWhy(d: DeviceHealth): string {
  const parts: string[] = [];
  const over = (label: string, value: number | null | undefined, limits: { warning: number; critical: number }) => {
    if (value == null || value < limits.warning) return;
    const level = value >= limits.critical ? 'critical' : 'warning';
    parts.push(`${label} ${Math.round(value)}% (${level} from ${limits[level]}%)`);
  };
  over('CPU', d.cpu_percent, USAGE_THRESHOLDS.cpu);
  over('Memory', d.memory_percent, USAGE_THRESHOLDS.memory);
  over('Packet loss', d.packet_loss_pct, { warning: 10, critical: 50 });
  const down = problemDownInterfaces(d);
  if (down > 0) parts.push(`${down} ${down === 1 ? 'interface' : 'interfaces'} down`);
  return parts.join(', ');
}

/**
 * Why a device is not simply healthy, one line; "" when nothing is wrong.
 * The server's top reason comes first; a failed poll with no reason yet says
 * so, and a device over a threshold names the value and the threshold.
 */
export function deviceWhy(d: DeviceHealth, now: number = Date.now()): string {
  const top = d.health?.top_reason;
  if (top) return reasonLine(top, { now });
  const status = classifyDeviceHealth(d);
  if (status === 'down') return 'Last poll failed';
  if (status !== 'critical' && status !== 'warning') return '';
  return measuredWhy(d);
}
