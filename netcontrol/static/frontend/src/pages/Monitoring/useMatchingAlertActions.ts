import {
  useAcknowledgeMatchingAlerts,
  usePreviewResolveMatchingAlerts,
  useResolveMatchingAlerts,
} from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';
import { countLabel } from '@/lib/formatCount';

import { ackAllMatchingMessage, alertMatchFilter, resolveAllMatchingMessage, type AlertStateFilter, type AlertsAck } from './helpers';
import { useUndoAlertChange } from './useUndoAlertChange';

type Filter = Parameters<typeof alertMatchFilter>[0];

/**
 * Acknowledge or resolve every alert the filters match, on every page, each
 * after a confirmation. Both resolve true once done. `about` names one group
 * in the confirmation's title.
 */
export function useMatchingAlertActions() {
  const { alert, confirm } = useDialogs();
  const matchingMut = useAcknowledgeMatchingAlerts();
  const previewResolveMut = usePreviewResolveMatchingAlerts();
  const resolveMatchingMut = useResolveMatchingAlerts();
  const { offerUndo } = useUndoAlertChange();

  // Every unacknowledged alert the list's filters match, on every page
  // (the host, search, severity, source and route churn of the request).
  async function ackAll(filter: Filter, ackFilter: AlertsAck, total: number, about = ''): Promise<boolean> {
    const match = alertMatchFilter(filter);
    const ok = await confirm({
      title: about ? `Acknowledge all: ${about}` : 'Acknowledge all matching alerts',
      message: ackAllMatchingMessage(ackFilter, total, match),
      confirmLabel: 'Acknowledge all matching',
      confirmVariant: 'primary',
    });
    if (!ok) return false;
    try {
      const result = await matchingMut.mutateAsync(match);
      void offerUndo(
        'Alerts acknowledged',
        `${countLabel(result.acknowledged, 'alert was', 'alerts were')} acknowledged.`,
        result.change_id,
      );
      return true;
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
      return false;
    }
  }

  // Every alert the list's filters match that is not resolved, on every page.
  // The server counts first: only it knows which of them this user may change.
  async function resolveAll(
    filter: Filter & { state: AlertStateFilter },
    ackFilter: AlertsAck,
    about = '',
  ): Promise<boolean> {
    const match = alertMatchFilter(filter);
    const request = { ...match, state: filter.state };
    try {
      const preview = await previewResolveMut.mutateAsync(request);
      if (!preview.matching) {
        void alert({ title: 'Nothing to resolve', message: 'No alert you may change matches the current filters.' });
        return false;
      }
      const ok = await confirm({
        title: about ? `Resolve all: ${about}` : 'Resolve all matching alerts',
        message: resolveAllMatchingMessage(ackFilter, preview.matching, match),
        confirmLabel: 'Resolve all matching',
        confirmVariant: 'primary',
      });
      if (!ok) return false;
      const result = await resolveMatchingMut.mutateAsync({ ...request, max_id: preview.max_id });
      void offerUndo(
        'Alerts resolved',
        `${countLabel(result.resolved, 'alert was', 'alerts were')} resolved.`,
        result.change_id,
      );
      return true;
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
      return false;
    }
  }

  return {
    ackAll,
    resolveAll,
    acking: matchingMut.isPending,
    resolving: previewResolveMut.isPending || resolveMatchingMut.isPending,
  };
}
