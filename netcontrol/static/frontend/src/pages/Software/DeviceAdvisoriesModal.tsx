import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import {
  type SoftwareAdvisoryCoverage,
  type SoftwareAlert,
  type SoftwareDevice,
  useSoftwareDeviceAlerts,
} from '@/api/software';

import { DeviceCoverageLine } from './AdvisoryCoverage';
import { SoftwareAlertItem } from './AlertParts';
import { HardwareEoxBadge } from './HardwareEox';
import { SoftwareEolChip } from './SoftwareEol';
import { coverageFor } from './coverage';
import { isFirmwareFinding, sourceLabel } from './helpers';

interface Props {
  device: SoftwareDevice;
  /** The user has Modify on Software: shows Acknowledge. */
  canWrite: boolean;
  onAcknowledge: (alert: SoftwareAlert) => void;
  isAcknowledging: (alertId: number) => boolean;
  onClose: () => void;
  /** The overview's advisory coverage; absent from an older server, which shows no coverage line. */
  coverage?: SoftwareAdvisoryCoverage[];
  /** Admins get Open settings when nothing checks the platform. */
  isAdmin?: boolean;
  onOpenSettings?: () => void;
}

/**
 * Every advisory, field notice and firmware status finding one tracked
 * device has an open alert for, with the device's version and lifecycle.
 */
export function DeviceAdvisoriesModal({
  device,
  canWrite,
  onAcknowledge,
  isAcknowledging,
  onClose,
  coverage,
  isAdmin = false,
  onOpenSettings,
}: Props) {
  const covered = coverageFor(coverage, device.platform, device.version);
  const query = useSoftwareDeviceAlerts(device.device_key);
  const alerts = query.data?.alerts ?? [];
  const firmware = alerts.filter((a) => isFirmwareFinding(a));
  const advisories = alerts.filter((a) => !isFirmwareFinding(a));
  const unacknowledged = alerts.filter((a) => !a.acknowledged).length;

  const section = (title: string, rows: SoftwareAlert[]) =>
    rows.length > 0 && (
      <section aria-label={title} style={{ marginTop: '0.75rem' }}>
        <h4 style={{ margin: 0 }}>
          {title} ({rows.length})
        </h4>
        {rows.map((a) => (
          <SoftwareAlertItem
            key={a.id}
            alert={a}
            showDevice={false}
            canWrite={canWrite}
            busy={isAcknowledging(a.id)}
            onAcknowledge={onAcknowledge}
          />
        ))}
      </section>
    );

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="medium"
      title={`${device.name} - advisories`}
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      <div className="text-muted" style={{ fontSize: '0.9em', marginBottom: '0.75rem' }}>
        {device.platform_label ?? device.platform} · {device.model || 'unknown model'} ·{' '}
        {sourceLabel(device.source)}
        {device.site ? ` · ${device.site}` : ''}
        {device.serial ? ` · ${device.serial}` : ''}
      </div>
      {covered && <DeviceCoverageLine entry={covered} isAdmin={isAdmin} onOpenSettings={onOpenSettings} />}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', alignItems: 'center', marginBottom: '0.75rem' }}>
        <span>
          Running <strong>{device.version}</strong>
        </span>
        {device.lifecycle && device.lifecycle.status !== 'unknown' && <SoftwareEolChip status={device.lifecycle} />}
        <HardwareEoxBadge device={device} dates />
      </div>
      {query.isError && !query.data ? (
        <QueryError what="this device's advisories" query={query} />
      ) : query.isPending ? (
        <LoadingState text="Loading advisories…" />
      ) : alerts.length === 0 ? (
        <EmptyState
          compact
          message="No open alerts"
          description={
            covered?.reason
              ? `No open alert, but nothing checks this platform for advisories: this does not mean version ${device.version} has no vulnerabilities.`
              : `No enabled advisory or field notice names version ${device.version} of this device.`
          }
        />
      ) : (
        <>
          <div className="text-muted" style={{ fontSize: '0.9em' }}>
            {alerts.length} open alert{alerts.length === 1 ? '' : 's'}, {unacknowledged} unacknowledged
          </div>
          {section('Advisories and field notices', advisories)}
          {section('Firmware status', firmware)}
        </>
      )}
    </Modal>
  );
}
