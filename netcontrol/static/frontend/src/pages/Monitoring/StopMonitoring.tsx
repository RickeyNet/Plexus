import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import type { AlertStopTargets } from '@/api/monitoring';
import { fetchSharedMonitoringKind, type MonitoringKind } from '@/api/monitoringKinds';
import { useDialogs } from '@/components/DialogProvider-context';
import { Modal } from '@/components/Modal';
import { countLabel } from '@/lib/formatCount';
import { BulkMonitoringModeModal } from '@/pages/Inventory/BulkMonitoringModeModal';

import { KindRuleModal } from './KindRuleModal';
import { canChangeKinds } from './monitoringKinds';
import { entitiesRulePrefill } from './stopTargets';
import { TopologyRuleModal } from './TopologyRuleModal';
import { useApplyMonitoringMode } from './useApplyMonitoringMode';

/**
 * Opens what stops monitoring the targets: the monitoring mode dialog for
 * inventory devices (from there, every device of their kind), the "not monitored" rule form for integration entities,
 * and first a choice between them when there are both.
 */
export function StopMonitoringDialogs({ targets, onClose }: { targets: AlertStopTargets; onClose: () => void }) {
  const { host_ids: hostIds, entities } = targets;
  const [choice, setChoice] = useState<'devices' | 'entities' | null>(null);
  const [applying, setApplying] = useState(false);
  const apply = useApplyMonitoringMode();
  const { alert } = useDialogs();
  const canStopKind = canChangeKinds(useAuthStatus().data);
  const [kind, setKind] = useState<MonitoringKind | null>(null);

  async function chooseKind() {
    try {
      setKind(await fetchSharedMonitoringKind(hostIds));
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    }
  }
  const open = choice ?? (hostIds.length === 0 ? 'entities' : entities.length === 0 ? 'devices' : null);

  if (kind) return <KindRuleModal initial={kind} onClose={onClose} />;
  if (open === 'devices') {
    // Hidden while the change is counted and confirmed; a cancel there ends it.
    if (applying) return null;
    return (
      <BulkMonitoringModeModal
        hostIds={hostIds}
        onClose={onClose}
        initialMode="off"
        onChoose={(mode) => {
          setApplying(true);
          void apply(hostIds, mode).then(onClose);
        }}
      >
        {canStopKind && (
          <button type="button" className="btn btn-sm btn-secondary" onClick={() => void chooseKind()}>
            Stop monitoring every device of this kind, including new ones…
          </button>
        )}
      </BulkMonitoringModeModal>
    );
  }
  if (open === 'entities') {
    const { values, note } = entitiesRulePrefill(entities);
    return <TopologyRuleModal initial={values} note={note} onClose={onClose} />;
  }
  return (
    <Modal isOpen onClose={onClose} title="Stop monitoring" size="small">
      <p style={{ marginTop: 0 }}>
        These alerts are about inventory devices and about items an integration collects. Each is stopped in its own
        way; do one, then the other.
      </p>
      <div className="stack stack-sm">
        <button type="button" className="btn btn-secondary" onClick={() => setChoice('devices')}>
          {countLabel(hostIds.length, 'inventory device', 'inventory devices')}
        </button>
        <button type="button" className="btn btn-secondary" onClick={() => setChoice('entities')}>
          {countLabel(entities.length, 'collected item', 'collected items')}
        </button>
      </div>
    </Modal>
  );
}
