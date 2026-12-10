import { useState } from 'react';

import { useForgetAccessPoint, type AccessPoint } from '@/api/wireless';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { AccessPointHistoryModal } from './AccessPointHistoryModal';
import { formatUptime } from './helpers';
import { RowActions } from './ServiceMonitoringParts';
import { AP_STATE_LABELS, AP_STATE_TONES, radioText, stateDetail, utilizationTone } from './wireless';

interface AccessPointTableProps {
  aps: AccessPoint[];
  /** The channel utilization alert threshold, for the radio tones. */
  utilThreshold: number;
  /** monitoring.write: forget an AP that left its controller. */
  canWrite: boolean;
  /** Hide the controller column (the device page lists one controller's). */
  hideController?: boolean;
}

// The AP list of Monitoring -> Devices -> Wireless and of a controller's device page:
// one row per AP, a click opens its history.
export function AccessPointTable({ aps, utilThreshold, canWrite, hideController = false }: AccessPointTableProps) {
  const confirmDelete = useConfirmDelete();
  const forget = useForgetAccessPoint();
  const forgetting = usePendingKeys<number>();
  const [detail, setDetail] = useState<AccessPoint | null>(null);

  function handleForget(ap: AccessPoint) {
    return forgetting.run(ap.id, () =>
      confirmDelete('access point', ap.name, () => forget.mutateAsync(ap.id), 'Its history goes with it; a controller that lists it again brings it back.'),
    );
  }

  return (
    <>
      <DataTable aria-label="Access points">
        <thead>
          <tr>
            <th>Access point</th>
            {!hideController && <th>Controller</th>}
            <th>State</th>
            <th>Clients</th>
            <th>Radios</th>
            <th>Joined for</th>
            <th>Model</th>
            {canWrite && <th aria-label="Actions" />}
          </tr>
        </thead>
        <tbody>
          {aps.map((ap) => (
            <tr key={ap.id} className="row-clickable" {...clickableProps(() => setDetail(ap), { role: null })}>
              <td>
                <strong>{ap.name}</strong>
                <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                  {[ap.mac, ap.location || ap.network].filter(Boolean).join(' · ') || '-'}
                </div>
              </td>
              {!hideController && <td>{ap.controller || '-'}</td>}
              <td>
                <Badge tone={AP_STATE_TONES[ap.state]} size="sm">{AP_STATE_LABELS[ap.state]}</Badge>
                {stateDetail(ap) && <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>{stateDetail(ap)}</div>}
              </td>
              <td>{ap.clients ?? '-'}</td>
              <td>
                {ap.radios.length === 0
                  ? '-'
                  : ap.radios.map((r) => (
                      <div key={r.slot}>
                        <Badge
                          tone={utilizationTone(r.utilization, utilThreshold)}
                          size="sm"
                          title={r.enabled === false ? 'This radio is not transmitting: turned off, or not running' : undefined}
                        >
                          {radioText(r)}
                        </Badge>
                      </div>
                    ))}
              </td>
              <td>{ap.joined_seconds != null ? formatUptime(ap.joined_seconds) : '-'}</td>
              <td>{ap.model || '-'}</td>
              {canWrite && (
                <RowActions>
                  {ap.missing && (
                    <DeleteButton busy={forgetting.isPending(ap.id)} aria-label={`Forget access point ${ap.name}`}
                      onClick={() => void handleForget(ap)} />
                  )}
                </RowActions>
              )}
            </tr>
          ))}
        </tbody>
      </DataTable>
      {detail && <AccessPointHistoryModal ap={detail} utilThreshold={utilThreshold} onClose={() => setDetail(null)} />}
    </>
  );
}
