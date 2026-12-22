import { useId, useState } from 'react';

import { useDeleteTopologyView, useSaveTopologyView, useTopologyViews, type TopologySavedView, type TopologyViewState } from '@/api/topology';
import { DeleteButton } from '@/components/DeleteButton';
import { useConfirmDelete } from '@/components/useConfirmDelete';

// The map's saved views: the signed-in user's own named group, layout and
// overlay choices. Picking one applies it (`onApply`); Save view keeps the
// current ones under a name (the same name replaces it). The shared node
// layout is not part of a view.
export function SavedViews({
  selected,
  state,
  onApply,
}: {
  /** The saved view that matches the map now, if any. */
  selected: TopologySavedView | undefined;
  /** The map's current state, kept by Save view. */
  state: TopologyViewState;
  onApply: (view: TopologySavedView) => void;
}) {
  const fid = useId();
  const views = useTopologyViews();
  const remove = useDeleteTopologyView();
  const confirmDelete = useConfirmDelete();
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const save = useSaveTopologyView();

  const list = views.data ?? [];

  async function submit() {
    const trimmed = name.trim();
    if (!trimmed) {
      setError('Name the view.');
      return;
    }
    try {
      await save.mutateAsync({ name: trimmed, state });
      setNaming(false);
      setName('');
      setError('');
    } catch (e) {
      setError(`The view was not saved: ${(e as Error).message}`);
    }
  }

  if (naming) {
    return (
      <span style={{ display: 'inline-flex', gap: '0.25rem', alignItems: 'center' }}>
        <input
          aria-label="Name of the saved view"
          className="form-input form-input-sm"
          placeholder="e.g. Core overview"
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
          Save view
        </button>
        <button type="button" className="btn btn-sm btn-ghost" onClick={() => setNaming(false)}>Cancel</button>
        {error && <span className="form-error" role="alert">{error}</span>}
      </span>
    );
  }
  return (
    <span style={{ display: 'inline-flex', gap: '0.25rem', alignItems: 'center' }}>
      <select
        id={`${fid}-views`}
        aria-label="Saved views"
        className="form-select form-select-sm"
        style={{ minWidth: 130 }}
        value={selected ? String(selected.id) : ''}
        onChange={(e) => {
          const view = list.find((v) => String(v.id) === e.target.value);
          if (view) onApply(view);
        }}
      >
        <option value="">{list.length ? 'Saved views' : 'No saved views'}</option>
        {list.map((v) => (
          <option key={v.id} value={String(v.id)}>{v.name}</option>
        ))}
      </select>
      <button
        type="button"
        className="btn btn-secondary btn-sm"
        title="Keep the current group, layout and overlays under a name, for you only"
        onClick={() => {
          setName(selected?.name ?? '');
          setNaming(true);
        }}
      >
        Save view
      </button>
      {selected && (
        <DeleteButton
          size="sm"
          busy={remove.isPending}
          aria-label={`Delete saved view ${selected.name}`}
          onClick={() => void confirmDelete('saved view', selected.name, () => remove.mutateAsync(selected.id))}
        />
      )}
    </span>
  );
}
