import { type FormEvent, useState } from 'react';

import { useDialogs } from '@/components/DialogProvider-context';

/** An on/off switch and an interval, as the sync schedule routes take them. */
export interface SyncSchedule {
  enabled: boolean;
  interval_seconds: number;
}

interface SyncScheduleBarProps {
  config: SyncSchedule;
  /** The mutation that saves the schedule. */
  update: {
    isPending: boolean;
    mutate: (payload: SyncSchedule, options: { onError: (err: unknown) => void }) => void;
  };
  canEdit?: boolean;
}

/**
 * The scheduled auto-sync bar of a card. Mount it with a key of the saved
 * values, so a saved change starts the fields from them again.
 */
export function SyncScheduleBar({ config, update, canEdit = true }: SyncScheduleBarProps) {
  const { alert } = useDialogs();
  const savedMin = Math.max(5, Math.round(config.interval_seconds / 60));
  const [enabled, setEnabled] = useState(config.enabled);
  const [intervalMin, setIntervalMin] = useState(savedMin);
  const isDirty = enabled !== config.enabled || intervalMin !== savedMin;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    // An untouched interval keeps its stored seconds, which need not be whole minutes.
    const seconds =
      intervalMin === savedMin ? config.interval_seconds : Math.max(300, intervalMin * 60);
    update.mutate(
      { enabled, interval_seconds: seconds },
      {
        onError: (err) => {
          void alert({ message: (err as Error).message, variant: 'error' });
        },
      },
    );
  };

  return (
    <form
      onSubmit={submit}
      className="toolbar"
      style={{
        padding: 'var(--space-2) var(--space-3)',
        background: 'rgba(from var(--text) r g b / 0.04)',
        borderRadius: 'var(--radius-lg)',
      }}
    >
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => setEnabled(e.target.checked)}
          disabled={!canEdit}
        />
        Scheduled auto-sync
      </label>
      <label
        className="text-muted"
        style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}
      >
        Every
        <input
          className="form-input form-input-sm"
          type="number"
          min={5}
          max={1440}
          value={intervalMin}
          onChange={(e) => setIntervalMin(Number(e.target.value || 30))}
          disabled={!canEdit}
          style={{ width: 80 }}
          aria-label="Sync interval in minutes"
        />
        min
      </label>
      {canEdit ? (
        <button
          type="submit"
          className="btn btn-sm btn-primary"
          style={{ marginLeft: 'auto' }}
          disabled={!isDirty || update.isPending}
        >
          {update.isPending ? 'Saving…' : 'Save'}
        </button>
      ) : (
        <span className="text-muted" style={{ marginLeft: 'auto', fontSize: '0.9em' }}>
          Only admins can change this.
        </span>
      )}
    </form>
  );
}
