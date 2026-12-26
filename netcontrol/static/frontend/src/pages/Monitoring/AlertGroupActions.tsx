import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { fetchAlertStopTargets, type AlertStopTargets, type MonitoringAlertsQuery } from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { canWriteFeature } from '@/lib/tabGating';

import type { alertsFilter, AlertsAck } from './helpers';
import { StopMonitoringDialogs } from './StopMonitoring';
import { useMatchingAlertActions } from './useMatchingAlertActions';
import { useStopMonitoringAccess } from './useStopMonitoringAccess';

/** The list's filters, or those kept to one group. */
export type AlertGroupFilter = MonitoringAlertsQuery & ReturnType<typeof alertsFilter>;

/** What silences one group: acknowledge all, resolve all and stop monitoring. */
export function AlertGroupActions({
  name,
  total,
  filter,
  ackFilter,
}: {
  name: string;
  total: number;
  filter: AlertGroupFilter;
  ackFilter: AlertsAck;
}) {
  const { alert } = useDialogs();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const access = useStopMonitoringAccess();
  const actions = useMatchingAlertActions();
  const [finding, setFinding] = useState(false);
  const [targets, setTargets] = useState<AlertStopTargets | null>(null);

  async function stopMonitoring() {
    setFinding(true);
    try {
      const found = await fetchAlertStopTargets(filter);
      const usable = {
        host_ids: access.devices ? found.host_ids : [],
        entities: access.entities ? found.entities : [],
      };
      if (!usable.host_ids.length && !usable.entities.length) {
        void alert({
          title: 'Nothing to stop monitoring',
          message: 'These alerts are about no inventory device or collected item whose monitoring you may stop.',
        });
        return;
      }
      setTargets(usable);
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    } finally {
      setFinding(false);
    }
  }

  const offersAck = canWrite && ackFilter !== 'ack' && ackFilter !== 'resolved';
  const offersResolve = canWrite && ackFilter !== 'resolved';
  const offersStop = access.devices || access.entities;
  if (!offersAck && !offersResolve && !offersStop) return null;

  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', marginTop: '0.4rem' }}>
      {offersAck && (
        <BusyButton
          className="btn btn-sm btn-secondary"
          busy={actions.acking}
          aria-label={`Acknowledge all: ${name}`}
          onClick={() => void actions.ackAll(filter, ackFilter, total, name)}
        >
          Acknowledge all
        </BusyButton>
      )}
      {offersResolve && (
        <BusyButton
          className="btn btn-sm btn-secondary"
          busy={actions.resolving}
          aria-label={`Resolve all: ${name}`}
          onClick={() => void actions.resolveAll(filter, ackFilter, name)}
        >
          Resolve all
        </BusyButton>
      )}
      {offersStop && (
        <BusyButton
          className="btn btn-sm btn-ghost"
          busy={finding}
          aria-label={`Stop monitoring: ${name}`}
          onClick={() => void stopMonitoring()}
        >
          Stop monitoring
        </BusyButton>
      )}
      {targets && <StopMonitoringDialogs targets={targets} onClose={() => setTargets(null)} />}
    </div>
  );
}
