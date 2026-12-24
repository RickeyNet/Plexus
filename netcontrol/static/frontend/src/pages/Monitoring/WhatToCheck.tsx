import { Link } from 'react-router';

import type { AlertGuidance } from '@/api/monitoring';

import { guidanceTabLink } from './guidanceLink';

/** The parts of an entry: what it means, likely causes, what to check next, the tab that shows it. */
function GuidanceBody({
  guidance,
  hostId,
  suggestionNote,
}: {
  guidance: AlertGuidance;
  hostId?: number | null;
  suggestionNote?: string;
}) {
  const tabLink = guidanceTabLink(guidance, hostId);
  return (
    <div className="stack stack-sm">
      <p style={{ margin: 0 }}>{guidance.description}</p>
      {suggestionNote && (
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
          {suggestionNote}
        </p>
      )}
      {guidance.causes.length > 0 && (
        <div>
          <strong>Likely causes</strong>
          <ul style={{ margin: 'var(--space-1) 0 0', paddingLeft: 'var(--space-4)' }}>
            {guidance.causes.map((cause) => (
              <li key={cause}>{cause}</li>
            ))}
          </ul>
        </div>
      )}
      {guidance.checks.length > 0 && (
        <div>
          <strong>Check next</strong>
          <ol style={{ margin: 'var(--space-1) 0 0', paddingLeft: 'var(--space-4)' }}>
            {guidance.checks.map((check) => (
              <li key={check}>{check}</li>
            ))}
          </ol>
        </div>
      )}
      {tabLink && (
        <div>
          <Link to={tabLink.to}>{tabLink.label}</Link>
        </div>
      )}
    </div>
  );
}

/**
 * What an alert means and what to check next (`guidance`, from
 * `netcontrol/alert_guidance.py`): a card on the alert page, or, `compact`,
 * a disclosure under a health reason on the device page header. Nothing
 * when the server sent none. `suggestionNote` says whose suggestions these
 * are (Plexus's, not the vendor's, and not a finding) when the page also
 * shows what the vendor reported.
 */
export function WhatToCheck({
  guidance,
  hostId,
  compact = false,
  suggestionNote,
}: {
  guidance: AlertGuidance | null | undefined;
  hostId?: number | null;
  compact?: boolean;
  suggestionNote?: string;
}) {
  if (!guidance) return null;
  if (compact) {
    return (
      <details style={{ fontSize: '0.85rem', width: '100%' }}>
        <summary style={{ cursor: 'pointer', color: 'var(--text-muted)' }}>What to check: {guidance.title}</summary>
        <div style={{ marginTop: 'var(--space-2)' }}>
          <GuidanceBody guidance={guidance} hostId={hostId} />
        </div>
      </details>
    );
  }
  return (
    <section className="card" aria-label="What to check">
      <h3 style={{ marginBottom: '0.5rem' }}>What to check: {guidance.title}</h3>
      <GuidanceBody guidance={guidance} hostId={hostId} suggestionNote={suggestionNote} />
    </section>
  );
}
