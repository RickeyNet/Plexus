import { Link } from 'react-router';

import { Badge, SeverityBadge } from '@/components/Badge';

import { alertBadgeLabel, type NodeMonitoringMark } from './monitoringOverlay';

interface Props {
  mark: NodeMonitoringMark;
}

const REACH_BADGE: Record<NodeMonitoringMark['reach'], { label: string; tone: 'danger' | 'warning' | 'neutral' } | null> = {
  up: null,
  down: { label: 'Down', tone: 'danger' },
  unreachable: { label: 'Unreachable', tone: 'neutral' },
  degraded: { label: 'Degraded', tone: 'warning' },
};

/**
 * A device's monitoring state at the top of its details pane while the
 * status overlay is on: its state, open alerts and mutes as badges, one line
 * per fact, a link to the device page (or the integration device's entity
 * view), which says why it is flagged, and a link to its alerts.
 */
export function MonitoringSummary({ mark }: Props) {
  const reach = REACH_BADGE[mark.reach];
  return (
    <div style={{ marginBottom: 'var(--space-2)' }}>
      <div className="card-inset stack-sm" role="group" aria-label="Monitoring state">
        <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
          {reach && (
            <Badge tone={reach.tone} solid={mark.reach === 'down'}>
              {reach.label}
            </Badge>
          )}
          {mark.badge && (
            <SeverityBadge severity={mark.badge.severity}>
              {alertBadgeLabel(mark.badge)} {mark.badge.acknowledged ? 'acknowledged' : 'open'}
            </SeverityBadge>
          )}
          {mark.muted && <Badge tone="neutral">Muted</Badge>}
        </div>
        {mark.lines.map((line) => (
          <div key={line}>{line}</div>
        ))}
        <Link to={mark.detailHref}>{mark.detailLabel}</Link>
        {mark.alertsHref && <Link to={mark.alertsHref}>{mark.alertsLabel}</Link>}
      </div>
    </div>
  );
}
