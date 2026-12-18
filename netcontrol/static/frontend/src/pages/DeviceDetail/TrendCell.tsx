import { formatRate } from './format';
import { trendPath, type InterfaceTrend } from './interfaceTrend';

const WIDTH = 80;
const HEIGHT = 20;

/** A small traffic line for an interface row; a dash when the range holds no history for it. */
export function TrendCell({ trend }: { trend: InterfaceTrend | undefined }) {
  if (!trend) {
    return (
      <span className="text-muted" title="No traffic history in this range">
        —
      </span>
    );
  }
  const label = `Traffic trend: from ${formatRate(trend[0])} to ${formatRate(trend[trend.length - 1])}, peak ${formatRate(Math.max(...trend))}`;
  return (
    <svg width={WIDTH} height={HEIGHT} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={label} style={{ display: 'block' }}>
      <title>{label}</title>
      <polyline points={trendPath(trend, WIDTH, HEIGHT)} fill="none" stroke="var(--info)" strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
}
