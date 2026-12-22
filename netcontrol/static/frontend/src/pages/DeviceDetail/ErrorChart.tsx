import { TimeSeriesChart, TimeSeries } from '@/lib/echart';
import { useInterfaceErrorDetail, type InterfaceErrorDetailSeriesPoint } from '@/api/deviceDetail';
import { useDeviceName } from './useDeviceName';

const ERROR_LABELS: Record<string, string> = {
  if_in_errors_rate: 'In Errors/s',
  if_out_errors_rate: 'Out Errors/s',
  if_in_discards_rate: 'In Discards/s',
  if_out_discards_rate: 'Out Discards/s',
  if_in_crc_errors_rate: 'CRC Errors/s',
};

const PACKET_LABELS: Record<string, string> = {
  if_in_broadcast_pkts_rate: 'In Broadcast/s',
  if_out_broadcast_pkts_rate: 'Out Broadcast/s',
  if_in_multicast_pkts_rate: 'In Multicast/s',
  if_out_multicast_pkts_rate: 'Out Multicast/s',
};

const METRIC_COLORS: Record<string, string> = {
  if_in_errors_rate: 'var(--danger)',
  if_out_errors_rate: 'var(--warning)',
  if_in_discards_rate: 'var(--violet)',
  if_out_discards_rate: 'var(--info)',
  if_in_crc_errors_rate: 'var(--text-light)',
  if_in_broadcast_pkts_rate: 'var(--danger)',
  if_out_broadcast_pkts_rate: 'var(--warning)',
  if_in_multicast_pkts_rate: 'var(--violet)',
  if_out_multicast_pkts_rate: 'var(--info)',
};

function seriesOf(labels: Record<string, string>, seriesMap: Record<string, InterfaceErrorDetailSeriesPoint[]>) {
  const series: TimeSeries[] = [];
  for (const [key, label] of Object.entries(labels)) {
    const points = (seriesMap[key] || []).map((d) => ({ time: d.sampled_at, value: d.value || 0 }));
    if (points.length) series.push({ name: label, data: points, color: METRIC_COLORS[key] });
  }
  return series;
}

/** `ifName` names the saved files; the interface number stands in until it is known. */
export function ErrorChart({ hostId, ifIndex, ifName }: { hostId: number; ifIndex: number; ifName?: string }) {
  const deviceName = useDeviceName(hostId);
  const subject = `${deviceName} ${ifName || `interface ${ifIndex}`}`;
  const { data, isLoading, isError } = useInterfaceErrorDetail(hostId, ifIndex, true);

  if (isLoading) {
    return <div style={{ height: 180 }} className="text-muted" />;
  }
  if (isError || !data) {
    return (
      <p className="text-muted" style={{ padding: '0.5rem' }}>
        Could not load
      </p>
    );
  }

  const seriesMap = data.series || {};
  const errors = seriesOf(ERROR_LABELS, seriesMap);
  const packets = seriesOf(PACKET_LABELS, seriesMap);

  if (!errors.length && !packets.length) {
    return (
      <p className="text-muted" style={{ padding: '0.5rem' }}>
        No error data
      </p>
    );
  }

  return (
    <>
      {errors.length > 0 && <TimeSeriesChart height={180} yAxisName="errors/s" yMin={0} series={errors} downloadName={`Errors ${subject}`} />}
      {packets.length > 0 && <TimeSeriesChart height={180} yAxisName="packets/s" yMin={0} series={packets} downloadName={`Packets ${subject}`} />}
    </>
  );
}
