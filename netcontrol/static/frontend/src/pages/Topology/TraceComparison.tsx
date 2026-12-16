import type { ComparedDirection, ComparedRow, PathComparison } from '@/api/savedPaths';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import type { Tone } from '@/lib/severity';

import { stageLabel, statusMark } from './pathTrace';
import { comparedHopText, runVerdict } from './savedPaths';

const CHANGES: Record<ComparedRow['change'], { label: string; tone: Tone }> = {
  same: { label: 'Same', tone: 'neutral' },
  changed: { label: 'Changed', tone: 'warning' },
  added: { label: 'Added', tone: 'success' },
  removed: { label: 'Removed', tone: 'danger' },
};

function Verdicts({ before, after }: { before: PathComparison['verdict_before']; after: PathComparison['verdict_after'] }) {
  const [old, now] = [runVerdict(before), runVerdict(after)];
  if (before === after) return <span style={{ color: now.color }}>{now.label} in both</span>;
  return (
    <>
      <span style={{ color: old.color }}>{old.label}</span> → <strong style={{ color: now.color }}>{now.label}</strong>
    </>
  );
}

function Hop({ hop }: { hop: ComparedRow['before'] }) {
  if (!hop) return <span className="text-muted">-</span>;
  const mark = statusMark(hop.status);
  return (
    <>
      <span aria-label={hop.status} style={{ color: mark.color }}>{mark.mark}</span> {comparedHopText(hop)}
    </>
  );
}

function Items({ row, change }: { row: ComparedRow; change: 'added' | 'removed' }) {
  return row.items
    .filter((item) => item.change === change)
    .map((item, index) => (
      <div key={index} style={{ fontSize: '0.85em' }}>
        <span className="text-muted">{stageLabel(item.stage)} · </span>
        {item.where}: {item.text}
      </div>
    ));
}

function Direction({ direction }: { direction: ComparedDirection }) {
  const title = direction.name === 'request' ? 'Request' : 'Replies';
  const equalCost = direction.paths_before > 1 || direction.paths_after > 1;
  return (
    <div style={{ marginTop: '0.75rem' }}>
      <div>
        <strong>{title}</strong>: <Verdicts before={direction.verdict_before} after={direction.verdict_after} />
        <span className="text-muted">
          {direction.hops_changed ? ' · other hops' : ' · same hops'}
          {equalCost && ` · equal-cost paths: ${direction.paths_before} before, ${direction.paths_after} after`}
        </span>
      </div>
      {direction.rows.length > 0 && (
        <DataTable aria-label={`${title}, hop by hop`} compact>
          <thead>
            <tr><th>Before</th><th>After</th><th>Change</th></tr>
          </thead>
          <tbody>
            {direction.rows.map((row, index) => (
              <tr key={index}>
                <td><Hop hop={row.before} /><Items row={row} change="removed" /></td>
                <td><Hop hop={row.after} /><Items row={row} change="added" /></td>
                <td><Badge tone={CHANGES[row.change].tone} size="sm">{CHANGES[row.change].label}</Badge></td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}

/**
 * Two runs of a saved path side by side: the verdicts, then the hops each way.
 * Under a hop that is in both stand the rules, NAT, routes and links only that
 * run has.
 */
export function TraceComparison({ comparison }: { comparison: PathComparison }) {
  const { changed, verdict_before, verdict_after, summary_before, summary_after } = comparison;
  return (
    <div>
      <div>
        <strong>{changed ? 'The verdict or the hops differ' : 'Same verdict and same hops'}</strong>:{' '}
        <Verdicts before={verdict_before} after={verdict_after} />
      </div>
      {summary_before === summary_after ? (
        <div className="text-muted">{summary_after}</div>
      ) : (
        <div className="text-muted">
          <div>Before: {summary_before || '-'}</div>
          <div>After: {summary_after || '-'}</div>
        </div>
      )}
      {comparison.directions.map((d) => <Direction key={d.name} direction={d} />)}
    </div>
  );
}
