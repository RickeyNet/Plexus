import { useState } from 'react';

import {
  useAcceptSuggestions,
  useDesignSuggestions,
  useOfferSuggestionAgain,
  useRejectSuggestions,
  useRejectedSuggestions,
  type DesignSuggestion,
} from '@/api/designChecks';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDate } from '@/lib/datetime';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { acceptChosen, decisionSummary, kindLabel, suggestionDevices } from './designChecks';

const SMALL = { fontSize: '0.8em' } as const;

function SuggestionRow({ suggestion, chosen, onToggle }: { suggestion: DesignSuggestion; chosen: boolean; onToggle: () => void }) {
  const { counts } = suggestion;
  return (
    <li style={{ padding: 'var(--space-2) 0', borderTop: '1px solid var(--border)' }}>
      <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'baseline' }}>
        <input type="checkbox" checked={chosen} onChange={onToggle} aria-label={`Choose ${suggestion.name}`} />
        <span style={{ minWidth: 0 }}>
          <strong>{suggestion.name}</strong>{' '}
          {!suggestion.consistent && <Badge tone="warning">{counts.fail} differ now</Badge>}
          <span className="text-muted" style={{ ...SMALL, display: 'block' }}>
            {kindLabel(suggestion.kind)} · {suggestionDevices(suggestion)}
          </span>
        </span>
      </label>
      <div style={{ marginLeft: '1.6rem', overflowWrap: 'anywhere' }}>
        {suggestion.standing}
        {suggestion.differs.length > 0 && (
          <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.1rem', ...SMALL }}>
            {suggestion.differs.map((d) => (
              <li key={d.subject_key}>
                {d.summary}
              </li>
            ))}
            {suggestion.differs_truncated && <li className="text-muted">More differ; the first 20 are listed.</li>}
          </ul>
        )}
      </div>
    </li>
  );
}

/**
 * The design checks Plexus suggests from the network as it is read now.
 * Nothing is active until accepted: an accepted suggestion becomes an
 * ordinary check, a rejected one is not offered again until it is taken off
 * the rejected list. Where the network already disagrees with a suggestion,
 * the devices that differ are listed, and the person decides.
 */
export function DesignSuggestionsModal({ onClose }: { onClose: () => void }) {
  const query = useDesignSuggestions(true);
  const rejected = useRejectedSuggestions(true);
  const accept = useAcceptSuggestions();
  const reject = useRejectSuggestions();
  const offer = useOfferSuggestionAgain();
  const offering = usePendingKeys<string>();
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [said, setSaid] = useState<string[]>([]);
  const [error, setError] = useState('');
  const suggestions = query.data?.suggestions ?? [];
  // A suggestion decided on, or no longer suggested, is no longer chosen.
  const keys = suggestions.filter((s) => chosen.has(s.key)).map((s) => s.key);
  const busy = accept.isPending || reject.isPending;

  function toggle(key: string) {
    setChosen((prev) => {
      const next = new Set(prev);
      if (!next.delete(key)) next.add(key);
      return next;
    });
  }

  async function decide(action: () => Promise<string[]>) {
    setError('');
    try {
      setSaid(await action());
      setChosen(new Set());
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const acceptNow = () => decide(() => acceptChosen(chosen, suggestions, accept.mutateAsync));
  const rejectNow = () => decide(async () => {
    const answer = await reject.mutateAsync(keys);
    return decisionSummary(answer.rejected, answer.skipped, suggestions, 'Rejected');
  });

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="large"
      title="Suggested Design Checks"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>
          <BusyButton className="btn btn-secondary" busy={reject.isPending} disabled={busy || keys.length === 0} onClick={() => void rejectNow()}>
            Reject selected
          </BusyButton>
          <BusyButton className="btn btn-primary" busy={accept.isPending} busyLabel="Adding…" disabled={busy || keys.length === 0} onClick={() => void acceptNow()}>
            Accept selected{keys.length > 0 ? ` (${keys.length})` : ''}
          </BusyButton>
        </>
      }
    >
      <p className="text-muted" style={{ marginTop: 0 }}>
        Worked out from what the network shows now, so you start from the patterns already there. Each says how many of its
        subjects agree today and which differ. Nothing is checked or alerts until you accept it; an accepted suggestion becomes
        an ordinary check, switched on.
      </p>
      {error && <Callout tone="danger">{error}</Callout>}
      {said.length > 0 && <Callout tone="success">{said.map((line) => <div key={line}>{line}</div>)}</Callout>}
      {query.error && !query.data ? <QueryError what="the suggestions" query={query} /> : query.isPending && <LoadingState />}
      {query.data && (
        <>
          {query.data.truncated && <Callout tone="info">More could be suggested: only the first 60 were worked out. Decide on these to see the others.</Callout>}
          {suggestions.length === 0 ? (
            <EmptyState message="Nothing to suggest" description="Nothing the network shows now is left that no check asks and nobody rejected." />
          ) : (
            <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="Suggestions">
              {suggestions.map((s) => <SuggestionRow key={s.key} suggestion={s} chosen={chosen.has(s.key)} onToggle={() => toggle(s.key)} />)}
            </ul>
          )}
        </>
      )}
      {rejected.data && rejected.data.length > 0 && (
        <section style={{ marginTop: 'var(--space-4)' }}>
          <h3 style={{ margin: '0 0 var(--space-2)' }}>Rejected</h3>
          <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="Rejected suggestions">
            {rejected.data.map((r) => (
              <li key={r.key} style={{ display: 'flex', gap: '0.5rem', alignItems: 'baseline', flexWrap: 'wrap', padding: '0.2rem 0' }}>
                <span>{r.name}</span>
                <span className="text-muted" style={SMALL}>{kindLabel(r.kind)} · by {r.rejected_by || 'someone'}, {formatBackendDate(r.rejected_at)}</span>
                <BusyButton
                  className="btn btn-xs btn-secondary"
                  busy={offering.isPending(r.key)}
                  onClick={() => void offering.run(r.key, () => offer.mutateAsync(r.key).then(() => undefined, (e: Error) => setError(e.message)))}
                  aria-label={`Offer ${r.name} again`}
                >
                  Offer again
                </BusyButton>
              </li>
            ))}
          </ul>
        </section>
      )}
    </Modal>
  );
}
