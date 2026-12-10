// The bar above the integrations Current state table: how many rows are
// selected, Mute selected, Unmute selected and Clear selection. It keeps its
// place with nothing selected (a hint instead), so the table does not move.

import { BusyButton } from '@/components/BusyButton';
import { formatCount } from '@/lib/formatCount';
import { BULK_MUTE_MAX } from '@/pages/Dashboard/sourceHealth';

import { type SelectionActions, bulkLimitNote } from './topologyEntities';

export function EntitySelectionBar({
  selectedCount,
  actions,
  unmuting,
  onMute,
  onUnmute,
  onClear,
}: {
  selectedCount: number;
  actions: SelectionActions;
  /** The bulk unmute is in flight. */
  unmuting: boolean;
  onMute: () => void;
  onUnmute: () => void;
  onClear: () => void;
}) {
  if (selectedCount === 0) {
    return (
      <div className="toolbar" style={{ minHeight: 'var(--control-h-sm)' }}>
        <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          Tick rows to mute or unmute many at once.
        </span>
      </div>
    );
  }
  const muteCount = actions.toMute.length;
  const unmuteCount = actions.toUnmute.length;
  const note = bulkLimitNote(actions);
  return (
    <div className="toolbar" role="group" aria-label="Selected rows" style={{ minHeight: 'var(--control-h-sm)' }}>
      <strong>{formatCount(selectedCount)} selected</strong>
      <button
        type="button"
        className="btn btn-sm btn-primary"
        disabled={muteCount === 0 || muteCount > BULK_MUTE_MAX}
        title={muteCount === 0 ? 'Every selected row is already muted' : 'Mute the selected rows that are not muted'}
        onClick={onMute}
      >
        Mute selected ({formatCount(muteCount)})
      </button>
      <BusyButton
        className="btn btn-sm btn-secondary"
        busy={unmuting}
        busyLabel="Unmuting…"
        disabled={unmuteCount === 0 || actions.muteIds.length > BULK_MUTE_MAX}
        title={unmuteCount === 0 ? 'No selected row is muted' : 'Unmute the selected rows that are muted'}
        onClick={onUnmute}
      >
        Unmute selected ({formatCount(unmuteCount)})
      </BusyButton>
      <button type="button" className="btn btn-sm btn-ghost" onClick={onClear}>
        Clear selection
      </button>
      {note && (
        <span className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          {note}
        </span>
      )}
    </div>
  );
}
