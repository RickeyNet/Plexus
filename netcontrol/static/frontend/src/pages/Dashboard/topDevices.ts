import type { DeviceHealth, TopInterfaceErrors } from '@/api/dashboard';

import { deviceName } from './availability';
import { type HealthStatus, USAGE_THRESHOLDS } from './helpers';

// What the Top 5 panels list: the devices with the highest CPU and memory
// from the dashboard's own device list (the latest poll of every polled
// host), and the label of an interface with the most errors. Pure, so it is
// unit tested (topDevices.test.ts).

/** Rows each Top 5 panel lists. */
export const TOP_ROWS = 5;

export type UsageMetric = keyof typeof USAGE_THRESHOLDS;

export const USAGE_LABELS: Record<UsageMetric, string> = {
  cpu: 'CPU',
  memory: 'Memory',
};

export type UsageStatus = Extract<HealthStatus, 'healthy' | 'warning' | 'critical'>;

export interface UsageRow {
  device: DeviceHealth;
  name: string;
  /** Percent, as polled. */
  value: number;
  status: UsageStatus;
}

function usageValue(d: DeviceHealth, metric: UsageMetric): number | null | undefined {
  return metric === 'cpu' ? d.cpu_percent : d.memory_percent;
}

/** How a metric's value rates against its warning and critical levels. */
export function usageStatus(metric: UsageMetric, value: number): UsageStatus {
  const { warning, critical } = USAGE_THRESHOLDS[metric];
  if (value >= critical) return 'critical';
  if (value >= warning) return 'warning';
  return 'healthy';
}

/**
 * The devices with the highest value of `metric`: only devices whose last
 * poll read it, highest first, ties by name, at most `limit`.
 */
export function topDevicesBy(devices: readonly DeviceHealth[], metric: UsageMetric, limit: number = TOP_ROWS): UsageRow[] {
  const rows: UsageRow[] = [];
  for (const device of devices) {
    const value = usageValue(device, metric);
    if (value == null || !Number.isFinite(value)) continue;
    rows.push({ device, name: deviceName(device), value, status: usageStatus(metric, value) });
  }
  return rows.sort((a, b) => b.value - a.value || a.name.localeCompare(b.name)).slice(0, limit);
}

/**
 * Some device's last poll read CPU or memory: the CPU and memory Top 5
 * panels have something to list. Ping-only devices never do.
 */
export function hasUsageData(devices: readonly DeviceHealth[]): boolean {
  return devices.some((d) => d.cpu_percent != null || d.memory_percent != null);
}

/** "87%", "4.5%": whole percent from 10 up, one decimal below. */
export function formatUsagePct(value: number): string {
  return `${value >= 10 ? Math.round(value) : Math.round(value * 10) / 10}%`;
}

/** An interface of the errors panel: "Gi0/1", else "ifIndex 7". */
export function interfaceLabel(row: Pick<TopInterfaceErrors, 'if_name' | 'if_index'>): string {
  return row.if_name || (row.if_index != null ? `ifIndex ${row.if_index}` : 'Unknown interface');
}

/** Errors per second, with up to three significant digits: "12.4/s", "0.05/s", "<0.001/s". */
export function formatErrorRate(perSec: number): string {
  if (perSec > 0 && perSec < 0.001) return '<0.001/s';
  return `${Number(perSec.toPrecision(3))}/s`;
}
