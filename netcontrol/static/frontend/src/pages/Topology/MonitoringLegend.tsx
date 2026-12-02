/**
 * Legend entries of the status overlay's monitoring marks, drawn as the
 * canvas draws them (monitoringOverlay.drawNodeMarks): each mark has its
 * own shape, so the legend reads without colour too.
 */
import type { ReactNode } from 'react';

const SIZE = 14;
const C = SIZE / 2;

function Disc({ fill, children }: { fill: string; children: ReactNode }) {
  return (
    <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden style={{ flex: 'none' }}>
      <circle cx={C} cy={C} r={C - 1} fill={fill} stroke="var(--bg)" strokeWidth={1.5} />
      {children}
    </svg>
  );
}

function Glyph({ text }: { text: string }) {
  return (
    <text x={C} y={C + 0.5} textAnchor="middle" dominantBaseline="middle" fontSize={10} fontWeight="bold" fill="var(--bg)">
      {text}
    </text>
  );
}

function Pill({ label, color, outlined }: { label: string; color: string; outlined?: boolean }) {
  return (
    <span
      aria-hidden
      style={{
        display: 'inline-block',
        minWidth: SIZE,
        padding: '0 var(--space-1)',
        borderRadius: 'var(--radius-pill)',
        border: `1.5px solid ${color}`,
        background: outlined ? 'var(--bg)' : color,
        color: outlined ? color : 'var(--bg)',
        fontSize: 'var(--text-xs)',
        fontWeight: 700,
        lineHeight: `${SIZE - 3}px`,
        textAlign: 'center',
      }}
    >
      {label}
    </span>
  );
}

export function MonitoringLegend() {
  return (
    <>
      <span className="topology-legend-group">
        <span className="topology-legend-title">Monitoring</span>
        <span className="topology-legend-item" title="The device stopped answering polls and the path to it works: the root cause">
          <Disc fill="var(--danger)">
            <path d={`M${C - 3} ${C - 3}L${C + 3} ${C + 3}M${C + 3} ${C - 3}L${C - 3} ${C + 3}`} stroke="var(--bg)" strokeWidth={2} />
          </Disc>{' '}
          Down
        </span>
        <span className="topology-legend-item" title="Down behind a down device (dimmed); the tooltip names the cause">
          <Disc fill="var(--text-muted)">
            <Glyph text="?" />
          </Disc>{' '}
          Unreachable behind
        </span>
        <span className="topology-legend-item" title="An integration reports the device degraded">
          <Disc fill="var(--warning)">
            <Glyph text="!" />
          </Disc>{' '}
          Degraded
        </span>
        <span className="topology-legend-item" title="Alerts suppressed for every metric, or the device muted">
          <Disc fill="var(--text-muted)">
            <rect x={C - 3} y={C - 3} width={2} height={6} fill="var(--bg)" />
            <rect x={C + 1} y={C - 3} width={2} height={6} fill="var(--bg)" />
          </Disc>{' '}
          Suppressed / muted
        </span>
      </span>
      <span className="topology-legend-group">
        <span className="topology-legend-title">Open alerts</span>
        <span className="topology-legend-item" title="Count of open alerts; !! critical">
          <Pill label="2!!" color="var(--danger)" /> Critical
        </span>
        <span className="topology-legend-item" title="Count of open alerts; ! warning">
          <Pill label="1!" color="var(--warning)" /> Warning
        </span>
        <span className="topology-legend-item" title="Count of open alerts; no mark for info">
          <Pill label="1" color="var(--text-muted)" /> Info
        </span>
        <span className="topology-legend-item" title="Every alert acknowledged and still active">
          <Pill label="1!" color="var(--warning)" outlined /> Acknowledged
        </span>
      </span>
      <span className="topology-legend-group">
        <span className="topology-legend-title">Link state</span>
        <span className="topology-legend-item" title="An end of the link reads down at its last poll">
          <svg width={22} height={SIZE} aria-hidden>
            <line x1={1} y1={C} x2={21} y2={C} stroke="var(--danger)" strokeWidth={3} strokeDasharray="2 4" />
          </svg>{' '}
          Down
        </span>
        <span className="topology-legend-item" title="An end of the link is a critical interface">
          <svg width={22} height={SIZE} aria-hidden>
            <line x1={1} y1={C} x2={21} y2={C} stroke="var(--text-muted)" strokeWidth={5} />
          </svg>{' '}
          Critical (wider, [CRITICAL] in its label)
        </span>
      </span>
    </>
  );
}
