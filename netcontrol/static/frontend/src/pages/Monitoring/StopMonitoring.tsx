import { useState } from 'react';

import type { AlertStopTargets } from '@/api/monitoring';
import { Modal } from '@/components/Modal';
import { countLabel } from '@/lib/formatCount';
import { BulkMonitoringModeModal } from '@/pages/Inventory/BulkMonitoringModeModal';

import { entitiesRulePrefill } from './stopTargets';
import { TopologyRuleModal } from './TopologyRuleModal';
import { useApplyMonitoringMode } from './useApplyMonitoringMode';

/**
 * Opens what stops monitoring the targets: the monitoring mode dialog for
 * inventory devices, the "not monitored" rule form for integration entities,
 * and first a choice between them when there are both.
 */
export function StopMonitoringDialogs({ targets, onClose }: { targets: AlertStopTargets; onClose: () => void }) {
  const { host_ids: hostIds, entities } = targets;
  const [choice, setChoice] = useState<'devices' | 'entities' | null>(null);
  const [applying, setApplying] = useState(false);
  const apply = useApplyMonitoringMode();
  const open = choice ?? (hostIds.length === 0 ? 'entities' : entities.length === 0 ? 'devices' : null);

  if (open === 'devices') {
    // Hidden while the change is counted and confirmed; a cancel there ends it.
    if (applying) return null;
    return (
      <BulkMonitoringModeModal
        hostIds={hostIds}
        onClose={onClose}
        onChoose={(mode) => {
          setApplying(true);
          void apply(hostIds, mode).then(onClose);
        }}
      />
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
