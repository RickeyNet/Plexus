// The Current state table of Monitoring > Availability & SLA > Integrations:
// the rows the panel's filters list, their selection, mute and unmute (one
// row, or the selected rows in one request), and the measurements dialog.
// Selecting, muting and unmuting show only to an account that may mute
// (monitoring write), on the rows its object scope lets it change.

import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  type TopologyAvailabilityEntity,
  useBulkUnmuteTopologyEntities,
  useUnmuteTopologyEntity,
} from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';
import { MuteEntityModal } from '@/components/MuteEntityModal';
import { useRowSelection } from '@/lib/rowSelection';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';
import { bulkUnmuteConfirmMessage, unmuteConfirmMessage } from '@/pages/Dashboard/sourceHealth';

import { EntitySelectionBar } from './EntitySelectionBar';
import { TopologyEntitiesTable } from './TopologyEntitiesTable';
import { TopologyEntityMetricsModal } from './TopologyEntityMetricsModal';
import { canChangeMute, selectionActions, topologyEntityKey } from './topologyEntities';

export function TopologyEntitiesView({ entities, days }: { entities: readonly TopologyAvailabilityEntity[]; days: number }) {
  // What the mute dialog is open on; `fromSelection` clears the selection once muted.
  const [muting, setMuting] = useState<{ targets: TopologyAvailabilityEntity[]; fromSelection: boolean } | null>(null);
  const [measuring, setMeasuring] = useState<TopologyAvailabilityEntity | null>(null);
  const unmute = useUnmuteTopologyEntity();
  const bulkUnmute = useBulkUnmuteTopologyEntities();
  const unmuting = usePendingKeys<number>();
  const { confirm, alert } = useDialogs();

  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth);
  const restricted = Boolean(auth?.object_scope?.restricted);
  const canWriteHost = useCanWriteHost();
  const canChange = (e: TopologyAvailabilityEntity) => canChangeMute(e, { canWrite, restricted, canWriteHost });

  // Only the rows the account may change can be ticked.
  const keys = useMemo(
    () =>
      entities
        .filter((e) => canChangeMute(e, { canWrite, restricted, canWriteHost }))
        .map(topologyEntityKey),
    [entities, canWrite, restricted, canWriteHost],
  );
  const selection = useRowSelection(keys);
  const actions = useMemo(
    () => selectionActions(entities.filter((e) => selection.selected.has(topologyEntityKey(e)))),
    [entities, selection.selected],
  );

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

  async function handleBulkUnmute() {
    const { toUnmute, muteIds } = actions;
    if (!toUnmute.length) return;
    const ok = await confirm({
      title: 'Unmute alerts',
      message: bulkUnmuteConfirmMessage(toUnmute),
      confirmLabel: 'Unmute',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    try {
      await bulkUnmute.mutateAsync(muteIds);
      selection.clear();
    } catch (err) {
      void alert({ message: (err as Error).message, variant: 'error' });
    }
  }

  return (
    <>
      {canWrite && (
        <EntitySelectionBar
          selectedCount={selection.selected.size}
          actions={actions}
          unmuting={bulkUnmute.isPending}
          onMute={() => setMuting({ targets: actions.toMute, fromSelection: true })}
          onUnmute={() => void handleBulkUnmute()}
          onClear={selection.clear}
        />
      )}
      <TopologyEntitiesTable
        entities={entities}
        selectable={canWrite}
        canChange={canChange}
        selected={selection.selected}
        header={selection.header}
        onToggle={selection.toggle}
        onToggleAll={selection.toggleAll}
        isUnmuting={unmuting.isPending}
        onMute={(e) => setMuting({ targets: [e], fromSelection: false })}
        onUnmute={(e) => void handleUnmute(e)}
        onMeasure={setMeasuring}
      />
      {muting && (
        <MuteEntityModal
          targets={muting.targets}
          onClose={() => setMuting(null)}
          onMuted={muting.fromSelection ? selection.clear : undefined}
        />
      )}
      {measuring && <TopologyEntityMetricsModal entity={measuring} days={days} onClose={() => setMeasuring(null)} />}
    </>
  );
}
