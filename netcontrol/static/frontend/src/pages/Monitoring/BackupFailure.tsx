// The "What Azure reported" section of the alert detail page: where an Azure
// Backup job failed (vault, item, operation, job ID, time) and the error and
// recommendations Azure gave, each labelled by who supplied it, apart from
// the alert rule's description and Plexus's own suggestions. An alert with no
// reason from Azure says so and points to the vault's Backup Jobs view.
import type { AlertBackupFailure } from '@/api/monitoring';
import { formatBackendDateTime } from '@/lib/datetime';

/** Shown under "What to check" so its general suggestions are not read as Azure's finding. */
export const BACKUP_SUGGESTION_NOTE =
  'These are general suggestions from Plexus, not from Azure and not a confirmed cause of this failure.';

export function BackupFailure({ failure }: { failure: AlertBackupFailure | null | undefined }) {
  if (!failure) return null;
  const { error } = failure;
  return (
    <section className="card" aria-label="What Azure reported">
      <h3 style={{ marginBottom: '0.5rem' }}>What Azure reported: backup failure</h3>
      <div className="stack stack-sm">
        <dl style={{ margin: 0, display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: 'var(--space-1) var(--space-3)' }}>
          {failure.fields.map((f) => (
            <div key={f.label} style={{ display: 'contents' }}>
              <dt className="text-muted">{f.label}</dt>
              <dd style={{ margin: 0 }}>
                {f.is_time ? formatBackendDateTime(f.value) : f.value}
                <span className="text-muted" style={{ fontSize: '0.8rem' }}> (from the {f.source})</span>
              </dd>
            </div>
          ))}
        </dl>
        {error ? (
          <div>
            <strong>Error reported by Azure</strong>
            <span className="text-muted" style={{ fontSize: '0.8rem' }}> (from the {error.source})</span>
            <p style={{ margin: 'var(--space-1) 0 0' }}>
              {[error.code, error.title, error.message].filter(Boolean).join(': ')}
            </p>
          </div>
        ) : (
          <p style={{ margin: 0 }}>
            <strong>No specific reason was reported.</strong> {failure.jobs_hint}
          </p>
        )}
        {failure.recommendations.length > 0 && (
          <div>
            <strong>Recommendations from Azure</strong>
            <ul style={{ margin: 'var(--space-1) 0 0', paddingLeft: 'var(--space-4)' }}>
              {failure.recommendations.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          </div>
        )}
        {failure.rule_description && (
          <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
            Alert rule description (what the rule watches for, not why this job failed): {failure.rule_description}
          </p>
        )}
      </div>
    </section>
  );
}
