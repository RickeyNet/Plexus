// Who may mute or unmute an integration entity, and the confirmed unmute of
// one: shared by the Current state table of Availability & SLA >
// Integrations and the entity's detail view.

import { useAuthStatus } from '@/api/auth';
import { type TopologyAvailabilityEntity, useUnmuteTopologyEntity } from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';
import { unmuteConfirmMessage } from '@/pages/Dashboard/sourceHealth';

import { canChangeMute } from './topologyEntities';

/**
 * Whether the signed-in account may mute at all (`canWrite`: monitoring
 * write), whether it is limited to inventory groups, and whether it may mute
 * or unmute one entity (`canChange`, as the server decides).
 */
export function useEntityMuteAccess() {
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth);
  const restricted = Boolean(auth?.object_scope?.restricted);
  const canWriteHost = useCanWriteHost();
  const canChange = (e: Pick<TopologyAvailabilityEntity, 'host_id' | 'mute'>) =>
    canChangeMute(e, { canWrite, restricted, canWriteHost });
  return { canWrite, restricted, canWriteHost, canChange };
}

/** Unmute one entity after a confirm naming what the mute covers; `isUnmuting(muteId)` while it runs. */
export function useEntityUnmute() {
  const unmute = useUnmuteTopologyEntity();
  const unmuting = usePendingKeys<number>();
  const { confirm, alert } = useDialogs();

  async function handleUnmute(e: TopologyAvailabilityEntity) {
    const mute = e.mute;
    if (!mute) return;
    const ok = await confirm({
      title: 'Unmute alerts',
      message: unmuteConfirmMessage(e.name, mute, e.site),
      confirmLabel: 'Unmute',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    await unmuting.run(mute.id, async () => {
      try {
        await unmute.mutateAsync(mute.id);
      } catch (err) {
        void alert({ message: (err as Error).message, variant: 'error' });
      }
    });
  }

  return { handleUnmute, isUnmuting: unmuting.isPending };
}
