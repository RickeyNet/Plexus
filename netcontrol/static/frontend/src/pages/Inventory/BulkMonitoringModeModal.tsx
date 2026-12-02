import { useId, useState } from 'react';

import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { MonitoringModeField } from '@/components/MonitoringModeField';
import { useSetHostsMonitoringMode } from '@/api/inventory';
import { INHERIT_MODE, parseMonitoringMode } from '@/lib/monitoringMode';

interface Props {
  hostIds: number[];
  onClose: () => void;
}

/**
 * Gives the selected hosts their own monitoring mode, or puts them back on
 * their group's, in one request.
 */
export function BulkMonitoringModeModal({ hostIds, onClose }: Props) {
  const id = useId();
  const setMode = useSetHostsMonitoringMode();
  const [value, setValue] = useState<string>(INHERIT_MODE);
  const count = hostIds.length;
  const hosts = `${count} host${count === 1 ? '' : 's'}`;

  const apply = () => setMode.mutate({ hostIds, mode: parseMonitoringMode(value) }, { onSuccess: onClose });

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Set monitoring for ${hosts}`}
      size="small"
      footer={
        <ModalActions
          onClose={onClose}
          primaryLabel="Set monitoring"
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
    </Modal>
  );
}
