import { useLocation, useNavigate } from 'react-router';

import { useForgetAccessPoint, type AccessPoint } from '@/api/wireless';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { DeviceLink } from '@/components/DeviceLink';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { AccessPointDetailFromUrl } from './AccessPointHistoryModal';
import { formatUptime } from './helpers';
import { RowActions } from './ServiceMonitoringParts';
import { AP_PARAM, AP_STATE_LABELS, AP_STATE_TONES, apReasons, radioText, utilizationTone } from './wireless';

interface AccessPointTableProps {
  aps: AccessPoint[];
  /** The channel utilization alert threshold, for the radio tones. */
  utilThreshold: number;
  /** The client count alert threshold (0 or absent: none), for the reason lines. */
  clientsThreshold?: number;
  /** monitoring.write: forget an AP that left its controller. */
  canWrite: boolean;
  /** Hide the controller column (the device page lists one controller's). */
  hideController?: boolean;
  /** The page mounts the detail itself (`AccessPointDetailFromUrl`), so it opens while the filter hides every row. */
  detailOutside?: boolean;
}

// The AP list of Monitoring -> Devices -> Wireless and of a controller's device page:
// one row per AP with why it is down or busy; a click opens its detail, whose
// URL is the page's with `?ap=<id>` (Back closes it).
export function AccessPointTable({
  aps,
  utilThreshold,
  clientsThreshold,
  canWrite,
  hideController = false,
  detailOutside = false,
}: AccessPointTableProps) {
  const confirmDelete = useConfirmDelete();
  const forget = useForgetAccessPoint();
  const forgetting = usePendingKeys<number>();
  const navigate = useNavigate();
  const location = useLocation();
  const limits = { utilThreshold, clientsThreshold };

  function openDetail(ap: AccessPoint) {
    const params = new URLSearchParams(location.search);
    params.set(AP_PARAM, String(ap.id));
    void navigate({ pathname: location.pathname, search: `?${params.toString()}` });
  }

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
            <tr key={ap.id} className="row-clickable" {...clickableProps(() => openDetail(ap), { role: null })}>
              <td>
                <strong>{ap.name}</strong>
                <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>
                  {[ap.mac, ap.location || ap.network].filter(Boolean).join(' · ') || '-'}
                </div>
              </td>
              {!hideController && (
                <td onClick={(e) => e.stopPropagation()}>
                  <DeviceLink hostId={ap.host_id} name={ap.controller || '-'} />
                </td>
              )}
              <td>
                <Badge tone={AP_STATE_TONES[ap.state]} size="sm">{AP_STATE_LABELS[ap.state]}</Badge>
                {apReasons(ap, limits).map((line) => (
                  <div key={line} className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>{line}</div>
                ))}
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
      {!detailOutside && <AccessPointDetailFromUrl lookup={aps} limits={limits} />}
    </>
  );
}
