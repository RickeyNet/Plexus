import { useId, useState, type FormEvent } from 'react';

import { useAuthStatus } from '@/api/auth';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import {
  useAlertSuppressions,
  useCreateSuppression,
  useDeleteSuppression,
  type AlertSuppression,
  type SuppressionCreate,
} from '@/api/monitoring';
import {
  RECURRENCE_LABEL,
  WEEKDAYS,
  describeRecurrence,
  toggleWeekdayBit,
  type WindowRecurrence,
} from '@/api/maintenanceWindows';
import { formatBackendDateTime, toLocalInputValue } from '@/lib/datetime';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { canWriteFeature } from '@/lib/tabGating';

import { INACTIVE_OPACITY, suppressionStatus } from './helpers';
import { INTERFACE_METRIC_OPTIONS } from './interfaceRules';
import { ACI_METRIC_OPTIONS } from './aciMetrics';
import { BIGIP_METRIC_OPTIONS } from './bigipMetrics';
import { HYPERV_METRIC_OPTIONS } from './hypervMetrics';
import { VSPHERE_METRIC_OPTIONS } from './vsphereMetrics';
import { ScopeLabel } from './ScopeLabel';
import { SYSLOG_BUILTIN_METRICS, TRAP_BUILTIN_METRICS } from './syslogRules';

export function SuppressionsTab() {
  const { confirm, alert } = useDialogs();
  const suppressions = useAlertSuppressions();
  const deleteMut = useDeleteSuppression();
  const [showCreate, setShowCreate] = useState(false);
  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const deleting = usePendingKeys<number>();
  const now = new Date();

  async function handleDelete(s: AlertSuppression) {
    if (!(await confirm({ title: 'Delete alert suppression', message: `Delete suppression '${s.name}'?`, confirmLabel: 'Delete' }))) return;
    await deleting.run(s.id, async () => {
      try {
        await deleteMut.mutateAsync(s.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div>
      {canWrite && (
        <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
          <button className="btn btn-primary" onClick={() => setShowCreate(true)}>+ New Suppression</button>
        </div>
      )}

      {suppressions.error && !suppressions.data ? (
        <QueryError what="suppressions" query={suppressions} />
      ) : (
        suppressions.isPending && <LoadingState />
      )}
      {suppressions.data && (suppressions.data.length === 0 ? (
        <EmptyState message="No suppressions" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
          {suppressions.data.map((s) => {
            const status = suppressionStatus(s, now);
            // Only the description of an expired window is dimmed; its Delete button stays full strength.
            const dim = status.dim ? INACTIVE_OPACITY : 1;
            return (
              <div key={s.id} className="card card-sm">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem' }}>
                  <div style={{ opacity: dim }}>
                    <Badge tone={status.tone} size="sm">{status.label}</Badge>
                    <strong style={{ marginLeft: '0.4rem' }}>{s.name || 'Unnamed'}</strong>
                    <span className="text-muted" style={{ fontSize: '0.85em', marginLeft: '0.5rem' }}>
                      <ScopeLabel hostId={s.host_id} hostName={s.hostname} groupName={s.group_name} everything="Global" />
                      {` · ${s.metric ? `Metric: ${s.metric}` : 'All metrics'}`}
                    </span>
                  </div>
                  {canWrite && <DeleteButton busy={deleting.isPending(s.id)} onClick={() => void handleDelete(s)} />}
                </div>
                <div className="text-muted" style={{ marginTop: '0.3rem', fontSize: '0.85em', opacity: dim }}>
                  {formatBackendDateTime(s.starts_at)} - {formatBackendDateTime(s.ends_at)}
                  {describeRecurrence(s.recurrence, s.weekday_mask) && ` · Repeats ${describeRecurrence(s.recurrence, s.weekday_mask).toLowerCase()}`}
                  {s.reason && ` · Reason: ${s.reason}`}
                  {s.created_by && ` · By ${s.created_by}`}
                </div>
              </div>
            );
          })}
        </div>
      ))}

      {/* Mounted only while open: an empty form, and start and end times counted from now. */}
      {showCreate && <CreateSuppressionModal isOpen onClose={() => setShowCreate(false)} />}
    </div>
  );
}

/** A suppression drafted from one alert (the alert page's Suppress): its device and metric. */
export interface SuppressionDraft {
  name: string;
  hostId: number;
  hostname: string;
  metric: string;
}

export function CreateSuppressionModal({
  isOpen,
  onClose,
  initial,
}: {
  isOpen: boolean;
  onClose: () => void;
  /** Starts the form on one device and metric (the alert page). */
  initial?: SuppressionDraft;
}) {
  const formId = useId();
  const createMut = useCreateSuppression();
  // Kept mounted so a cancelled draft survives a reopen; only the query waits for the open.
  const groups = useInventoryGroupsFull(true, isOpen);
  const hosts = useHostOptions(isOpen);

  const now = new Date();
  const [name, setName] = useState(initial?.name ?? '');
  const [starts, setStarts] = useState(toLocalInputValue(now));
  const [ends, setEnds] = useState(toLocalInputValue(new Date(now.getTime() + 2 * 3600_000)));
  const [groupId, setGroupId] = useState('');
  const [hostId, setHostId] = useState(initial ? String(initial.hostId) : '');
  const [metric, setMetric] = useState(initial?.metric ?? '');
  const [reason, setReason] = useState('');
  const [recurrence, setRecurrence] = useState<WindowRecurrence>('none');
  const [weekdayMask, setWeekdayMask] = useState(0);
  const [startsError, setStartsError] = useState('');
  const [endsError, setEndsError] = useState('');
  const [saveError, setSaveError] = useState('');

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const startsDate = new Date(starts);
    const endsDate = new Date(ends);
    const startsErr = !starts ? 'Start time is required' : Number.isNaN(startsDate.getTime()) ? 'Invalid start time' : '';
    const endsErr = !ends
      ? 'End time is required'
      : Number.isNaN(endsDate.getTime())
        ? 'Invalid end time'
        : !startsErr && endsDate <= startsDate
          ? 'End time must be after the start time'
          : '';
    setStartsError(startsErr);
    setEndsError(endsErr);
    if (startsErr || endsErr) return;
    if (recurrence === 'weekly' && weekdayMask === 0) {
      setSaveError('Pick at least one weekday to repeat on');
      return;
    }
    // UTC as "YYYY-MM-DD HH:MM:SS": the server stores the text and compares
    // it as text with SQL datetime('now'), which has this form; an ISO
    // "...T...Z" would sort after it on the same day.
    const data: SuppressionCreate = {
      name: name.trim(),
      starts_at: startsDate.toISOString().replace('T', ' ').slice(0, 19),
      ends_at: endsDate.toISOString().replace('T', ' ').slice(0, 19),
      metric: metric || undefined,
      reason: reason.trim() || undefined,
      recurrence,
      weekday_mask: recurrence === 'weekly' ? weekdayMask : 0,
    };
    if (hostId) data.host_id = parseInt(hostId, 10);
    else if (groupId) data.group_id = parseInt(groupId, 10);

    createMut.mutate(data, {
      onSuccess: () => {
        setName(''); setReason(''); setHostId(''); setGroupId(''); setMetric('');
        onClose();
      },
      onError: (e) => { setSaveError((e as Error).message); },
    });
  }

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="Create Alert Suppression"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={createMut.isPending}>
            {createMut.isPending ? 'Creating…' : 'Create'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input id={`${formId}-name`} className="form-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Maintenance Window" required />
        </div>
        <div className="suppression-window-row" style={{ display: 'flex', gap: '0.5rem' }}>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-starts-at`}>Starts At</label>
            <input
              id={`${formId}-starts-at`}
              className="form-input"
              type="datetime-local"
              value={starts}
              onChange={(e) => { setStarts(e.target.value); setStartsError(''); setEndsError(''); }}
              aria-invalid={!!startsError}
            />
            <FieldError>{startsError}</FieldError>
          </div>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-ends-at`}>Ends At</label>
            <input
              id={`${formId}-ends-at`}
              className="form-input"
              type="datetime-local"
              value={ends}
              min={starts || undefined}
              onChange={(e) => { setEnds(e.target.value); setEndsError(''); }}
              aria-invalid={!!endsError}
              required
            />
            <FieldError>{endsError}</FieldError>
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-repeat`}>Repeat</label>
          <select
            id={`${formId}-repeat`}
            className="form-select"
            value={recurrence}
            onChange={(e) => setRecurrence(e.target.value as WindowRecurrence)}
            aria-describedby={`${formId}-repeat-help`}
          >
            {(Object.keys(RECURRENCE_LABEL) as WindowRecurrence[]).map((r) => (
              <option key={r} value={r}>{r === 'none' ? 'Does not repeat' : RECURRENCE_LABEL[r]}</option>
            ))}
          </select>
          <div className="form-help" id={`${formId}-repeat-help`}>
            A repeating suppression repeats the start and end above, at the same time of day, until deleted.
          </div>
        </div>
        {recurrence === 'weekly' && (
          <div className="form-group">
            <div className="form-label" id={`${formId}-weekdays`}>Weekdays</div>
            <div role="group" aria-labelledby={`${formId}-weekdays`} style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
              {WEEKDAYS.map((d) => {
                const on = !!(weekdayMask & d.bit);
                return (
                  <button
                    key={d.bit}
                    type="button"
                    className={`btn btn-sm ${on ? 'btn-primary' : 'btn-ghost'}`}
                    aria-pressed={on}
                    onClick={() => setWeekdayMask(toggleWeekdayBit(weekdayMask, d.bit))}
                  >
                    {d.short}
                  </button>
                );
              })}
            </div>
          </div>
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-scope-group`}>Scope: Group</label>
          <select id={`${formId}-scope-group`} className="form-select" value={groupId} onChange={(e) => setGroupId(e.target.value)}>
            <option value="">All Groups</option>
            {(groups.data ?? []).map((g) => (
              <option key={g.id} value={g.id}>{groupLabel(g)}</option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-scope-host`}>Scope: Device (overrides group)</label>
          <select id={`${formId}-scope-host`} className="form-select" value={hostId} onChange={(e) => setHostId(e.target.value)}>
            <option value="">All Devices</option>
            {/* The drafted device, named while the device list loads. */}
            {initial && !(hosts.data ?? []).some((h) => h.id === initial.hostId) && (
              <option value={initial.hostId}>{initial.hostname}</option>
            )}
            {(hosts.data ?? []).map((h) => (
              <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-metric`}>Metric (blank = all)</label>
          <select id={`${formId}-metric`} className="form-select" value={metric} onChange={(e) => setMetric(e.target.value)}>
            <option value="">All Metrics</option>
            {/* The alert's own metric, first (it may also be one of the choices below). */}
            {initial?.metric && (
              <option value={initial.metric}>{initial.metric} (this alert)</option>
            )}
            <option value="cpu">CPU</option>
            <option value="memory">Memory</option>
            <option value="interface_down">Interfaces Down (count per device)</option>
            <option value="interface_critical_down">Critical Interface Down</option>
            <option value="vpn_down">VPN Down</option>
            <option value="module_down">Hardware Module Down</option>
            <option value="power_supply_down">Power Supply Down</option>
            <option value="fan_down">Fan Down</option>
            <option value="temperature_alarm">Temperature Alarm</option>
            <option value="optic_level_alarm">Optic Light Level Alarm</option>
            <option value="poe_port_fault">PoE Port Fault</option>
            <option value="poe_supply_down">PoE Power Source Faulty</option>
            <option value="poe_budget_high">PoE Budget Near Full</option>
            <option value="bgp_peer_down">BGP Peer Down</option>
            <option value="ospf_neighbor_down">OSPF Neighbor Down</option>
            <option value="eigrp_neighbor_down">EIGRP Neighbor Down</option>
            <option value="isis_adjacency_down">IS-IS Adjacency Down</option>
            <option value="ip_sla_down">IP SLA Probe Failing</option>
            <option value="ha_peer_down">HA Unit / Member Down</option>
            <option value="ha_link_down">HA Link Down</option>
            <option value="fhrp_group_down">VRRP / HSRP Group Down</option>
            <option value="ha_role_change">HA Role Change</option>
            <option value="supervisor_redundancy">Single Supervisor in Dual-Supervisor Chassis</option>
            <option value="stp_root_change">STP Root Change</option>
            <option value="stp_topology_storm">STP Topology Change Storm</option>
            <option value="lacp_member_down">LACP Member Out of Bundle</option>
            <option value="lacp_bundle_degraded">Port-Channel at Last Member</option>
            <option value="device_restarted">Device Restarted (uptime)</option>
            <option value="route_churn">Route Churn</option>
            <option value="wireless_ap_down">Wireless AP Down</option>
            <option value="wireless_channel_util">Wireless Channel Utilization</option>
            <option value="wireless_ap_clients">Wireless AP Clients</option>
            <option value="dhcp_pool">DHCP Pool Utilization</option>
            <option value="ipam_subnet_full">IPAM Subnet Filling</option>
            <option value="ipam_ip_conflict">IPAM Address Conflict</option>
            <option value="ap_needs_location">AP Needs a Location (AP Planner)</option>
            <option value="cato_wan_down">Cato Socket WAN link down</option>
            <option value="cato_wan_links_down">Cato Socket WAN links down (count)</option>
            {/* A vSphere source's built-in alerts and rule alerts carry the metric they watch. */}
            {VSPHERE_METRIC_OPTIONS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            {HYPERV_METRIC_OPTIONS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            {BIGIP_METRIC_OPTIONS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            {ACI_METRIC_OPTIONS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            <option value="ups_on_battery">UPS On Battery</option>
            <option value="ups_battery">UPS Battery</option>
            <option value="ups_output">UPS Output Off / Bypass</option>
            <option value="ups_overload">UPS Overload</option>
            <option value="ups_fault">UPS / Power Strip Fault</option>
            <option value="ups_battery_temperature">UPS Battery Temperature</option>
            <option value="ups_communication">UPS Communication Lost</option>
            {SYSLOG_BUILTIN_METRICS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            {TRAP_BUILTIN_METRICS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            {/* The alerts of the alert rules on a per-interface metric: a suppression matches them by the rule's metric. */}
            <optgroup label="Per-interface alert rules">
              {INTERFACE_METRIC_OPTIONS.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </optgroup>
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-reason`}>Reason</label>
          <textarea id={`${formId}-reason`} className="form-input" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
      </form>
    </Modal>
  );
}
