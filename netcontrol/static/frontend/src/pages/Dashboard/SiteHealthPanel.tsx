/**
 * The Dashboard's health by site and by device type: for the polled devices
 * the caller reads, each one's share healthy now, its trend over the selected
 * time range and its flagged devices (`GET /api/monitoring/health-rollup`,
 * `netcontrol/health_history.py`). One response carries the counts and the
 * devices behind them, so a count and the list it opens cannot disagree.
 */
import { useState } from 'react';

import { type HealthBucket, type HealthRollupBy, useHealthRollup } from '@/api/dashboard';
import { FlaggedHostItem } from '@/components/FlaggedHostItem';
import { Modal } from '@/components/Modal';
import { deviceTypeName } from '@/lib/deviceTypes';
import { countLabel } from '@/lib/formatCount';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { useTimeRange } from '@/lib/timeRange-context';
import { HEALTH_RANGES, clampPreset, describePreset, toHours } from '@/lib/timeRangeMap';

import { PANEL_BODY_STYLE } from './helpers';
import { PanelEmpty, PanelError } from './PanelStates';

const TREND_WIDTH = 160;
const TREND_HEIGHT = 28;

/** The trend as a small line, 0% at the bottom; stretches with no history are left off. */
function TrendLine({ points, label }: { points: HealthBucket['points']; label: string }) {
  const step = TREND_WIDTH / Math.max(points.length - 1, 1);
  const known = points.flatMap((p, i) => (p.score == null ? [] : [{ x: i * step, score: p.score }]));
  if (known.length === 0) return <span className="text-muted">No history</span>;
  const y = (score: number) => 2 + (TREND_HEIGHT - 4) * (1 - score / 100);
  // A single known stretch is drawn as a short level line, not as nothing.
  const drawn = known.length === 1 ? [{ ...known[0], x: known[0].x - step }, known[0]] : known;
  const title = `${label}: ${known[0].score}% healthy at the start, ${known[known.length - 1].score}% at the end`;
  return (
    <svg role="img" aria-label={title} width={TREND_WIDTH} height={TREND_HEIGHT}>
      <title>{title}</title>
      <polyline
        fill="none"
        stroke="var(--success)"
        strokeWidth={1.5}
        points={drawn.map((p) => `${p.x.toFixed(1)},${y(p.score).toFixed(1)}`).join(' ')}
      />
    </svg>
  );
}

function healthyNow(bucket: HealthBucket): string {
  const known = bucket.hosts - (bucket.current.unknown ?? 0);
  if (known <= 0) return '-';
  return `${Math.round((1000 * (bucket.current.ok ?? 0)) / known) / 10}% (${bucket.current.ok ?? 0} of ${known})`;
}

export function BucketFlaggedList({ bucket }: { bucket: HealthBucket }) {
  if (bucket.flagged.length === 0) return <p className="text-muted">No flagged devices now.</p>;
  return (
    <>
      <p className="text-muted">
        {countLabel(bucket.flagged.length, 'flagged device', 'flagged devices')} of{' '}
        {countLabel(bucket.hosts, 'polled device', 'polled devices')}.
      </p>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {bucket.flagged.map((host) => (
          <FlaggedHostItem
            key={host.host_id}
            hostId={host.host_id}
            hostname={host.hostname}
            address={host.ip_address}
            state={host.state}
            reason={host.reason}
          />
        ))}
      </ul>
    </>
  );
}

interface PanelText {
  title: string;
  column: string;
  /** For the loading error: "site health". */
  what: string;
  empty: string;
  name: (bucket: HealthBucket) => string;
  /** How a count's button names the bucket. */
  preposition: string;
}

const PANELS: Record<HealthRollupBy, PanelText> = {
  site: {
    title: 'Site Health',
    column: 'Site',
    what: 'site health',
    empty: 'Sites are listed once their devices have been polled.',
    name: (bucket) => bucket.name,
    preposition: 'at',
  },
  device_type: {
    title: 'Device Type Health',
    column: 'Device type',
    what: 'device type health',
    empty: 'Device types are listed once their devices have been polled.',
    name: (bucket) => deviceTypeName(bucket.name),
    preposition: 'of type',
  },
};

export function HealthRollupPanel({ by }: { by: HealthRollupBy }) {
  const text = PANELS[by];
  const { range: globalRange } = useTimeRange();
  const range = clampPreset(globalRange, HEALTH_RANGES);
  const query = useHealthRollup(by, toHours(range));
  // undefined: closed; null is the "No site" bucket.
  const [openId, setOpenId] = useState<HealthBucket['id'] | undefined>(undefined);
  const buckets = query.data?.buckets ?? [];
  const open = openId === undefined ? undefined : buckets.find((b) => b.id === openId);

  return (
    <section className="glass-card card dashboard-overview-card" aria-label={text.title}>
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">{text.title}</h3>
        <ClampedRangeHint requested={globalRange} shown={range} />
      </div>

      {query.isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : query.error && !query.data ? (
        <PanelError what={text.what} query={query} />
      ) : buckets.length === 0 ? (
        <PanelEmpty message="No polled devices" description={text.empty} />
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>{text.column}</th>
                <th>Healthy now</th>
                <th>Healthy in {describePreset(range)}</th>
                <th>Flagged devices</th>
              </tr>
            </thead>
            <tbody>
              {buckets.map((bucket) => (
                <tr key={bucket.id ?? 'none'}>
                  <td>{text.name(bucket)}</td>
                  <td>{healthyNow(bucket)}</td>
                  <td>
                    <TrendLine points={bucket.points} label={text.name(bucket)} />
                  </td>
                  <td>
                    {bucket.flagged.length > 0 ? (
                      <button
                        type="button"
                        className="btn btn-sm btn-secondary"
                        aria-label={`Show ${countLabel(bucket.flagged.length, 'flagged device', 'flagged devices')} ${text.preposition} ${text.name(bucket)}`}
                        onClick={() => setOpenId(bucket.id)}
                      >
                        {bucket.flagged.length}
                      </button>
                    ) : (
                      0
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {open && (
        <Modal isOpen title={`Flagged devices: ${text.name(open)}`} size="medium" onClose={() => setOpenId(undefined)}>
          <BucketFlaggedList bucket={open} />
        </Modal>
      )}
    </section>
  );
}
