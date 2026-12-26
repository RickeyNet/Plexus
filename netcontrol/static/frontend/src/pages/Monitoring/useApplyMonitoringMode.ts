import { previewHostsMonitoringMode, useSetDevicesMonitoringMode } from '@/api/inventory';
import type { MonitoringMode } from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';

import { monitoringModeConfirm, monitoringModeResult } from './devicesList';
import { useUndoMonitoringMode } from './useUndoMonitoringMode';

/**
 * What follows the monitoring mode dialog's choice: count what may be
 * changed, confirm, set it (their open poll alerts close) and say what
 * happened. Resolves true once the mode is set.
 */
export function useApplyMonitoringMode() {
  const { alert, confirm } = useDialogs();
  const setDevicesMode = useSetDevicesMonitoringMode();
  const { offerUndo } = useUndoMonitoringMode();

  return async function apply(ids: number[], mode: MonitoringMode | null): Promise<boolean> {
    try {
      const preview = await previewHostsMonitoringMode(ids, mode);
      if (!preview.host_ids.length) {
        void alert({ title: 'Nothing to change', message: 'You may not change any of the selected devices.' });
        return false;
      }
      const ok = await confirm({
        title: 'Set monitoring',
        message: monitoringModeConfirm(preview.host_ids.length, preview.skipped, mode),
        confirmLabel: 'Set monitoring',
        confirmVariant: 'primary',
      });
      if (!ok) return false;
      const result = await setDevicesMode.mutateAsync({ hostIds: preview.host_ids, mode });
      void offerUndo(
        monitoringModeResult(result.updated, preview.skipped + result.skipped, result.alerts_closed),
        result.change_id,
      );
      return true;
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
      return false;
    }
  };
}
