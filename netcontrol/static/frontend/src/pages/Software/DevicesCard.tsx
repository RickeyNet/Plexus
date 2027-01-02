import { SeverityBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { LoadingState } from '@/components/LoadingState';
import type { SoftwareAdvisoryCoverage, SoftwareDevice } from '@/api/software';
import { formatBackendDateTime } from '@/lib/datetime';

import { UncheckedPlatformNotice } from './AdvisoryCoverage';
import { HardwareEoxBadge } from './HardwareEox';
import { SoftwareEolChip } from './SoftwareEol';
import { uncheckedPlatforms } from './coverage';
import { deviceAlertSummary, sourceLabel } from './helpers';

interface DevicesCardProps {
  devices: SoftwareDevice[];
  loading: boolean;
  filtered: boolean;
  onHistory: (device: SoftwareDevice) => void;
  /** Opens the device's advisories and field notices. */
  onAdvisories: (device: SoftwareDevice) => void;
  /** The overview's advisory coverage; absent from an older server, which shows no notice. */
  coverage?: SoftwareAdvisoryCoverage[];
  /** Admins get Open settings on a notice. */
  isAdmin?: boolean;
  onOpenSettings?: () => void;
}

function DeviceAlertsButton({
  device,
  onAdvisories,
}: {
  device: SoftwareDevice;
  onAdvisories: DevicesCardProps['onAdvisories'];
}) {
  const { parts, label } = deviceAlertSummary(device);
  return (
    <button
      type="button"
      className="btn-link software-device-alerts"
      aria-label={label}
      title={label}
      onClick={() => onAdvisories(device)}
    >
      {parts.length ? (
        parts.map(({ severity, text }, index) => (
          <span key={severity}>
            <SeverityBadge severity={severity}>{text}</SeverityBadge>
            {index < parts.length - 1 && ', '}
          </span>
        ))
      ) : (
        <span className="text-muted">-</span>
      )}
    </button>
  );
}

/** The tracked devices: a row's name and Alerts cell open its advisories, History its versions. */
export function DevicesCard({
  devices,
  loading,
  filtered,
  onHistory,
  onAdvisories,
  coverage,
  isAdmin = false,
  onOpenSettings,
}: DevicesCardProps) {
  const unchecked = uncheckedPlatforms(coverage, devices);
  return (
    <div className="card">
      <div style={{ marginBottom: '0.75rem' }}>
        <h3 style={{ margin: 0 }}>Devices</h3>
        <div className="text-muted" style={{ fontSize: '0.88em', marginTop: '0.2rem' }}>
          {devices.length} device{devices.length === 1 ? '' : 's'}
          {filtered ? ' matching the filter' : ''}
        </div>
      </div>
      {!loading &&
        unchecked.map(({ entry, devices: count }) => (
          <UncheckedPlatformNotice
            key={`${entry.platform}:${entry.version ?? ''}`}
            entry={entry}
            devices={count}
            isAdmin={isAdmin}
            onOpenSettings={onOpenSettings}
          />
        ))}
      {loading ? (
        <LoadingState text="Loading devices…" />
      ) : devices.length === 0 ? (
        <div className="empty-state">
          <p>
            {filtered
              ? 'No device matches the filter.'
              : 'No software versions yet. Poll your inventory or collect a source that reports versions, such as Meraki, Cato, Cisco FMC or F5 BIG-IP, then Refresh.'}
          </p>
        </div>
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Device</th>
              <th>Source</th>
              <th>Platform</th>
              <th>Model</th>
              <th>Version</th>
              <th>Alerts</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {devices.map((d) => (
              <tr key={d.device_key}>
                <td>
                  <button
                    type="button"
                    className="btn-link"
                    style={{ fontWeight: 600, textAlign: 'left' }}
                    title="Show this device's advisories and field notices"
                    onClick={() => onAdvisories(d)}
                  >
                    {d.name}
                  </button>
                  <div className="text-muted" style={{ fontSize: '0.82em' }}>
                    {[d.site, d.org_name, d.serial].filter(Boolean).join(' · ')}
                  </div>
                </td>
                <td>{sourceLabel(d.source)}</td>
                <td>{d.platform_label ?? d.platform}</td>
                <td>
                  {d.model || <span className="text-muted">-</span>}
                  <HardwareEoxBadge device={d} block />
                </td>
                <td>
                  <span style={{ fontWeight: 600 }}>{d.version}</span>
                  {d.behind_newest && (
                    <span
                      className="badge badge-warning"
                      style={{ fontSize: '0.7em', marginLeft: '0.4rem' }}
                      title="A newer version of this platform is running elsewhere in the fleet"
                    >
                      behind
                    </span>
                  )}
                  {d.update_available && (
                    <span
                      className="badge badge-warning"
                      style={{ fontSize: '0.7em', marginLeft: '0.4rem' }}
                      title="The application reports this release as available"
                    >
                      update {d.update_available}
                    </span>
                  )}
                  {d.changed_at && (
                    <div className="text-muted" style={{ fontSize: '0.8em' }} title={formatBackendDateTime(d.changed_at, 'Never')}>
                      was {d.previous_version || '?'}
                    </div>
                  )}
                  {d.lifecycle && d.lifecycle.status !== 'unknown' && (
                    <div style={{ marginTop: '0.2rem' }}>
                      <SoftwareEolChip status={d.lifecycle} />
                    </div>
                  )}
                </td>
                <td>
                  <DeviceAlertsButton device={d} onAdvisories={onAdvisories} />
                </td>
                <td style={{ textAlign: 'right' }}>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => onHistory(d)}>
                    History
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}
