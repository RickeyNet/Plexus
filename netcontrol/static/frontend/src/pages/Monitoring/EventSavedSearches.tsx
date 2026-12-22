import { useId, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useDeleteEventSearch, useEventSavedSearches, useSaveEventSearch } from '@/api/monitoring';
import { DeleteButton } from '@/components/DeleteButton';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { useSetParams } from '@/lib/useLinkedParam';

import { applySavedSearchChanges, matchingSavedSearch, savedSearchFilters } from './events';

// Monitoring -> Events: the signed-in user's saved searches. Picking one puts
// its filters (type, severity, text, time range) in the URL; Save keeps the
// current filters under a name (the same name replaces it).
export function EventSavedSearches() {
  const fid = useId();
  const [searchParams] = useSearchParams();
  const setParams = useSetParams();
  const searches = useEventSavedSearches();
  const save = useSaveEventSearch();
  const remove = useDeleteEventSearch();
  const confirmDelete = useConfirmDelete();
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState('');
  const [error, setError] = useState('');

  const list = searches.data ?? [];
  const current = savedSearchFilters(searchParams);
  const selected = matchingSavedSearch(list, current);

  function pick(id: string) {
    const search = list.find((s) => String(s.id) === id);
    setParams(applySavedSearchChanges(search?.filters ?? {}));
  }

  async function submit() {
    const trimmed = name.trim();
    if (!trimmed) {
      setError('Name the search.');
      return;
    }
    try {
      await save.mutateAsync({ name: trimmed, filters: current });
      setNaming(false);
      setName('');
      setError('');
    } catch (e) {
      setError(`The search was not saved: ${(e as Error).message}`);
    }
  }

  return (
    <div className="form-group" style={{ marginBottom: 0 }}>
      <label className="form-label" htmlFor={`${fid}-saved`}>Saved search</label>
      <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
        {naming ? (
          <>
            <input
              id={`${fid}-saved`}
              className="form-input"
              placeholder="e.g. Core switch errors"
              maxLength={100}
              value={name}
              autoFocus
              onChange={(e) => {
                setName(e.target.value);
                if (error) setError('');
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void submit();
                if (e.key === 'Escape') setNaming(false);
              }}
            />
            <button type="button" className="btn btn-sm btn-primary" disabled={save.isPending} onClick={() => void submit()}>
              {save.isPending ? 'Saving…' : 'Save search'}
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => setNaming(false)}>
              Cancel
            </button>
          </>
        ) : (
          <>
            <select
              id={`${fid}-saved`}
              className="form-select"
              value={selected ? String(selected.id) : ''}
              onChange={(e) => pick(e.target.value)}
            >
              <option value="">{list.length ? 'None' : 'No saved searches'}</option>
              {list.map((s) => (
                <option key={s.id} value={String(s.id)}>{s.name}</option>
              ))}
            </select>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              title="Keep the current filters under a name"
              onClick={() => {
                setName(selected?.name ?? '');
                setNaming(true);
              }}
            >
              Save current
            </button>
            {selected && (
              <DeleteButton
                size="sm"
                busy={remove.isPending}
                aria-label={`Delete saved search ${selected.name}`}
                onClick={() => void confirmDelete('saved search', selected.name, () => remove.mutateAsync(selected.id))}
              />
            )}
          </>
        )}
      </div>
      {error && <div className="form-error" role="alert">{error}</div>}
    </div>
  );
}
