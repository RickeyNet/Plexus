import { fetchAlertBulkChanges, useUndoAlertBulkChange } from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';

import { alertUndoConfirm, alertUndoResult } from './helpers';

/**
 * `undo` counts what undoing a bulk acknowledge or resolve would restore now,
 * confirms, undoes it and says what happened. `offerUndo` reports a change
 * just made, with Undo on the message when the change can be taken back.
 */
export function useUndoAlertChange() {
  const { alert, confirm } = useDialogs();
  const undoChange = useUndoAlertBulkChange();

  async function undo(changeId: number): Promise<void> {
    try {
      const change = (await fetchAlertBulkChanges()).changes.find((c) => c.id === changeId);
      if (!change) {
        void alert({ title: 'Nothing to undo', message: 'No alert of this change can be returned to its earlier state.' });
        return;
      }
      const ok = await confirm({
        title: 'Undo alert change',
        message: alertUndoConfirm(change.alerts, change.skipped, change.changed_since),
        confirmLabel: 'Undo change',
        confirmVariant: 'primary',
      });
      if (!ok) return;
      const result = await undoChange.mutateAsync(changeId);
      void alert({
        title: 'Alert change undone',
        message: alertUndoResult(result.restored, result.skipped, result.changed_since),
      });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }

  async function offerUndo(title: string, message: string, changeId: number | null | undefined): Promise<void> {
    if (!changeId) {
      void alert({ title, message });
      return;
    }
    const wanted = await confirm({
      title,
      message: `${message} You can also undo this later with Undo alert change on this tab.`,
      confirmLabel: 'Undo…',
      cancelLabel: 'Close',
      confirmVariant: 'primary',
    });
    if (wanted) await undo(changeId);
  }

  return { undo, offerUndo };
}
