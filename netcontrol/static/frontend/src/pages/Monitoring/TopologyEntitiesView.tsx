// The Current state table of Monitoring > Availability & SLA > Integrations:
// the rows the panel's filters list, their selection, and mute and unmute
// (one row, or the selected rows in one request). A row opens the entity's
// detail (`?entity=`). Selecting, muting and unmuting show only to an
// account that may mute (monitoring write), on the rows its object scope
// lets it change.

import { useMemo, useState } from 'react';

import { type TopologyAvailabilityEntity, useBulkUnmuteTopologyEntities } from '@/api/monitoring';
import { useDialogs } from '@/components/DialogProvider-context';
import { MuteEntityModal } from '@/components/MuteEntityModal';
import { useRowSelection } from '@/lib/rowSelection';
import { bulkUnmuteConfirmMessage } from '@/pages/Dashboard/sourceHealth';

import { EntitySelectionBar } from './EntitySelectionBar';
import { TopologyEntitiesTable } from './TopologyEntitiesTable';
import { canChangeMute, selectionActions, topologyEntityKey } from './topologyEntities';
import { useEntityMuteAccess, useEntityUnmute } from './useEntityMute';

export function TopologyEntitiesView({ entities }: { entities: readonly TopologyAvailabilityEntity[] }) {
  // What the mute dialog is open on; `fromSelection` clears the selection once muted.
  const [muting, setMuting] = useState<{ targets: TopologyAvailabilityEntity[]; fromSelection: boolean } | null>(null);
  const bulkUnmute = useBulkUnmuteTopologyEntities();
  const { handleUnmute, isUnmuting } = useEntityUnmute();
  const { confirm, alert } = useDialogs();
  const { canWrite, restricted, canWriteHost, canChange } = useEntityMuteAccess();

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
        isUnmuting={isUnmuting}
        onMute={(e) => setMuting({ targets: [e], fromSelection: false })}
        onUnmute={(e) => void handleUnmute(e)}
      />
      {muting && (
        <MuteEntityModal
          targets={muting.targets}
          onClose={() => setMuting(null)}
          onMuted={muting.fromSelection ? selection.clear : undefined}
          onBatchMuted={muting.fromSelection ? (done) => selection.deselect(done.map(topologyEntityKey)) : undefined}
        />
      )}
    </>
  );
}
