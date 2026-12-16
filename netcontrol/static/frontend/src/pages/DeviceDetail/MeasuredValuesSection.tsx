import { useMetricQuery } from '@/api/deviceDetail';
import { TimeSeriesChart } from '@/lib/echart';
import { IP_SLA_CHARTS, SENSOR_CHARTS, chartsWithPoints, type MeasuredChartSeries } from './measuredValues';

const GRID = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
  gap: 'var(--space-3)',
} as const;

function MeasuredCard({
  title,
  text,
  charts,
}: {
  title: string;
  text: string;
  charts: MeasuredChartSeries[];
}) {
  if (charts.length === 0) return null;
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>{title}</h4>
      <p className="text-muted" style={{ marginTop: 0 }}>{text}</p>
      <div style={GRID}>
        {charts.map(({ chart, series }) => (
          <div key={chart.metric}>
            <h5 style={{ margin: '0 0 var(--space-2)' }}>{chart.title}</h5>
            <TimeSeriesChart series={series} yAxisName={chart.unit} yMin={chart.yMin} yMax={chart.yMax} />
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * Device Overview: each IP SLA operation's round-trip time, jitter, loss
 * and MOS, and each temperature, voltage and current sensor's reading, one
 * line per operation or sensor. Nothing when the device has none.
 */
export function MeasuredValuesSection({ hostId, range }: { hostId: number; range: string }) {
  const rtt = useMetricQuery('ip_sla_rtt_ms', hostId, range);
  const jitter = useMetricQuery('ip_sla_jitter_ms', hostId, range);
  const loss = useMetricQuery('ip_sla_loss_pct', hostId, range);
  const mos = useMetricQuery('ip_sla_mos', hostId, range);
  const temperature = useMetricQuery('sensor_temperature_c', hostId, range);
  const voltage = useMetricQuery('sensor_voltage_v', hostId, range);
  const current = useMetricQuery('sensor_current_a', hostId, range);
  const sla = chartsWithPoints(IP_SLA_CHARTS, [rtt.data, jitter.data, loss.data, mos.data]);
  const sensors = chartsWithPoints(SENSOR_CHARTS, [temperature.data, voltage.data, current.data]);
  return (
    <>
      <MeasuredCard
        title="IP SLA operations"
        text="The latest result of each running operation at every poll. Jitter and MOS come from UDP jitter operations only."
        charts={sla}
      />
      <MeasuredCard
        title="Sensors"
        text="Temperature, voltage and current sensors the device reports, at every poll."
        charts={sensors}
      />
    </>
  );
}
