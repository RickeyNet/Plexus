import type { ReactNode } from 'react';

import type { DesignCheckChange, DesignCheckChangeRow, DesignCheckOutcome } from '@/api/stateCaptures';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';

import { DESIGN_OUTCOME_LABELS, designChecksSummary } from './stateCaptures';

const OUTCOMES: { key: DesignCheckOutcome; tone: 'danger' | 'warning' | 'neutral' | 'success' }[] = [
  { key: 'newly_failed', tone: 'danger' },
  { key: 'not_read', tone: 'warning' },
  { key: 'already_failed', tone: 'neutral' },
  { key: 'fixed', tone: 'success' },
];

/**
 * What the design checks that cover a change's devices said before and after
 * it. Shared by a deployment's details and an upgrade campaign device.
 * `waiting` is said while there is no comparison yet.
 */
export function DesignChecksChange({ result, waiting }: { result: DesignCheckChange | null; waiting: string }) {
  return (
    <div style={{ marginBottom: '1rem' }}>
      <h4 style={{ margin: '0 0 0.5rem' }}>Design Checks Before and After</h4>
      {!result ? (
        <Muted>{waiting}</Muted>
      ) : !result.compared ? (
        <Muted>{result.note}</Muted>
      ) : (
        <div className="stack stack-sm">
          <div style={{ fontSize: '0.9em' }}>
            {result.failed && (
              <>
                <Badge tone="danger" size="sm">Failed</Badge>{' '}
              </>
            )}
            {designChecksSummary(result)}
          </div>
          <Muted>
            {result.fail_on_new
              ? 'A check that newly fails makes the verification fail.'
              : 'What newly fails is shown only: it does not fail the verification.'}{' '}
            A check that failed before the change is not blamed on it.
          </Muted>
          {!result.details && <Muted>The checks are listed for users who may read Monitoring.</Muted>}
          {result.rows.length > 0 && <Rows rows={result.rows} />}
          {result.truncated && <Muted>Not every result is listed: there are too many.</Muted>}
          {result.not_compared.length > 0 && (
            <Muted>
              Not compared, because the check was changed or was not run before the change:{' '}
              {result.not_compared.join(', ')}
            </Muted>
          )}
        </div>
      )}
    </div>
  );
}

function Rows({ rows }: { rows: DesignCheckChangeRow[] }) {
  return (
    <div style={{ overflowX: 'auto' }}>
      <DataTable>
        <thead>
          <tr><th>Result</th><th>Check</th><th>What it found</th></tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const outcome = OUTCOMES.find(({ key }) => key === row.outcome);
            return (
              <tr key={`${row.check_id}:${row.subject_key}`}>
                <td style={{ whiteSpace: 'nowrap' }}>
                  <Badge tone={outcome?.tone ?? 'neutral'} size="sm">{DESIGN_OUTCOME_LABELS[row.outcome]}</Badge>
                </td>
                <td>{row.check}</td>
                <td style={{ overflowWrap: 'anywhere' }}>
                  {row.summary || row.before_summary}
                  {row.outcome === 'fixed' && row.before_summary && (
                    <div className="text-muted">Before: {row.before_summary}</div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </DataTable>
    </div>
  );
}

function Muted({ children }: { children: ReactNode }) {
  return <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>{children}</div>;
}
