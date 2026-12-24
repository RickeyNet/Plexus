import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import type { SoftwareAdvisory, SoftwareAlert } from '@/api/software';
import { formatBackendDateTime } from '@/lib/datetime';

import { BugIdLinks, CveLinks } from './EntryIds';
import {
  isFieldNotice,
  isFirmwareFinding,
  isUnconfirmedMatch,
  knownExploitedTitle,
  severityLabel,
  severitySourceLabel,
  sourceLabel,
  unconfirmedTitle,
} from './helpers';

/**
 * The markers and the row of one software alert, shared by the Software
 * Alerts card, the Advisories card and a device's advisories dialog.
 */

/** "Known exploited" when a CVE of the advisory is in the CISA KEV catalogue, its dates in the tooltip. */
export function KnownExploitedBadge({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  const title = knownExploitedTitle(item);
  if (!title) return null;
  return (
    <Badge tone="danger" size="sm" title={title} style={{ marginRight: '0.4rem' }}>
      Known exploited
    </Badge>
  );
}

/** "Unconfirmed" on a Meraki advisory that states no version; "Firmware" on a firmware-status finding. */
export function MerakiBadges({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  return (
    <>
      {isUnconfirmedMatch(item) && (
        <Badge tone="warning" size="sm" title={unconfirmedTitle(item)} style={{ marginRight: '0.4rem' }}>
          Unconfirmed
        </Badge>
      )}
      {isFirmwareFinding(item) && (
        <Badge tone="info" size="sm" title="Firmware status read from the Meraki Dashboard" style={{ marginRight: '0.4rem' }}>
          Firmware
        </Badge>
      )}
    </>
  );
}

/** Marks a field notice's row; security advisories carry no marker. */
export function FieldNoticeBadge({ item }: { item: SoftwareAdvisory | SoftwareAlert }) {
  if (!isFieldNotice(item)) return null;
  return (
    <Badge tone="info" size="sm" title="Cisco field notice" style={{ marginRight: '0.4rem' }}>
      Field notice
    </Badge>
  );
}

interface SoftwareAlertItemProps {
  alert: SoftwareAlert;
  /** The page's search, '' for none: a matching CVE or bug ID is never folded away. */
  search?: string;
  /** False where the device is already named (its own dialog): the line keeps the source and fixed versions. */
  showDevice?: boolean;
  canWrite: boolean;
  /** This alert's Acknowledge is running. */
  busy: boolean;
  onAcknowledge: (alert: SoftwareAlert) => void;
}

/** One open alert: severity, markers, advisory link, title, device, IDs, and Acknowledge for a writer. */
export function SoftwareAlertItem({
  alert: a,
  search = '',
  showDevice = true,
  canWrite,
  busy,
  onAcknowledge,
}: SoftwareAlertItemProps) {
  const details = [
    showDevice ? a.site : '',
    a.advisory_source ? sourceLabel(a.advisory_source) : '',
    a.fixed_versions.length > 0 ? `fixed in ${a.fixed_versions.slice(0, 3).join(', ')}` : '',
  ].filter(Boolean);
  return (
    <div style={{ padding: '0.7rem 0', borderBottom: '1px solid var(--border)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.75rem', alignItems: 'flex-start' }}>
        <div>
          <SeverityBadge severity={a.severity} title={severitySourceLabel(a.severity_source)} style={{ marginRight: '0.4rem' }}>
            {severityLabel(a.severity)}
            {a.cvss != null ? ` ${a.cvss}` : ''}
          </SeverityBadge>
          <FieldNoticeBadge item={a} />
          <MerakiBadges item={a} />
          <KnownExploitedBadge item={a} />
          {a.url ? (
            <a href={a.url} target="_blank" rel="noreferrer">
              {a.advisory_id}
            </a>
          ) : (
            <strong>{a.advisory_id}</strong>
          )}
          <div style={{ fontSize: '0.9em', marginTop: '0.2rem' }}>{a.title}</div>
          {(showDevice || details.length > 0) && (
            <div className="text-muted" style={{ fontSize: '0.85em', marginTop: '0.2rem' }}>
              {showDevice && (
                <>
                  <strong>{a.device_name ?? a.device_key}</strong>
                  {a.model ? ` (${a.model})` : ''} runs {a.version ?? '?'}
                  {details.length > 0 ? ' · ' : ''}
                </>
              )}
              {details.join(' · ')}
            </div>
          )}
          <CveLinks item={a} max={3} search={search} />
          <BugIdLinks ids={a.bug_ids} max={3} search={search} />
          {a.acknowledged && (
            <div className="text-muted" style={{ fontSize: '0.8em' }}>
              Acknowledged by {a.acknowledged_by || 'someone'} {formatBackendDateTime(a.acknowledged_at, 'Never')}
            </div>
          )}
        </div>
        {canWrite && !a.acknowledged && (
          <BusyButton className="btn btn-secondary btn-sm" busy={busy} onClick={() => onAcknowledge(a)}>
            Acknowledge
          </BusyButton>
        )}
      </div>
    </div>
  );
}
