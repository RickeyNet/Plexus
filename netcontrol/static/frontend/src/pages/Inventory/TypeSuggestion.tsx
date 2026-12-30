import { type InventoryHost, useAnswerTypeSuggestion } from '@/api/inventory';
import { parseRecognition, recognitionChoices, recognitionHeadline } from '@/lib/deviceRecognition';

/**
 * The device type Plexus read from the host over SNMP, when it is not the
 * type the host has: what it looks like, how sure that is and why. The host
 * keeps its type until someone accepts here.
 */
export function TypeSuggestion({ host }: { host: InventoryHost }) {
  const answer = useAnswerTypeSuggestion();
  const recognition = parseRecognition(host.type_recognition);
  if (!recognition || recognition.state !== 'suggested') return null;
  const choices = recognitionChoices(recognition);
  if (choices.length === 0) return null;
  const sure = recognition.outcome === 'certain';
  return (
    <section
      aria-label="Device type suggestion"
      className="card card-sm"
      style={{ borderLeft: `3px solid var(${sure ? '--info' : '--warning'})`, padding: '0.6rem 0.75rem' }}
    >
      <div style={{ fontWeight: 600 }}>{recognitionHeadline(recognition)}</div>
      <div className="text-muted" style={{ fontSize: '0.85rem', margin: '0.25rem 0 0.5rem' }}>
        {recognition.why} The device type stays {host.device_type || 'unknown'} until you set it.
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
        {choices.map((choice) => (
          <button
            key={choice.device_type}
            type="button"
            className="btn btn-sm btn-primary"
            disabled={answer.isPending}
            onClick={() => answer.mutate({ hostId: host.id, action: 'accept', deviceType: choice.device_type })}
          >
            Set device type to {choice.title}
          </button>
        ))}
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          disabled={answer.isPending}
          onClick={() => answer.mutate({ hostId: host.id, action: 'dismiss', deviceType: choices[0].device_type })}
        >
          Keep {host.device_type || 'unknown'}
        </button>
      </div>
      {answer.isError && (
        <div role="alert" style={{ color: 'var(--danger)', fontSize: '0.85rem', marginTop: '0.4rem' }}>
          {answer.error.message || 'The answer could not be saved. Try again.'}
        </div>
      )}
    </section>
  );
}
