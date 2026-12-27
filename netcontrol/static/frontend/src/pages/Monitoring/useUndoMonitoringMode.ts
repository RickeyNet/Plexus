import { fetchMonitoringModeChanges, useUndoMonitoringModeChange } from '@/api/inventory';
import { useDialogs } from '@/components/DialogProvider-context';

import { monitoringUndoConfirm, monitoringUndoResult } from './devicesList';

/**
 * `undo` counts what undoing a bulk monitoring mode change would change now,
 * confirms, undoes it and says what happened. `offerUndo` reports a change
 * just made, with Undo on the message when the change can be taken back.
 */
export function useUndoMonitoringMode() {
  const { alert, confirm } = useDialogs();
  const undoChange = useUndoMonitoringModeChange();

  async function undo(changeId: number): Promise<void> {
    try {
      const change = (await fetchMonitoringModeChanges()).changes.find((c) => c.id === changeId);
      if (!change) {
        void alert({ title: 'Nothing to undo', message: 'No device of this change can be returned to its earlier mode.' });
        return;
      }
      const ok = await confirm({
        title: 'Undo monitoring change',
        message: monitoringUndoConfirm(change.devices, change.skipped, change.changed_since),
        confirmLabel: 'Undo change',
        confirmVariant: 'primary',
      });
      if (!ok) return;
      const result = await undoChange.mutateAsync(changeId);
      void alert({
        title: 'Monitoring change undone',
        message: monitoringUndoResult(result.restored, result.skipped, result.changed_since),
      });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function offerUndo(message: string, changeId: number | null | undefined): Promise<void> {
    if (!changeId) {
      void alert({ title: 'Monitoring set', message });
      return;
    }
    const wanted = await confirm({
      title: 'Monitoring set',
      message: `${message} You can also undo this later on Monitoring > Devices.`,
      confirmLabel: 'Undo…',
      cancelLabel: 'Close',
      confirmVariant: 'primary',
    });
    if (wanted) await undo(changeId);
  }

  return { undo, offerUndo };
}
