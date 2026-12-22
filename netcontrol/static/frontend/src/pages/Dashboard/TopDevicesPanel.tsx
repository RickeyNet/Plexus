import { useMemo } from 'react';

import {
  DASHBOARD_REFRESH_MS,
  type DeviceHealth,
  TOP_INTERFACE_ERROR_RANGES,
  type TopInterfaceErrors,
  useTopInterfaceErrors,
} from '@/api/dashboard';
import { Badge } from '@/components/Badge';
import { ProgressBar } from '@/components/ProgressBar';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import type { Tone } from '@/lib/severity';
import { useTimeRange } from '@/lib/timeRange-context';
import { clampPreset } from '@/lib/timeRangeMap';

import { CountLink } from './CountLink';
import { HEALTH_LABELS, PANEL_BODY_STYLE, USAGE_THRESHOLDS } from './helpers';
import { PanelEmpty, PanelError, PanelRangeEmpty } from './PanelStates';
import {
  TOP_ROWS,
  USAGE_LABELS,
  type UsageMetric,
  type UsageStatus,
  formatErrorRate,
  formatUsagePct,
  interfaceLabel,
  topDevicesBy,
} from './topDevices';
import { devicePath } from '@/lib/devicePath';

const STATUS_TONE: Record<UsageStatus, Exclude<Tone, 'neutral'>> = {
  healthy: 'primary',
  warning: 'warning',
  critical: 'danger',
};

/**
 * The Top 5 row: CPU, memory and interface errors side by side. Mount it
 * when hasUsageData(devices) (topDevices.ts) is true; `showErrors` adds the
 * interface errors card, for when some device has SNMP interface counters.
 */
export function TopFivePanels({ devices, showErrors }: { devices: DeviceHealth[]; showErrors: boolean }) {
  return (
    <div className="dashboard-top-grid">
      <TopUsagePanel devices={devices} metric="cpu" />
      <TopUsagePanel devices={devices} metric="memory" />
      {showErrors && <TopInterfaceErrorsPanel />}
    </div>
  );
}

/** The devices with the highest CPU or memory at their last poll. */
export function TopUsagePanel({ devices, metric }: { devices: DeviceHealth[]; metric: UsageMetric }) {
  const rows = useMemo(() => topDevicesBy(devices, metric, TOP_ROWS), [devices, metric]);
  const label = USAGE_LABELS[metric];

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Top {label}</h3>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          Last poll
        </span>
      </div>
      {rows.length === 0 ? (
        <PanelEmpty
          message={`No device reports ${metric === 'cpu' ? 'CPU' : 'memory'} use`}
          description="CPU and memory are read over SNMP at each poll."
        />
      ) : (
        rows.map((row) => (
          <div className="dashboard-alert-item" key={row.device.host_id ?? row.name}>
            <span className="dashboard-alert-host dashboard-top-name">
              <CountLink
                to={row.device.host_id == null ? null : devicePath(row.device.host_id)}
                label={`Open ${row.name}, ${label} ${formatUsagePct(row.value)}`}
              >
                {row.name}
              </CountLink>
            </span>
            <div className="dashboard-alert-msg">
              <ProgressBar value={row.value} tone={STATUS_TONE[row.status]} size="sm" />
            </div>
            <span className="dashboard-top-value">{formatUsagePct(row.value)}</span>
            {/* Why it is flagged: the level and the threshold the value crossed (rule 2). */}
            {row.status !== 'healthy' && (
              <Badge tone={STATUS_TONE[row.status]} solid={row.status === 'critical'} size="sm">
                {HEALTH_LABELS[row.status]} from {USAGE_THRESHOLDS[metric][row.status]}%
              </Badge>
            )}
          </div>
        ))
      )}
    </div>
  );
}

/** The interfaces with the highest average error rate in the page's time range (at most a day). */
export function TopInterfaceErrorsPanel() {
  const { range: globalRange } = useTimeRange();
  const range = clampPreset(globalRange, TOP_INTERFACE_ERROR_RANGES);
  const query = useTopInterfaceErrors({ range, limit: TOP_ROWS, refetchInterval: DASHBOARD_REFRESH_MS });
  const { data, isPending, error } = query;

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Top Interface Errors</h3>
        <ClampedRangeHint requested={globalRange} shown={range} />
      </div>
      {isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : error && !data ? (
        <PanelError what="interface errors" query={query} />
      ) : !data || data.length === 0 ? (
        <PanelRangeEmpty
          what="interface errors"
          shown={range}
          allowed={TOP_INTERFACE_ERROR_RANGES}
          hint="Errors are read from the interface counters of devices polled over SNMP."
        />
      ) : (
        data.map((row) => <InterfaceErrorRow key={`${row.host_id}:${row.if_index ?? row.if_name}`} row={row} />)
      )}
    </div>
  );
}

function InterfaceErrorRow({ row }: { row: TopInterfaceErrors }) {
  const host = row.hostname || `Host ${row.host_id}`;
  const iface = interfaceLabel(row);
  return (
    <div className="dashboard-alert-item">
      <span className="dashboard-alert-host dashboard-top-name">
        <CountLink to={devicePath(row.host_id)} label={`Open ${host}, interface ${iface}`}>
          {host}
        </CountLink>
      </span>
      <span className="dashboard-alert-msg">
        {iface}: in {formatErrorRate(row.in_errors_per_sec)}, out {formatErrorRate(row.out_errors_per_sec)}
      </span>
      <span className="dashboard-top-value" title={`Average; peak ${formatErrorRate(row.peak_errors_per_sec)}`}>
        {formatErrorRate(row.errors_per_sec)}
      </span>
    </div>
  );
}
