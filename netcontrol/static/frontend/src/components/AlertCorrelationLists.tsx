// What an alert correlates with (GET /api/monitoring/alerts/{id}/correlation):
// the alerts tied to it through a dead device, the deployments and the
// config drift on its host in the 30 minutes before it. Shared by the device
// page's correlation dialog and the alert detail page.

import type { AlertCorrelation } from '@/api/deployments';
import { correlatedAlerts } from '@/lib/alertCorrelation';
import { formatBackendDateTime } from '@/lib/datetime';
import { DeviceLink } from '@/components/DeviceLink';

const ROW_STYLE = { padding: '0.4rem 0', borderBottom: '1px solid var(--border)' } as const;
const SUB_STYLE = { fontSize: '0.85em', color: 'var(--text-muted)' } as const;
const HEADING_STYLE = { margin: '0 0 0.5rem' } as const;

export function AlertCorrelationLists({
  data,
  onOpenDeployment,
}: {
  data: AlertCorrelation;
  /** Opens one deployment's correlation (its "View Correlation" button). */
  onOpenDeployment: (id: number) => void;
}) {
  const { related_deployments, related_drift_events } = data;
  const linked = correlatedAlerts(data);

  return (
    <div className="stack">
      {linked && (
        <div>
          <h4 style={HEADING_STYLE}>{linked.title}</h4>
          {linked.rows.map((a) => (
            <div key={a.id} style={ROW_STYLE}>
              <div style={{ fontWeight: 600 }}>
                <DeviceLink hostId={a.host_id} name={a.hostname} /> - {a.metric}
              </div>
              <div style={SUB_STYLE}>{a.message}</div>
            </div>
          ))}
        </div>
      )}

      <div>
        <h4 style={HEADING_STYLE}>Possibly Related Deployments (30 min window)</h4>
        {related_deployments.length === 0 ? (
          <div style={{ color: 'var(--text-muted)' }}>No related deployments found.</div>
        ) : (
          related_deployments.map((dep) => (
            <div
              key={dep.id}
              style={{ ...ROW_STYLE, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
            >
              <div>
                <div style={{ fontWeight: 600 }}>{dep.name || `Deployment #${dep.id}`}</div>
                <div style={SUB_STYLE}>
                  {dep.status || ''} - {formatBackendDateTime(dep.started_at, '')}
                </div>
              </div>
              <button type="button" className="btn btn-sm btn-secondary" onClick={() => onOpenDeployment(dep.id)}>
                View Correlation
              </button>
            </div>
          ))
        )}
      </div>

      <div>
        <h4 style={HEADING_STYLE}>Related Config Drift</h4>
        {related_drift_events.length === 0 ? (
          <div style={{ color: 'var(--text-muted)' }}>No related drift events found.</div>
        ) : (
          related_drift_events.map((d, i) => (
            <div key={i} style={ROW_STYLE}>
              <div style={{ fontWeight: 600 }}>{d.hostname || `Host #${d.host_id}`} - Config Drift</div>
              <div style={SUB_STYLE}>
                +{d.diff_lines_added || 0}/-{d.diff_lines_removed || 0} lines -{' '}
                {formatBackendDateTime(d.detected_at, '')}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
