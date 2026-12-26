import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useInventoryGroups } from '@/api/compliance';
import {
  DOWN_INTERFACES_PAGE_SIZE,
  type DownInterface,
  type DownInterfaceAction,
  type DownInterfaceFilters,
  type DownInterfaceTarget,
  type DownInterfaceUndo,
  useDownInterfaces,
  useSetDownInterfaces,
  useUndoDownInterfaces,
} from '@/api/downInterfaces';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { formatCount } from '@/lib/formatCount';
import { canWriteFeature } from '@/lib/tabGating';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffsetParam } from '@/lib/useFilterOffset';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';

import {
  ACTION_LABELS,
  choiceConfirm,
  choiceResult,
  COUNTED,
  KIND_LABELS,
  parseGroup,
  parseKind,
  parseShow,
  undoResult,
} from './downInterfaces';

const rowKey = (r: DownInterfaceTarget) => `${r.host_id}\n${r.if_name}`;

// Monitoring > Devices > Interfaces down: the down interfaces of every
// device, and the per-interface choice set on many at once. Filters and page
// live in the URL (downInterfaces.ts).
export function DownInterfacesTab() {
  const [query, setQueryText] = useParamText('q', 200);
  const q = useDebouncedValue(query.trim());
  const [kindParam] = useParamFilter('kind', parseKind);
  const [showParam] = useParamFilter('show', parseShow);
  const [groupId] = useParamFilter('group', parseGroup);
  const setParams = useSetParams();
  const filters: DownInterfaceFilters = {
    group_id: groupId,
    q,
    kind: kindParam === COUNTED ? null : kindParam,
    counted: kindParam === COUNTED,
    show: showParam ?? 'monitored',
  };
  const [offset, setOffset] = useFilterOffsetParam(filters);
  const list = useDownInterfaces(filters, offset);
  const groups = useInventoryGroups();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const rows = list.data?.interfaces ?? [];
  const total = list.data?.total ?? 0;

  // The ticked rows (kept across pages), or `all` that match. A new filter
  // starts over.
  const filterKey = JSON.stringify(filters);
  const [picked, setPicked] = useState({ filterKey, rows: new Map<string, DownInterfaceTarget>(), all: false });
  const current = picked.filterKey === filterKey;
  const ticked = current ? picked.rows : new Map<string, DownInterfaceTarget>();
  const allMatching = current && picked.all;
  const selectedCount = allMatching ? total : ticked.size;
  const writableRows = rows.filter((r) => r.writable);
  const pageTicked = writableRows.length > 0 && writableRows.every((r) => ticked.has(rowKey(r)));
  const select = (next: Map<string, DownInterfaceTarget>, all = false) => setPicked({ filterKey, rows: next, all });

  function toggle(changed: DownInterface[], on: boolean) {
    const next = new Map(ticked);
    for (const row of changed) {
      if (on) next.set(rowKey(row), { host_id: row.host_id, if_name: row.if_name });
      else next.delete(rowKey(row));
    }
    select(next);
  }

  const { alert, confirm } = useDialogs();
  const setChoice = useSetDownInterfaces();
  const undo = useUndoDownInterfaces();
  const [done, setDone] = useState<{ message: string; undo: DownInterfaceUndo[] } | null>(null);

  async function apply(action: DownInterfaceAction) {
    // What is confirmed is what is sent: the rows ticked, or these filters
    // with the number that matched them.
    const target = allMatching
      ? { all_matching: { ...filters, expected: total } }
      : { interfaces: [...ticked.values()] };
    const ok = await confirm({
      title: ACTION_LABELS[action],
      message: choiceConfirm(action, selectedCount),
      confirmLabel: ACTION_LABELS[action],
      confirmVariant: 'primary',
    });
    if (!ok) return;
    try {
      const result = await setChoice.mutateAsync({ action, ...target });
      setDone({ message: choiceResult(result.changed, result.skipped), undo: result.undo });
      select(new Map());
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function takeBack(changes: DownInterfaceUndo[]) {
    try {
      const result = await undo.mutateAsync(changes);
      setDone({ message: undoResult(result.restored, result.left), undo: [] });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  const busy = setChoice.isPending || undo.isPending;
  const setFilter = (name: string, value: string | null) => setParams({ [name]: value, offset: null });

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search by device, interface or alias…"
          aria-label="Search interfaces"
          value={query}
          maxLength={200}
          onChange={(e) => {
            setQueryText(e.target.value);
            if (offset) setParams({ offset: null });
          }}
          style={{ flex: 1, minWidth: 200 }}
        />
        <select
          className="form-select"
          aria-label="Kind"
          value={kindParam ?? ''}
          onChange={(e) => setFilter('kind', e.target.value || null)}
          style={{ width: 'auto' }}
        >
          <option value="">Every kind</option>
          <option value={COUNTED}>Counted as down</option>
          {Object.entries(KIND_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <select
          className="form-select"
          aria-label="Group"
          value={groupId ?? ''}
          onChange={(e) => setFilter('group', e.target.value || null)}
          style={{ width: 'auto' }}
        >
          <option value="">Every group</option>
          {(groups.data ?? []).map((g) => (
            <option key={g.id} value={g.id}>
              {g.name}
            </option>
          ))}
        </select>
        <select
          className="form-select"
          aria-label="Monitoring choice"
          value={showParam ?? ''}
          onChange={(e) => setFilter('show', e.target.value || null)}
          style={{ width: 'auto' }}
        >
          <option value="">Monitored</option>
          <option value="never">Never monitored</option>
        </select>
      </div>

      {done && (
        <div className="card card-sm toolbar" role="status">
          <span>{done.message}</span>
          {done.undo.length > 0 && (
            <BusyButton className="btn btn-sm btn-secondary" busy={undo.isPending} onClick={() => void takeBack(done.undo)}>
              Undo
            </BusyButton>
          )}
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setDone(null)}>
            Dismiss
          </button>
        </div>
      )}

      {list.error && !list.data ? (
        <QueryError what="down interfaces" query={list} />
      ) : (
        list.isPending && <LoadingState />
      )}
      {list.data && rows.length === 0 && <EmptyState message="No down interface matches." />}

      {canWrite && writableRows.length > 0 && (
        <div className="toolbar">
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
            <input
              type="checkbox"
              checked={allMatching || pageTicked}
              disabled={allMatching || busy}
              onChange={(e) => toggle(writableRows, e.target.checked)}
            />
            Select page
          </label>
          {total > rows.length && !allMatching && (
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => select(new Map(), true)}>
              Select all matching ({formatCount(total)})
            </button>
          )}
          {selectedCount > 0 && (
            <>
              <span className="text-muted">
                {allMatching ? `All ${formatCount(total)} matching selected` : `${formatCount(selectedCount)} selected`}
              </span>
              {(Object.keys(ACTION_LABELS) as DownInterfaceAction[]).map((action) => (
                <BusyButton key={action} className="btn btn-sm btn-secondary" busy={busy} onClick={() => void apply(action)}>
                  {ACTION_LABELS[action]}
                </BusyButton>
              ))}
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => select(new Map())}>
                Clear selection
              </button>
            </>
          )}
        </div>
      )}

      {rows.length > 0 && (
        <div style={{ overflowX: 'auto' }}>
          <table className="data-table">
            <thead>
              <tr>
                {canWrite && <th aria-label="Select" />}
                <th>Device</th>
                <th>Interface</th>
                <th>Alias</th>
                <th>Down since</th>
                <th>Kind</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={rowKey(r)}>
                  {canWrite && (
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`Select ${r.hostname} ${r.if_name}`}
                        checked={r.writable && (allMatching || ticked.has(rowKey(r)))}
                        disabled={!r.writable || allMatching || busy}
                        onChange={(e) => toggle([r], e.target.checked)}
                      />
                    </td>
                  )}
                  <td>
                    <DeviceLink hostId={r.host_id}>{r.hostname}</DeviceLink>
                  </td>
                  <td>{r.if_name}</td>
                  <td>{r.alias || '-'}</td>
                  <td>{r.since ? formatBackendDateTime(r.since) : '-'}</td>
                  <td title={r.neighbor ? `Last neighbor: ${r.neighbor}` : undefined}>{KIND_LABELS[r.kind]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Pager
        offset={offset}
        pageSize={DOWN_INTERFACES_PAGE_SIZE}
        total={total}
        onChange={setOffset}
        previousLabel="Previous"
        nextLabel="Next"
      />
    </div>
  );
}
