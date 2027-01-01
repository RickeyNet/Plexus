import { useId, useMemo } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useWireless, type AccessPointState } from '@/api/wireless';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';
import { useParamFilter, useParamText } from '@/lib/useLinkedParam';

import { AccessPointDetailFromUrl } from './AccessPointHistoryModal';
import { AccessPointTable } from './AccessPointTable';
import {
  AP_CONTROLLER_PARAM,
  AP_SEARCH_PARAM,
  AP_STATE_FILTERS,
  AP_STATE_PARAM,
  VENDOR_LABELS,
  apStateCounts,
  filterAccessPoints,
  parseApState,
  utilizationTone,
} from './wireless';

// Monitoring -> Devices -> Wireless: the controllers Plexus reads (Cisco, Aruba, Ruckus
// and Extreme over SNMP, UniFi access points, Meraki organizations) with their totals, and every access point with
// its state, why it is down or busy, clients and channel use; a row opens the
// AP's detail (`?ap=<id>`). The filters live in the URL, so Back from a
// device page returns to the same list.
export function WirelessTab() {
  const fid = useId();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const query = useWireless();
  const [controllerParam, setControllerParam] = useParamFilter(AP_CONTROLLER_PARAM, (v) => (v ? v.slice(0, 100) : null));
  const [stateParam, setStateParam] = useParamFilter(AP_STATE_PARAM, parseApState);
  const [search, setSearch] = useParamText(AP_SEARCH_PARAM);
  const controller = controllerParam ?? '';
  const state: AccessPointState | '' = stateParam ?? '';
  const setController = (key: string) => setControllerParam(key || null);
  const setState = (key: AccessPointState | '') => setStateParam(key || null);

  const controllers = useMemo(() => query.data?.controllers ?? [], [query.data]);
  const aps = useMemo(() => query.data?.access_points ?? [], [query.data]);
  const ofController = useMemo(() => filterAccessPoints(aps, { controller, state: '', search: '' }), [aps, controller]);
  const counts = useMemo(() => apStateCounts(ofController), [ofController]);
  const shown = useMemo(() => filterAccessPoints(aps, { controller, state, search }), [aps, controller, state, search]);
  const settings = query.data?.settings;
  const threshold = settings?.util_threshold ?? 80;

  if (query.isError && !query.data) return <QueryError what="wireless access points" query={query} />;
  if (query.isPending) return <LoadingState />;

  return (
    <div className="stack stack-sm">
      <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
        Access points of Cisco, Aruba, Ruckus SmartZone and Extreme wireless controllers and Ubiquiti UniFi access
        points in the inventory, read over SNMP
        {settings ? ` every ${Math.round(settings.interval_seconds / 60)} minutes` : ''}, and of Meraki organizations at each
        collection. Alerts: an AP that was joined and is down, a radio at {threshold}% channel utilization or more
        {settings ? ` at ${settings.util_consecutive} reads in a row` : ''}
        {settings && settings.clients_threshold > 0 ? `, an AP with ${settings.clients_threshold} clients or more` : ''}.
      </p>
      {settings && !settings.enabled && (
        <Callout tone="info" title="Wireless reads are off">
          The controller reads and the wireless alerts are turned off in Settings &gt; Monitoring.
        </Callout>
      )}

      {controllers.length === 0 ? (
        <EmptyState
          message="No wireless controller yet"
          description="A host whose category is WLC, a Cisco WLC or Catalyst 9800 (IOS XE), an ArubaOS, Ruckus SmartZone or Extreme controller or a UniFi access point is asked for its access points by the monitoring poll; Meraki organizations list their MR access points after a collection."
        />
      ) : (
        <>
          <DataTable aria-label="Wireless controllers">
            <thead>
              <tr>
                <th>Controller</th>
                <th>Vendor</th>
                <th>Access points</th>
                <th>Down</th>
                <th>Clients</th>
                <th>Busiest radio</th>
                <th>Last read</th>
              </tr>
            </thead>
            <tbody>
              {controllers.map((c) => (
                <tr
                  key={c.key}
                  className="row-clickable"
                  aria-selected={controller === c.key}
                  {...clickableProps(() => setController(controller === c.key ? '' : c.key), { role: null })}
                >
                  <td onClick={(e) => e.stopPropagation()}>
                    <strong><DeviceLink hostId={c.host_id} name={c.name} /></strong>
                  </td>
                  <td>{VENDOR_LABELS[c.vendor] ?? (c.vendor || '-')}</td>
                  <td>{`${c.aps_joined} of ${c.aps_total} joined`}</td>
                  <td>{c.aps_down > 0 ? <Badge tone="danger" size="sm">{c.aps_down}</Badge> : 0}</td>
                  <td>{c.clients}</td>
                  <td>
                    {c.max_utilization != null ? (
                      <Badge tone={utilizationTone(c.max_utilization, threshold)} size="sm">{Math.round(c.max_utilization)}%</Badge>
                    ) : '-'}
                  </td>
                  <td title={c.message}>{formatBackendDateTime(c.read_at)}</td>
                </tr>
              ))}
            </tbody>
          </DataTable>

          <div className="toolbar" style={{ flexWrap: 'wrap' }}>
            <label className="text-muted" htmlFor={`${fid}-controller`}>Controller:</label>
            <select id={`${fid}-controller`} className="form-select" value={controller} onChange={(e) => setController(e.target.value)}>
              <option value="">All controllers</option>
              {controllers.map((c) => <option key={c.key} value={c.key}>{c.name}</option>)}
            </select>
            <div role="group" aria-label="Filter by state" style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
              {AP_STATE_FILTERS.map((f) => (
                <Badge key={f.key || 'all'} tone={state === f.key ? 'primary' : 'neutral'} pressed={state === f.key} onClick={() => setState(f.key)}>
                  {f.label} ({counts[f.key]})
                </Badge>
              ))}
            </div>
            <input
              className="form-input form-input-sm"
              type="search"
              aria-label="Search access points"
              placeholder="Name, MAC, model, location…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>

          {shown.length === 0 ? (
            <EmptyState message="No access point matches" description="Clear the search or pick another controller or state." />
          ) : (
            <AccessPointTable
              aps={shown}
              utilThreshold={threshold}
              clientsThreshold={settings?.clients_threshold}
              canWrite={canWrite}
              detailOutside
            />
          )}
          <AccessPointDetailFromUrl lookup={aps} limits={{ utilThreshold: threshold, clientsThreshold: settings?.clients_threshold }} />
        </>
      )}
    </div>
  );
}
