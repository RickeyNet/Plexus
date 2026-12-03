import { type SecurityCheck, useSecurityCheck } from '@/api/settings';
import { ApiError } from '@/api/client';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DefinitionList } from '@/components/DefinitionList';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendTimestamp } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';

import { SectionCard } from './SectionCard';
import { snapshotGroups } from './securityCheck';

/** The part of the security-check query the view reads. */
export interface SecurityCheckQuery {
  data: SecurityCheck | undefined;
  error: unknown;
  isError: boolean;
  isFetching: boolean;
  dataUpdatedAt: number;
  refetch: () => unknown;
}

function CheckFailed({ query }: { query: SecurityCheckQuery }) {
  const status = query.error instanceof ApiError ? query.error.status : null;
  if (status === 401 || status === 403) {
    return <Callout tone="danger">Admin access is required to run the security check.</Callout>;
  }
  return <QueryError what="the security check" query={query} />;
}

function Warnings({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) {
    return <Callout tone="success" role="note">No warnings: nothing to fix.</Callout>;
  }
  return (
    <Callout tone="warning" role="note" title={countLabel(warnings.length, 'warning', 'warnings')}>
      <ul className="stack stack-sm" style={{ margin: 'var(--space-2) 0 0 0', paddingLeft: 'var(--space-4)' }}>
        {warnings.map((w, i) => (
          <li key={i} style={{ overflowWrap: 'anywhere' }}>
            {w}
          </li>
        ))}
      </ul>
    </Callout>
  );
}

/** The security check as rendered from its query; split from the hook so tests can drive it. */
export function SecurityCheckView({ query }: { query: SecurityCheckQuery }) {
  if (query.isError && !query.data) return <CheckFailed query={query} />;
  if (!query.data) return <LoadingState text="Checking…" />;

  const data = query.data;
  return (
    <div className="stack">
      <div className="toolbar">
        <span className="text-muted">Last checked {formatBackendTimestamp(query.dataUpdatedAt)}</span>
        <span className="toolbar-spacer" />
        <BusyButton
          className="btn btn-secondary btn-sm"
          busy={query.isFetching}
          busyLabel="Checking…"
          onClick={() => void query.refetch()}
        >
          Check again
        </BusyButton>
      </div>
      {query.isError && <CheckFailed query={query} />}
      <Warnings warnings={Array.isArray(data.warnings) ? data.warnings : []} />
      {snapshotGroups(data).map((group) => (
        <SectionCard key={group.key} title={group.title}>
          <DefinitionList label={group.title} rows={group.rows} />
        </SectionCard>
      ))}
    </div>
  );
}

/** Read-only snapshot of the security-relevant settings and the warnings they raise. */
export function SecurityCheckTab() {
  return <SecurityCheckView query={useSecurityCheck()} />;
}
