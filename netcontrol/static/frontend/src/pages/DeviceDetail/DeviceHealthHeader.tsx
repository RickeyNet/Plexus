import { Link } from 'react-router';

import { useHostHealth } from '@/api/deviceDetail';
import { isNotAvailable } from '@/api/client';
import { Badge, SeverityBadge } from '@/components/Badge';
import { countLabel } from '@/lib/formatCount';
import { healthState, healthWindows, reasonLine, reasonLink } from '@/lib/healthReason';
import { ALERT_SOURCES, hostAlertsLink } from '@/pages/Monitoring/helpers';
import { WhatToCheck } from '@/pages/Monitoring/WhatToCheck';

const MUTED = { color: 'var(--text-muted)', fontSize: '0.82rem' } as const;

/**
 * Above the device page's tabs, on every tab: the device's state and every
 * open reason it is flagged (`GET /api/monitoring/hosts/{id}/health`), each
 * one line and a link to what is behind it, the suppression or maintenance
 * window in force, "Nothing open" when clean. Each reason opens what to
 * check next (`WhatToCheck`, the server's catalog). The lines are
 * `lib/healthReason.ts`'s.
 */
export function DeviceHealthHeader({ hostId }: { hostId: number }) {
  const health = useHostHealth(hostId);
  if (health.isLoading) {
    return (
      <section className="card card-sm" aria-label="Device health">
        <div className="card-body" style={MUTED}>
          Reading the device's health...
        </div>
      </section>
    );
  }
  if (health.isError || !health.data) {
    const denied = isNotAvailable(health.error);
    return (
      <section className="card card-sm" aria-label="Device health">
        <div className="card-body" style={MUTED}>
          {denied
            ? 'Health not available: this device is not in your groups or monitoring is not open to you.'
            : 'The health of this device could not be read. Reload the page to try again.'}
        </div>
      </section>
    );
  }
  const data = health.data;
  const state = healthState(data.state);
  const windows = healthWindows(data);
  const open = data.alerts_open + data.alerts_acked;
  return (
    <section className="card card-sm" aria-label="Device health">
      <div className="card-body stack stack-sm">
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
          <span style={MUTED}>Health</span>
          <Badge tone={state.tone} solid={data.state === 'down' || data.state === 'critical'}>
            {state.label}
          </Badge>
          {data.reasons.length === 0 && <span>Nothing open</span>}
          {open > 0 && (
            <Link to={hostAlertsLink(hostId)} style={{ fontSize: '0.82rem' }}>
              {countLabel(open, 'open alert', 'open alerts')}
              {data.alerts_acked > 0 ? ` (${data.alerts_acked} acknowledged)` : ''}
            </Link>
          )}
        </div>
        {data.reasons.length > 0 && (
          <ul className="stack stack-sm" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {data.reasons.map((reason, i) => {
              const link = reasonLink(reason, hostId);
              return (
                <li
                  key={`${reason.kind}-${reason.alert_id ?? ''}-${reason.subject?.type ?? ''}-${reason.subject?.id ?? reason.subject?.name ?? i}`}
                  style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'baseline', flexWrap: 'wrap', minWidth: 0 }}
                >
                  <SeverityBadge severity={reason.severity} size="sm" />
                  {link && <Link to={link.to}>{link.label}</Link>}
                  <span style={{ overflowWrap: 'anywhere', minWidth: 0 }}>
                    {reasonLine(reason, { sources: ALERT_SOURCES })}
                  </span>
                  <WhatToCheck guidance={reason.guidance} hostId={hostId} compact />
                </li>
              );
            })}
          </ul>
        )}
        {windows.map((line) => (
          <div key={line} style={MUTED}>
            {line}
          </div>
        ))}
      </div>
    </section>
  );
}
