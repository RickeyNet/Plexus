// The "Likely cause" card of the alert page: the outage cause the alert keeps,
// how sure Plexus is, the evidence and, after a re-check changed it, what was
// thought before. Nothing at all for an alert with no cause.
import { Badge } from '@/components/Badge';

import { type CauseView, parseOutageCause } from './outageCause';

const WRAP = { margin: 0, overflowWrap: 'anywhere' } as const;

export function OutageCauseSection({ stored }: { stored: string | null | undefined }) {
  const cause = parseOutageCause(stored);
  if (!cause) return null;
  return (
    <section className="card" aria-label="Likely cause">
      <h3 style={{ marginBottom: '0.5rem' }}>Likely cause</h3>
      <div className="stack stack-sm">
        <CauseAnswer cause={cause} />
        {cause.before !== undefined && (
          <div className="stack stack-sm">
            <h4 style={{ margin: 0 }}>Before the re-check</h4>
            {cause.before ? (
              <CauseAnswer cause={cause.before} />
            ) : (
              <p style={WRAP}>No cause was given at the time of the outage.</p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function CauseAnswer({ cause }: { cause: CauseView }) {
  return (
    <>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 'var(--space-2)' }}>
        <strong>{cause.label}</strong>
        {/* Unknown is not a cause to be more or less sure of. */}
        {!cause.unknown && <Badge size="sm">{`${cause.confidence} confidence`}</Badge>}
      </div>
      {cause.unknown && (
        <p style={WRAP}>
          Plexus did not have the evidence to name a cause. That takes a clear sign, such as a failed link beside a
          working one, loss or latency rising before the drop, a VPN tunnel down on healthy links, a power problem that
          explains the outage, or other sites on the same ISP going down too.
        </p>
      )}
      {cause.evidence.length > 0 && (
        <>
          <span className="text-muted">{cause.unknown ? 'What Plexus saw and what was missing' : 'Evidence'}</span>
          <ul style={{ ...WRAP, paddingLeft: 'var(--space-4)' }}>
            {cause.evidence.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
