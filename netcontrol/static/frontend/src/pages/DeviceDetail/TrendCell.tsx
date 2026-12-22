import { formatRate } from './format';
import { trendReadings, trendSegments, type InterfaceTrend } from './interfaceTrend';

const WIDTH = 80;
const HEIGHT = 20;

/** A small traffic line for an interface row, on the scale shared by all rows and broken where polling missed; a dash when the range holds no history for it. */
export function TrendCell({ trend, scale }: { trend: InterfaceTrend | undefined; scale?: number }) {
  if (!trend) {
    return (
      <span className="text-muted" title="No traffic history in this range">
        —
      </span>
    );
  }
  const readings = trendReadings(trend);
  const label = `Traffic trend: from ${formatRate(readings[0])} to ${formatRate(readings[readings.length - 1])}, peak ${formatRate(Math.max(...readings))}`;
  return (
    <svg width={WIDTH} height={HEIGHT} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={label} style={{ display: 'block' }}>
      <title>{label}</title>
      {trendSegments(trend, WIDTH, HEIGHT, scale).map((points, n) => (
        <polyline key={n} points={points} fill="none" stroke="var(--info)" strokeWidth={1.5} strokeLinejoin="round" strokeLinecap="round" />
      ))}
    </svg>
  );
}
