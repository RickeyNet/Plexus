import { useMetricQuery } from '@/api/deviceDetail';
import { ChartNote } from '@/components/ChartNote';
import { compareSeries } from '@/lib/compare';
import { TimeSeriesChart } from '@/lib/echart';
import { useDeviceName } from './useDeviceName';
import { IP_SLA_CHARTS, SENSOR_CHARTS, chartsWithPoints, labelledSeries, type MeasuredChartSeries } from './measuredValues';

const GRID = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
  gap: 'var(--space-3)',
} as const;

function MeasuredCard({
  title,
  text,
  charts,
  queries,
  deviceName,
}: {
  deviceName: string;
  title: string;
  text: string;
  charts: MeasuredChartSeries[];
  /** Each chart's metric query, for the period before. */
  queries: Record<string, ReturnType<typeof useMetricQuery>>;
}) {
  if (charts.length === 0) return null;
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>{title}</h4>
      <p className="text-muted" style={{ marginTop: 0 }}>{text}</p>
      <div style={GRID}>
        {charts.map(({ chart, series: current }) => {
          const { series, note } = compareSeries(current, queries[chart.metric], labelledSeries);
          return (
            <div key={chart.metric}>
              <h5 style={{ margin: '0 0 var(--space-2)' }}>{chart.title}</h5>
              <TimeSeriesChart series={series} downloadName={`${chart.title} ${deviceName}`} yAxisName={chart.unit} yMin={chart.yMin} yMax={chart.yMax} />
              <ChartNote text={note} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

/**
 * Device Overview: each IP SLA operation's round-trip time, jitter, loss
 * and MOS, and each temperature, voltage and current sensor's reading, one
 * line per operation or sensor. Nothing when the device has none.
 */
export function MeasuredValuesSection({
  hostId,
  range,
  compare = false,
}: {
  hostId: number;
  range: string;
  compare?: boolean;
}) {
  const deviceName = useDeviceName(hostId);
  const rtt = useMetricQuery('ip_sla_rtt_ms', hostId, range, true, compare);
  const jitter = useMetricQuery('ip_sla_jitter_ms', hostId, range, true, compare);
  const loss = useMetricQuery('ip_sla_loss_pct', hostId, range, true, compare);
  const mos = useMetricQuery('ip_sla_mos', hostId, range, true, compare);
  const temperature = useMetricQuery('sensor_temperature_c', hostId, range, true, compare);
  const voltage = useMetricQuery('sensor_voltage_v', hostId, range, true, compare);
  const current = useMetricQuery('sensor_current_a', hostId, range, true, compare);
  const sla = chartsWithPoints(IP_SLA_CHARTS, [rtt.data, jitter.data, loss.data, mos.data]);
  const sensors = chartsWithPoints(SENSOR_CHARTS, [temperature.data, voltage.data, current.data]);
  const queries = {
    ip_sla_rtt_ms: rtt,
    ip_sla_jitter_ms: jitter,
    ip_sla_loss_pct: loss,
    ip_sla_mos: mos,
    sensor_temperature_c: temperature,
    sensor_voltage_v: voltage,
    sensor_current_a: current,
  };
  return (
    <>
      <MeasuredCard
        deviceName={deviceName}
        title="IP SLA operations"
        text="The latest result of each running operation at every poll. Jitter and MOS come from UDP jitter operations only."
        charts={sla}
        queries={queries}
      />
      <MeasuredCard
        deviceName={deviceName}
        title="Sensors"
        text="Temperature, voltage and current sensors the device reports, at every poll."
        charts={sensors}
        queries={queries}
      />
    </>
  );
}
