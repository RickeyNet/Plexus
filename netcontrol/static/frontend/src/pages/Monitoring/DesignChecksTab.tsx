import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  useCopyDesignCheck,
  useDeleteDesignCheck,
  useDesignChecks,
  useRunDesignCheck,
  useUpdateDesignCheck,
  type DesignCheck,
} from '@/api/designChecks';
import { useDynamicGroups } from '@/api/dynamicGroups';
import { useOpenAlertCountsByRule } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatRelativeTime } from '@/lib/datetime';
import { useObjectScope } from '@/lib/objectScope';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { DesignCheckModal } from './DesignCheckModal';
import { DesignCheckResultsModal } from './DesignCheckResultsModal';
import {
  DESIGN_RESULTS,
  coveredDevices,
  describeSelection,
  designCheckRuns,
  designCheckState,
  designKind,
  kindLabel,
  shownCounts,
} from './designChecks';
import { DesignSuggestionsModal } from './DesignSuggestionsModal';
import { INACTIVE_OPACITY } from './helpers';
import { RuleAlertCount } from './RuleAlertCount';

/** What a run by hand answered, for the check it was started on. */
interface RunNote {
  name: string;
  lines: string[];
}

function StateCounts({ check }: { check: DesignCheck }) {
  const state = designCheckState(check);
  const counts = shownCounts(check.counts);
  if (counts.length === 0) return <>{state?.label ?? 'No results'}</>;
  return (
    <span style={{ display: 'inline-flex', gap: '0.3rem', flexWrap: 'wrap' }}>
      {counts.map(([result, n]) => (
        <Badge key={result} tone={DESIGN_RESULTS[result].tone}>{n} {DESIGN_RESULTS[result].label.toLowerCase()}</Badge>
      ))}
    </span>
  );
}

// Monitoring -> Configure -> Rules, Kind Design checks: checks that compare
// several devices with each other on what Plexus has already collected
// (docs/design-checks.md). The list shows each check's state; its results,
// history and exceptions open from the counts.
export function DesignChecksTab() {
  const checks = useDesignChecks();
  const openCounts = useOpenAlertCountsByRule();
  const update = useUpdateDesignCheck();
  const copy = useCopyDesignCheck();
  const del = useDeleteDesignCheck();
  const run = useRunDesignCheck();
  const { confirm, alert } = useDialogs();
  const toggling = usePendingKeys<number>();
  const copying = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  const starting = usePendingKeys<number>();
  // Write controls only for a user who may use them (the server refuses the
  // rest). A check covers devices by a filter, so an account limited to
  // some inventory groups reads the checks and changes none.
  const auth = useAuthStatus().data;
  const scope = useObjectScope();
  const canWrite = canWriteFeature('monitoring', auth) && !scope.restricted;
  // Only for the names of the dynamic groups the selections name.
  const dynamicGroups = useDynamicGroups();
  const groupNames = useMemo(() => new Map((dynamicGroups.data ?? []).map((g) => [g.id, g.name])), [dynamicGroups.data]);
  const [editing, setEditing] = useState<DesignCheck | 'new' | null>(null);
  const [showingId, setShowingId] = useState<number | null>(null);
  const [suggesting, setSuggesting] = useState(false);
  const [ran, setRan] = useState<RunNote | null>(null);
  const showing = checks.data?.find((c) => c.id === showingId) ?? null;

  async function attempt(action: () => Promise<unknown>) {
    try {
      await action();
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function runNow(check: DesignCheck) {
    setRan(null);
    await starting.run(check.id, () => attempt(async () => {
      const answer = await run.mutateAsync(check.id);
      const lines = [...answer.warnings];
      if (answer.cut_short) lines.push('The run was cut short: more was to compare than one run evaluates.');
      setRan({ name: check.name, lines });
      setShowingId(check.id);
    }));
  }

  async function remove(check: DesignCheck) {
    const ok = await confirm({
      title: 'Delete design check',
      message: `Delete check '${check.name}'? Its results, history and exceptions go, and its open alert is resolved.`,
      confirmLabel: 'Delete',
    });
    if (ok) await deleting.run(check.id, () => attempt(() => del.mutateAsync(check.id)));
  }

  const toggle = (c: DesignCheck) =>
    toggling.run(c.id, () => attempt(() => update.mutateAsync({ id: c.id, data: { revision: c.revision, enabled: !c.enabled } })));

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <span className="text-muted" style={{ fontSize: '0.85em' }}>
          Each check compares several devices with each other (both ends of a link, a pair, a set) and alerts when they do not
          fit together. It reads what Plexus has already collected and sends nothing to a device.{' '}
          <GuideLink guide="Design-Checks" />
        </span>
        {canWrite && (
          <span style={{ display: 'inline-flex', gap: '0.5rem', flexWrap: 'wrap' }}>
            <button className="btn btn-secondary" onClick={() => setSuggesting(true)}>Suggest Checks</button>
            <button className="btn btn-primary" onClick={() => setEditing('new')}>+ New Check</button>
          </span>
        )}
      </div>

      {ran && ran.lines.length > 0 && (
        <Callout tone="warning" title={`Run of ${ran.name}`}>
          {ran.lines.map((line) => <div key={line}>{line}</div>)}
        </Callout>
      )}
      {checks.error && !checks.data ? <QueryError what="design checks" query={checks} /> : checks.isPending && <LoadingState />}
      {checks.data && (checks.data.length === 0 ? (
        <EmptyState
          message="No design checks"
          description={canWrite
            ? 'Add one, or let Plexus suggest checks from what the network shows now.'
            : 'None has been added yet.'}
        />
      ) : (
        <DataTable aria-label="Design checks">
          <thead>
            <tr>
              <th>Check</th>
              <th>Compares</th>
              <th>Devices</th>
              <th>Runs</th>
              <th>State</th>
              <th style={{ whiteSpace: 'nowrap' }}>Open alerts</th>
              <th>Severity</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {checks.data.map((c) => {
              const state = designCheckState(c);
              const second = designKind(c.kind)?.second;
              return (
                <tr key={c.id}>
                  <td style={{ opacity: c.enabled ? 1 : INACTIVE_OPACITY }}>
                    <strong>{c.name}</strong>
                    {!c.enabled && <span className="text-muted" style={{ fontSize: '0.75em', marginLeft: '0.3rem' }}>(disabled)</span>}
                    {c.description && <div className="text-muted" style={{ fontSize: '0.8em' }}>{c.description}</div>}
                  </td>
                  <td>{kindLabel(c.kind)}</td>
                  <td>
                    {describeSelection(c.selection, groupNames)}
                    {c.second_selection && <div>{second ?? 'With'}: {describeSelection(c.second_selection, groupNames)}</div>}
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>{coveredDevices(c)}</div>
                  </td>
                  <td>
                    {designCheckRuns(c)}
                    <div className="text-muted" style={{ fontSize: '0.8em' }}>
                      {c.last_run_at ? `Last ${formatRelativeTime(c.last_run_at)}` : 'Not run yet'}
                    </div>
                  </td>
                  <td>
                    <button className="btn btn-sm btn-secondary" onClick={() => setShowingId(c.id)} aria-label={`Results and history of ${c.name}`}>
                      <StateCounts check={c} />
                    </button>
                    {state && shownCounts(c.counts).length > 0 && <div className="text-muted" style={{ fontSize: '0.8em' }}>{state.label}</div>}
                  </td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <RuleAlertCount counts={openCounts} rule={{ metric: c.alert_metric }} name={c.name} />
                  </td>
                  <td><SeverityBadge severity={c.severity}>{c.severity}</SeverityBadge></td>
                  <td>
                    {canWrite && (
                      <div style={{ display: 'flex', gap: '0.4rem', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                        <BusyButton
                          className="btn btn-sm btn-secondary"
                          busy={starting.isPending(c.id)}
                          busyLabel="Running…"
                          disabled={!c.enabled || c.evaluated === false || c.selection_deleted}
                          title="Evaluates the check on the stored data; it collects nothing"
                          style={{ whiteSpace: 'nowrap' }}
                          onClick={() => void runNow(c)}
                        >
                          Run now
                        </BusyButton>
                        <button className="btn btn-sm btn-secondary" onClick={() => setEditing(c)} aria-label={`Edit ${c.name}`}>Edit</button>
                        <BusyButton className="btn btn-sm btn-secondary" busy={copying.isPending(c.id)} onClick={() => void copying.run(c.id, () => attempt(() => copy.mutateAsync(c.id)))} aria-label={`Copy ${c.name}`}>
                          Copy
                        </BusyButton>
                        <BusyButton className="btn btn-sm btn-secondary" busy={toggling.isPending(c.id)} onClick={() => void toggle(c)}>
                          {c.enabled ? 'Disable' : 'Enable'}
                        </BusyButton>
                        <DeleteButton busy={deleting.isPending(c.id)} onClick={() => void remove(c)} />
                      </div>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      ))}

      {editing && (
        <DesignCheckModal
          key={editing === 'new' ? 'new' : `${editing.id}-${editing.revision}`}
          check={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      )}
      {showing && <DesignCheckResultsModal check={showing} canWrite={canWrite} onClose={() => setShowingId(null)} />}
      {suggesting && <DesignSuggestionsModal onClose={() => setSuggesting(false)} />}
    </div>
  );
}
