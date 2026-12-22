/** A muted line under a chart: what its shading or dashed lines are. */
export function ChartNote({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <p className="text-muted" style={{ fontSize: 'var(--text-xs)', margin: 'var(--space-1) 0 0' }}>
      {text}
    </p>
  );
}
