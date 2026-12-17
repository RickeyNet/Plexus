import { useHostHealthHistory } from '@/api/deviceDetail';
import { isNotAvailable } from '@/api/client';
import { formatBackendDateTime } from '@/lib/datetime';
import { healthState, reasonLine } from '@/lib/healthReason';
import { toneColor } from '@/lib/severity';
import { HEALTH_RANGES, clampPreset, toHours } from '@/lib/timeRangeMap';
import type { TimeRange } from '@/lib/timeRange-context';

import { healthSegments, NO_HISTORY, NOT_TRACKED, windowLabel, type HealthSegment } from './healthLine';

const MUTED = { color: 'var(--text-muted)', fontSize: '0.82rem' } as const;
const LEGEND_STATES = ['ok', 'warning', 'critical', 'unreachable', 'down'] as const;

function segmentColor(state: string): string {
  if (state === NO_HISTORY || state === NOT_TRACKED) return 'var(--border)';
  return toneColor(healthState(state).tone);
}

function segmentLabel(state: string): string {
  if (state === NO_HISTORY) return 'No history';
  if (state === NOT_TRACKED) return 'Not tracked';
  return healthState(state).label;
}

function segmentTitle(segment: HealthSegment): string {
  const when = `${formatBackendDateTime(new Date(segment.fromMs))} to ${formatBackendDateTime(new Date(segment.toMs))}`;
  const why = segment.reason ? `: ${reasonLine(segment.reason)}` : '';
  return `${segmentLabel(segment.state)}, ${when}${why}`;
}

/**
 * The device Overview's health line: the device's stored health state over
 * the chosen range as one bar, each stretch coloured by its state with the
 * top reason it began with on hover (`GET /api/monitoring/hosts/{id}/health-history`).
 * The state a stretch opens the window with is the one carried in from before
 * it; "No history" is time before the first stored change, and "Not tracked"
 * time after the device left polling.
 */
export function HealthLineCard({ hostId, range }: { hostId: number; range: TimeRange }) {
  const hours = toHours(clampPreset(range, HEALTH_RANGES));
  const history = useHostHealthHistory(hostId, hours);
  const title = `Health over the last ${windowLabel(hours)}`;
  if (history.isLoading) {
    return (
      <section className="card card-sm" aria-label={title}>
        <div className="card-body" style={MUTED}>
          Reading the health history...
        </div>
      </section>
    );
  }
  if (history.isError || !history.data) {
    return (
      <section className="card card-sm" aria-label={title}>
        <div className="card-body" style={MUTED}>
          {isNotAvailable(history.error)
            ? 'Health history not available: this device is not in your groups or monitoring is not open to you.'
            : 'The health history of this device could not be read. Reload the page to try again.'}
        </div>
      </section>
    );
  }
  const segments = healthSegments(history.data);
  const empty = segments.length === 1 && segments[0].state === NO_HISTORY;
  return (
    <section className="card card-sm" aria-label={title}>
      <div className="card-body stack stack-sm">
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
          <strong>{title}</strong>
          <span style={MUTED}>{history.data.changes.length} change{history.data.changes.length === 1 ? '' : 's'} in this range</span>
        </div>
        <div
          role="img"
          aria-label={segments.map((s) => `${segmentLabel(s.state)} ${Math.round(s.fraction * 100)}%`).join(', ')}
          style={{ display: 'flex', height: 18, borderRadius: 'var(--radius-sm, 4px)', overflow: 'hidden' }}
        >
          {segments.map((s) => (
            <div
              key={`${s.fromMs}-${s.state}`}
              title={segmentTitle(s)}
              style={{ flex: `${s.fraction} 0 0`, minWidth: 2, background: segmentColor(s.state) }}
            />
          ))}
        </div>
        <div style={{ display: 'flex', gap: 'var(--space-3)', flexWrap: 'wrap', ...MUTED }}>
          {LEGEND_STATES.map((state) => (
            <span key={state} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 10, height: 10, background: segmentColor(state), display: 'inline-block' }} />
              {segmentLabel(state)}
            </span>
          ))}
        </div>
        {empty && (
          <div style={MUTED}>
            No health change is stored for this device yet. A change is stored at the next poll after it happens.
          </div>
        )}
      </div>
    </section>
  );
}
