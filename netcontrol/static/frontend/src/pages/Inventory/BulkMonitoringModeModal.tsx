import { type ReactNode, useId, useState } from 'react';

import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { MonitoringModeField } from '@/components/MonitoringModeField';
import { useSetHostsMonitoringMode } from '@/api/inventory';
import type { MonitoringMode } from '@/api/monitoring';
import { INHERIT_MODE, parseMonitoringMode } from '@/lib/monitoringMode';
import { monitoringModeResult } from '@/pages/Monitoring/devicesList';
import { useUndoMonitoringMode } from '@/pages/Monitoring/useUndoMonitoringMode';

interface Props {
  hostIds: number[];
  onClose: () => void;
  /** Given: the chosen mode is handed back (to be confirmed) instead of set here. */
  onChoose?: (mode: MonitoringMode | null) => void;
  /** The mode preselected; inherit when not given. */
  initialMode?: MonitoringMode;
  /** Shown under the mode field. */
  children?: ReactNode;
}

/**
 * Gives the selected hosts their own monitoring mode, or puts them back on
 * their group's, in one request.
 */
export function BulkMonitoringModeModal({ hostIds, onClose, onChoose, initialMode, children }: Props) {
  const id = useId();
  const setMode = useSetHostsMonitoringMode();
  const { offerUndo } = useUndoMonitoringMode();
  const [value, setValue] = useState<string>(initialMode ?? INHERIT_MODE);
  const count = hostIds.length;
  const hosts = `${count} host${count === 1 ? '' : 's'}`;

  const apply = () => {
    const mode = parseMonitoringMode(value);
    if (onChoose) onChoose(mode);
    else
      setMode.mutate(
        { hostIds, mode },
        {
          onSuccess: (result) => {
            onClose();
            if (result.change_id) {
              void offerUndo(monitoringModeResult(result.updated, result.skipped, result.alerts_closed), result.change_id);
            }
          },
        },
      );
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Set monitoring for ${hosts}`}
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel={onChoose ? 'Review change' : 'Set monitoring'}
          primaryBusy={setMode.isPending}
          primaryBusyLabel="Setting…"
          onPrimary={apply}
        />
      }
    >
      {setMode.error && (
        <Callout tone="danger">The monitoring mode was not set: {setMode.error.message} Try again.</Callout>
      )}
      <MonitoringModeField id={`${id}-mode`} kind="host" value={value} onChange={setValue} />
      {children}
    </Modal>
  );
}
