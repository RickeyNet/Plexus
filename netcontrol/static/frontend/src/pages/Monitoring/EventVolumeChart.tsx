import { useMemo } from 'react';

import type { EventVolume } from '@/api/monitoring';
import { BarChart, TimeSeriesChart } from '@/lib/echart';

import { volumeSenderLabel, volumeSeries } from './events';

// Monitoring -> Events: how many of the matching events came in per hour or
// day, one line per severity group, and the senders that sent the most.
export function EventVolumeChart({ volume }: { volume: EventVolume | undefined }) {
  const series = useMemo(() => volumeSeries(volume), [volume]);
  const categories = useMemo(() => (volume?.senders ?? []).map(volumeSenderLabel), [volume]);
  const counts = useMemo(() => (volume?.senders ?? []).map((s) => s.count), [volume]);
  if (!volume || !series.length) return null;
  return (
    <div className="chart-grid-2col">
      <div>
        <h4 className="section-title">Events per {volume.bucket} by severity</h4>
        <TimeSeriesChart series={series} downloadName={`Events per ${volume.bucket} by severity`} height={220} />
      </div>
      <div>
        <h4 className="section-title">Top senders</h4>
        <BarChart categories={categories} values={counts} horizontal height={220} />
      </div>
    </div>
  );
}
