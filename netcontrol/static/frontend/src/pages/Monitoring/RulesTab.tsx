import { useId, useState, type FormEvent } from 'react';

import { useAuthStatus } from '@/api/auth';
import { SeverityBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useDialogs } from '@/components/DialogProvider-context';
import { groupLabel, useHostOptions, useInventoryGroupsFull } from '@/api/inventory';
import {
  useAlertRules,
  useCreateAlertRule,
  useDeleteAlertRule,
  useOpenAlertCountsByRule,
  useTestAlertRule,
  useUpdateAlertRule,
  type AlertRule,
  type AlertRuleCreate,
  type AlertRuleMatch,
  type AlertRuleType,
} from '@/api/monitoring';
import { useEscalationPolicies } from '@/api/escalation';
import { useNotificationChannels } from '@/api/settings';
import { parseBoundedInt } from '@/lib/numberInput';
import { useParamFilter } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { canWriteFeature } from '@/lib/tabGating';

import { INACTIVE_OPACITY, RULES_EDIT_PARAM, parseAlertId } from './helpers';
import {
  DAYS_TO_THRESHOLD_METRIC,
  DEFAULT_CAPACITY_THRESHOLD,
  INTERFACE_MATCH_MAX,
  INTERFACE_METRIC_OPTIONS,
  interfaceRuleFields,
  interfaceScopeText,
  isCapacityMetric,
  isInterfaceMetric,
} from './interfaceRules';
import { RuleAlertCount } from './RuleAlertCount';
import { useCustomMetricOptions } from './useCustomMetricOptions';
import { ACI_METRIC_OPTIONS } from './aciMetrics';
import { BIGIP_METRIC_OPTIONS } from './bigipMetrics';
import { HYPERV_METRIC_OPTIONS } from './hypervMetrics';
import { VSPHERE_METRIC_OPTIONS } from './vsphereMetrics';
import {
  ORDERED_OPERATORS,
  RULE_TEST_MAX_HOURS,
  RULE_TYPE_OPTIONS,
  conditionsPayload,
  groupDrafts,
  narrowScopeText,
  optionalNumber,
  ruleConditionText,
  scheduleText,
  type GroupDraft,
} from './ruleConditions';
import { CompoundConditionsFields, ScopeScheduleFields, type ScopeScheduleDraft } from './RuleExtraFields';
import { RuleTestResults } from './RuleTestResults';
import { ScopeLabel } from './ScopeLabel';

const METRIC_OPTIONS: { value: string; label: string }[] = [
  { value: 'cpu', label: 'CPU %' },
  { value: 'memory', label: 'Memory %' },
  { value: 'interface_down', label: 'Interfaces Down' },
  { value: 'vpn_down', label: 'VPN Tunnels Down' },
  { value: 'module_down', label: 'Hardware Modules Down' },
  { value: 'power_supply_down', label: 'Power Supplies Down' },
  { value: 'fan_down', label: 'Fans Down' },
  { value: 'temperature_alarm', label: 'Temperature Sensors in Alarm' },
  { value: 'optic_level_alarm', label: 'Optics Light Level in Alarm' },
  { value: 'sensor_temperature_max_c', label: 'Sensor temperature (°C, hottest sensor)' },
  { value: 'sensor_voltage_min_v', label: 'Sensor voltage (V, lowest sensor)' },
  { value: 'sensor_voltage_max_v', label: 'Sensor voltage (V, highest sensor)' },
  { value: 'sensor_current_max_a', label: 'Sensor current (A, highest sensor)' },
  { value: 'poe_port_fault', label: 'PoE Ports Faulty' },
  { value: 'poe_supply_down', label: 'PoE Power Sources Faulty' },
  { value: 'poe_budget_high', label: 'PoE Budgets Near Full' },
  { value: 'bgp_peer_down', label: 'BGP Peers Down' },
  { value: 'ospf_neighbor_down', label: 'OSPF Neighbors Down' },
  { value: 'eigrp_neighbor_down', label: 'EIGRP Neighbors Down' },
  { value: 'isis_adjacency_down', label: 'IS-IS Adjacencies Down' },
  { value: 'ip_sla_down', label: 'IP SLA Probes Failing' },
  { value: 'ip_sla_rtt_max_ms', label: 'IP SLA round-trip time (ms, slowest operation)' },
  { value: 'ip_sla_jitter_max_ms', label: 'IP SLA jitter (ms, highest operation)' },
  { value: 'ip_sla_loss_max_pct', label: 'IP SLA loss % (highest operation)' },
  { value: 'ip_sla_mos_min', label: 'IP SLA MOS (lowest operation)' },
  { value: 'ha_peer_down', label: 'HA Units / Members Down' },
  { value: 'ha_link_down', label: 'HA Links Down' },
  { value: 'fhrp_group_down', label: 'VRRP / HSRP Groups Down' },
  { value: 'stp_topology_changes', label: 'STP Topology Changes per Poll' },
  { value: 'stp_topology_storm', label: 'STP Instances in a Topology Change Storm' },
  { value: 'lacp_member_down', label: 'LACP Members Out of Their Bundle' },
  { value: 'lacp_bundle_degraded', label: 'Port-Channels at Their Last Member or None' },
  { value: 'qos_drop_pct_max', label: 'QoS Highest Class Drop % (not class-default)' },
  { value: 'qos_priority_drop_bps', label: 'QoS Priority Class Drops (bps)' },
  { value: 'route_count', label: 'Route Count' },
  { value: 'wireless_aps_down', label: 'Wireless APs Down (controller)' },
  { value: 'wireless_clients', label: 'Wireless Clients (controller)' },
  { value: 'wireless_max_channel_util', label: 'Wireless Busiest Channel Utilization %' },
  { value: 'dhcp_pool_max_utilization', label: 'DHCP Pool Utilization % (fullest pool, Cisco IOS)' },
  { value: 'uptime', label: 'Uptime (seconds)' },
  { value: 'cato_wan_links_down', label: 'Cato Socket WAN links down' },
  ...VSPHERE_METRIC_OPTIONS,
  ...HYPERV_METRIC_OPTIONS,
  ...BIGIP_METRIC_OPTIONS,
  ...ACI_METRIC_OPTIONS,
  { value: 'ups_battery_capacity_pct', label: 'UPS battery capacity %' },
  { value: 'ups_runtime_minutes', label: 'UPS runtime left (minutes)' },
  { value: 'ups_output_load_pct', label: 'UPS output load %' },
  { value: 'ups_input_voltage_v', label: 'UPS input voltage (V)' },
  { value: 'ups_input_frequency_hz', label: 'UPS input frequency (Hz)' },
  { value: 'ups_output_voltage_v', label: 'UPS output voltage (V)' },
  { value: 'ups_battery_temperature_c', label: 'UPS battery temperature (°C)' },
  { value: 'ups_probe_temperature_c', label: 'UPS probe temperature (°C)' },
  { value: 'ups_input_power_w', label: 'UPS / power strip input power (W)' },
  { value: 'ups_outlet_power_max_w', label: 'Power strip outlet power (W, highest outlet)' },
  { value: 'fw_disk_used_pct', label: 'Firewall disk used % (fullest file system)' },
  { value: 'fw_temperature_c', label: 'Firewall temperature (°C, hottest sensor)' },
  { value: 'fw_pf_states', label: 'Firewall state table entries' },
  { value: 'fw_pf_states_pct', label: 'Firewall state table % of its limit' },
  { value: 'fw_load_avg_1m', label: 'Firewall load average (1 min)' },
];
const OPERATOR_OPTIONS = ['>=', '>', '<=', '<', '==', '!='];
const SEVERITY_OPTIONS: { value: string; label: string }[] = [
  { value: 'warning', label: 'Warning' },
  { value: 'critical', label: 'Critical' },
];

function parseChannelIds(raw?: string | null): string[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) return parsed.map((x) => String(x));
  } catch {
    return raw.split(',').map((s) => s.trim()).filter(Boolean);
  }
  return [];
}

export function RulesTab() {
  const { confirm, alert } = useDialogs();
  const rules = useAlertRules();
  // The open alerts each rule raised, each a link to the Alerts list filtered to them.
  const openCounts = useOpenAlertCountsByRule();
  const deleteMut = useDeleteAlertRule();
  const updateMut = useUpdateAlertRule();
  // Not live: the list shows channel names only, so the delivery-stats poll is not needed.
  const channelsQuery = useNotificationChannels(true, false);
  const channelName = new Map<string, string>(
    (channelsQuery.data?.channels ?? []).map((c) => [c.id, c.name || c.id]),
  );
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<AlertRule | null>(null);
  // `?rule=<id>` (an alert page's rule link) opens that rule's editor once the rules load.
  const [linkedId, setLinkedId] = useParamFilter(RULES_EDIT_PARAM, parseAlertId);
  const linked = linkedId != null && !editing && !creating ? (rules.data?.find((r) => r.id === linkedId) ?? null) : null;
  const shown = editing ?? linked;
  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const toggling = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();

  function toggleEnabled(r: AlertRule) {
    return toggling.run(r.id, async () => {
      try {
        await updateMut.mutateAsync({ id: r.id, data: { enabled: !r.enabled } });
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  async function handleDelete(r: AlertRule) {
    if (!(await confirm({ title: 'Delete alert rule', message: `Delete rule '${r.name}'?`, confirmLabel: 'Delete' }))) return;
    await deleting.run(r.id, async () => {
      try {
        await deleteMut.mutateAsync(r.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div>
      {canWrite && (
        <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
          <button className="btn btn-primary" onClick={() => setCreating(true)}>+ New Rule</button>
        </div>
      )}

      {rules.error && !rules.data ? (
        <QueryError what="alert rules" query={rules} />
      ) : (
        rules.isPending && <LoadingState />
      )}
      {rules.data && (rules.data.length === 0 ? (
        <EmptyState message="No alert rules defined" />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
          {rules.data.map((r) => {
            // Only the description of a disabled rule is dimmed; its buttons stay full strength.
            const dim = r.enabled ? 1 : INACTIVE_OPACITY;
            return (
              <div key={r.id} className="card card-sm">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem' }}>
                  <div style={{ opacity: dim }}>
                    <SeverityBadge severity={r.severity} />
                    <strong style={{ marginLeft: '0.4rem' }}>{r.name || 'Unnamed'}</strong>
                    <span className="text-muted" style={{ fontSize: '0.85em', marginLeft: '0.5rem' }}>
                      {ruleConditionText(r)}
                    </span>
                    {!r.enabled && <span className="text-muted" style={{ fontSize: '0.75em', marginLeft: '0.3rem' }}>(disabled)</span>}
                  </div>
                  <div style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
                    <span style={{ fontSize: '0.85em', marginRight: '0.4rem', whiteSpace: 'nowrap' }}>
                      <RuleAlertCount counts={openCounts} rule={{ ruleId: r.id }} name={r.name} />
                    </span>
                    {canWrite && (
                      <>
                        <button className="btn btn-sm btn-secondary" onClick={() => setEditing(r)}>Edit</button>
                        <BusyButton className="btn btn-sm btn-secondary" busy={toggling.isPending(r.id)} onClick={() => void toggleEnabled(r)}>
                          {r.enabled ? 'Disable' : 'Enable'}
                        </BusyButton>
                        <DeleteButton busy={deleting.isPending(r.id)} onClick={() => void handleDelete(r)} />
                      </>
                    )}
                  </div>
                </div>
                <div className="text-muted" style={{ marginTop: '0.3rem', fontSize: '0.85em', opacity: dim }}>
                  <ScopeLabel hostId={r.host_id} hostName={r.hostname} groupName={r.group_name} everything="All devices" />
                  {narrowScopeText(r) && ` · ${narrowScopeText(r)}`}
                  {interfaceScopeText(r)}
                  {scheduleText(r) && ` · Active ${scheduleText(r)}`}
                  {r.metric === DAYS_TO_THRESHOLD_METRIC &&
                    ` · Days until ${r.capacity_threshold_pct ?? DEFAULT_CAPACITY_THRESHOLD}% utilization`}
                  {isCapacityMetric(r.metric) && ' · Checked once a day'}
                  {!isCapacityMetric(r.metric) && (r.consecutive ?? 1) > 1 && ` · After ${r.consecutive} polls in a row`}
                  {(r.duration_minutes ?? 0) > 0 && ` · Held for ${r.duration_minutes}m`}
                  {` · Cooldown: ${r.cooldown_minutes}m`}
                  {r.escalate_after_minutes > 0 && ` · Escalate to ${r.escalate_to} after ${r.escalate_after_minutes}m`}
                  {(() => {
                    const ids = parseChannelIds(r.channel_ids);
                    const names = ids.map((id) => channelName.get(id) ?? id);
                    return ` · Notify: ${names.length ? names.join(', ') : 'default channels'}`;
                  })()}
                  {r.description && <><br />{r.description}</>}
                </div>
              </div>
            );
          })}
        </div>
      ))}

      {/* Mounted only while open: the form's inventory and channel queries
          should not run behind a closed modal. */}
      {(creating || shown) && (
        <RuleFormModal
          key={shown?.id ?? 'new'}
          rule={shown}
          onClose={() => {
            setEditing(null);
            setCreating(false);
            if (linkedId != null) setLinkedId(null);
          }}
        />
      )}
    </div>
  );
}

// Create (rule == null) or edit (rule set) an alert rule. The parent mounts it
// per open, keyed by rule, so the form starts from the rule each time.
export function RuleFormModal({ rule, onClose }: { rule: AlertRule | null; onClose: () => void }) {
  const formId = useId();
  const [saveError, setSaveError] = useState('');
  const createMut = useCreateAlertRule();
  const updateMut = useUpdateAlertRule();
  const groups = useInventoryGroupsFull(true);
  const hosts = useHostOptions();
  // Not live: the form shows channel names only.
  const channelsQuery = useNotificationChannels(true, false);
  const channels = channelsQuery.data?.channels ?? [];
  const [name, setName] = useState(rule?.name ?? '');
  const [metric, setMetric] = useState(rule?.metric ?? 'cpu');
  const [operator, setOperator] = useState(rule?.operator ?? '>=');
  const [value, setValue] = useState(rule ? String(rule.value) : '90');
  const [severity, setSeverity] = useState(rule?.severity ?? 'warning');
  const [consecutive, setConsecutive] = useState(String(rule?.consecutive ?? 1));
  const [cooldown, setCooldown] = useState(rule ? String(rule.cooldown_minutes) : '15');
  const [escalateAfter, setEscalateAfter] = useState(rule ? String(rule.escalate_after_minutes) : '0');
  const [groupId, setGroupId] = useState(
    rule && rule.host_id == null && rule.group_id != null ? String(rule.group_id) : '',
  );
  const [hostId, setHostId] = useState(rule?.host_id != null ? String(rule.host_id) : '');
  const [description, setDescription] = useState(rule?.description ?? '');
  const [channelIds, setChannelIds] = useState<string[]>(() => parseChannelIds(rule?.channel_ids));
  const policies = useEscalationPolicies().data?.policies ?? [];
  const defaultPolicy = policies.find((p) => p.is_default);
  const [policyId, setPolicyId] = useState(rule?.escalation_policy_id != null ? String(rule.escalation_policy_id) : '');
  const [ifScope, setIfScope] = useState(rule?.interface_scope === 'critical' ? 'critical' : 'all');
  const [ifMatch, setIfMatch] = useState(rule?.interface_match ?? '');
  const [capacityThreshold, setCapacityThreshold] = useState(
    String(rule?.capacity_threshold_pct ?? DEFAULT_CAPACITY_THRESHOLD),
  );
  const [ruleType, setRuleType] = useState<AlertRuleType>(rule?.rule_type ?? 'threshold');
  const [criticalValue, setCriticalValue] = useState(rule?.critical_value != null ? String(rule.critical_value) : '');
  const [resetValue, setResetValue] = useState(rule?.reset_value != null ? String(rule.reset_value) : '');
  const [duration, setDuration] = useState(String(rule?.duration_minutes ?? 0));
  const [conditionMatch, setConditionMatch] = useState<AlertRuleMatch>(rule?.conditions?.match ?? 'all');
  const [groupsDraft, setGroupsDraft] = useState<GroupDraft[]>(() => groupDrafts(rule?.conditions));
  const [scopeSchedule, setScopeSchedule] = useState<ScopeScheduleDraft>({
    siteId: rule?.site_id != null ? String(rule.site_id) : '',
    tagId: rule?.tag_id != null ? String(rule.tag_id) : '',
    deviceType: rule?.device_type ?? '',
    days: rule?.schedule_days ?? 0,
    start: rule?.schedule_start ?? '',
    end: rule?.schedule_end ?? '',
    timeZone: rule?.schedule_time_zone ?? '',
  });
  const [testHours, setTestHours] = useState('24');
  const testMut = useTestAlertRule();

  // The metrics of the custom OID profiles and REST pollers (custom_<metric_name>) after the built-in ones.
  const customMetrics = useCustomMetricOptions();
  const allMetricOptions = [...METRIC_OPTIONS, ...customMetrics];
  // A rule made through the API can carry a value the lists below do not offer; keep it selectable.
  const metricOptions =
    allMetricOptions.some((o) => o.value === metric) || isInterfaceMetric(metric)
      ? allMetricOptions
      : [...allMetricOptions, { value: metric, label: metric }];
  const perInterface = isInterfaceMetric(metric);
  const daily = isCapacityMetric(metric);
  const toThreshold = metric === DAYS_TO_THRESHOLD_METRIC;

  // Days left are alerted when low, a percentage when high: the operator follows.
  function chooseMetric(next: string) {
    if (next === DAYS_TO_THRESHOLD_METRIC) {
      setOperator('<=');
      setValue('30');
    } else if (metric === DAYS_TO_THRESHOLD_METRIC) {
      setOperator('>=');
      setValue('90');
    }
    setMetric(next);
  }
  const severityOptions = SEVERITY_OPTIONS.some((o) => o.value === severity)
    ? SEVERITY_OPTIONS
    : [...SEVERITY_OPTIONS, { value: severity, label: severity }];
  const operatorOptions = OPERATOR_OPTIONS.includes(operator) ? OPERATOR_OPTIONS : [...OPERATOR_OPTIONS, operator];
  // A per-interface rule is a plain threshold; a no-data rule has no value or levels.
  const noData = !perInterface && ruleType === 'no_data';
  // Compound conditions: a whole-device rule that judges a value (not a no-data rule).
  const compoundAllowed = !perInterface && !noData;
  const compound = compoundAllowed && groupsDraft.length > 0;
  // A compound rule resolves when the whole condition is false: it has no reset level.
  const levels = !perInterface && !noData && ORDERED_OPERATORS.includes(operator);

  function conditionFields(): Pick<
    AlertRuleCreate,
    'rule_type' | 'critical_value' | 'reset_value' | 'duration_minutes' | 'conditions'
  > {
    return {
      rule_type: perInterface ? 'threshold' : ruleType,
      critical_value: levels ? optionalNumber(criticalValue) : null,
      reset_value: levels && !compound ? optionalNumber(resetValue) : null,
      duration_minutes: perInterface ? 0 : parseBoundedInt(duration, 0, 10080, 0),
      conditions: compound ? conditionsPayload(conditionMatch, groupsDraft) : null,
    };
  }

  function scopeScheduleFields(): Pick<
    AlertRuleCreate,
    'site_id' | 'tag_id' | 'device_type' | 'schedule_days' | 'schedule_start' | 'schedule_end' | 'schedule_time_zone'
  > {
    return {
      site_id: scopeSchedule.siteId ? parseInt(scopeSchedule.siteId, 10) : null,
      tag_id: scopeSchedule.tagId ? parseInt(scopeSchedule.tagId, 10) : null,
      device_type: scopeSchedule.deviceType,
      schedule_days: scopeSchedule.days,
      schedule_start: scopeSchedule.start,
      schedule_end: scopeSchedule.end,
      schedule_time_zone: scopeSchedule.timeZone.trim(),
    };
  }

  function handleTest() {
    setSaveError('');
    testMut.mutate(
      {
        name: name.trim() || 'test',
        metric,
        operator,
        value: parseFloat(value) || 0,
        severity,
        consecutive: parseBoundedInt(consecutive, 1, 100, 1),
        cooldown_minutes: 0,
        escalate_after_minutes: 0,
        host_id: hostId ? parseInt(hostId, 10) : null,
        group_id: !hostId && groupId ? parseInt(groupId, 10) : null,
        hours: parseBoundedInt(testHours, 1, RULE_TEST_MAX_HOURS, 24),
        ...conditionFields(),
        ...scopeScheduleFields(),
      },
      { onError: (err: Error) => { setSaveError(err.message); } },
    );
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSaveError('');
    const data: AlertRuleCreate = {
      name: name.trim(),
      metric,
      operator,
      value: parseFloat(value) || 0,
      severity,
      consecutive: daily ? 1 : parseBoundedInt(consecutive, 1, 100, 1),
      capacity_threshold_pct: toThreshold ? (optionalNumber(capacityThreshold) ?? DEFAULT_CAPACITY_THRESHOLD) : null,
      cooldown_minutes: parseBoundedInt(cooldown, 0, 1440, 15),
      escalate_after_minutes: parseBoundedInt(escalateAfter, 0, 1440, 0),
      escalate_to: rule?.escalate_to || 'critical',
      description: description.trim(),
      ...interfaceRuleFields(metric, ifScope, ifMatch),
      ...conditionFields(),
      ...scopeScheduleFields(),
    };
    const onError = (err: Error) => { setSaveError(err.message); };
    if (rule) {
      // An edit sends every field, so a cleared scope or channel list is saved too.
      data.host_id = hostId ? parseInt(hostId, 10) : null;
      data.group_id = !hostId && groupId ? parseInt(groupId, 10) : null;
      data.channel_ids = channelIds;
      data.escalation_policy_id = policyId ? parseInt(policyId, 10) : null;
      updateMut.mutate({ id: rule.id, data }, { onSuccess: onClose, onError });
      return;
    }
    if (hostId) data.host_id = parseInt(hostId, 10);
    else if (groupId) data.group_id = parseInt(groupId, 10);
    if (channelIds.length) data.channel_ids = channelIds;
    if (policyId) data.escalation_policy_id = parseInt(policyId, 10);
    createMut.mutate(data, { onSuccess: onClose, onError });
  }

  const pending = createMut.isPending || updateMut.isPending;

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={rule ? 'Edit Alert Rule' : 'Create Alert Rule'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>Cancel</button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={pending}>
            {pending ? 'Saving…' : rule ? 'Save' : 'Create'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-name`}>Name</label>
          <input id={`${formId}-name`} className="form-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. High CPU Warning" required />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-metric`}>Metric</label>
          <select id={`${formId}-metric`} className="form-select" value={metric} onChange={(e) => chooseMetric(e.target.value)}>
            <optgroup label="Device metrics">
              {metricOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </optgroup>
            <optgroup label="Per-interface metrics (one alert per interface)">
              {INTERFACE_METRIC_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </optgroup>
          </select>
        </div>
        {perInterface && (
          <>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              <div className="form-group" style={{ flex: '1 1 10rem' }}>
                <label className="form-label" htmlFor={`${formId}-if-scope`}>Interfaces</label>
                <select id={`${formId}-if-scope`} className="form-select" value={ifScope} onChange={(e) => setIfScope(e.target.value)}>
                  <option value="all">All interfaces</option>
                  <option value="critical">Critical interfaces only</option>
                </select>
              </div>
              <div className="form-group" style={{ flex: '1 1 10rem' }}>
                <label className="form-label" htmlFor={`${formId}-if-match`}>Name matches (optional)</label>
                <input
                  id={`${formId}-if-match`}
                  className="form-input"
                  value={ifMatch}
                  maxLength={INTERFACE_MATCH_MAX}
                  onChange={(e) => setIfMatch(e.target.value)}
                  placeholder="e.g. Te*"
                  aria-describedby={`${formId}-if-match-help`}
                />
                <div className="form-help" id={`${formId}-if-match-help`}>
                  Glob over the interface name, any case: * any text, ? one character (Gi1/0/4?).
                </div>
              </div>
            </div>
            <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '-0.4rem', marginBottom: '0.6rem' }}>
              One alert per interface, at most 25 per device and rule, then one summary alert.{' '}
              {daily
                ? 'Checked once a day from the stored history, without polling. Too little history raises nothing; the active schedule does not apply.'
                : 'Rates need two polls. Interface down: use >= 1. Admin-down interfaces never count as down.'}
            </div>
            {toThreshold && (
              <div className="form-group">
                <label className="form-label" htmlFor={`${formId}-capacity-threshold`}>Utilization threshold (%)</label>
                <input
                  id={`${formId}-capacity-threshold`}
                  className="form-input"
                  type="number"
                  step="any"
                  min="1"
                  max="1000"
                  required
                  value={capacityThreshold}
                  onChange={(e) => setCapacityThreshold(e.target.value)}
                  aria-describedby={`${formId}-capacity-threshold-help`}
                />
                <div className="form-help" id={`${formId}-capacity-threshold-help`}>
                  The value below is the days left until this utilization, as Monitoring &gt; Capacity estimates it.
                </div>
              </div>
            )}
          </>
        )}
        {!perInterface && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-rule-type`}>Fires on</label>
            <select id={`${formId}-rule-type`} className="form-select" value={ruleType} onChange={(e) => setRuleType(e.target.value as AlertRuleType)}>
              {RULE_TYPE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </div>
        )}
        {!noData && (
        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-operator`}>Operator</label>
            <select id={`${formId}-operator`} className="form-select" value={operator} onChange={(e) => setOperator(e.target.value)}>
              {operatorOptions.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          </div>
          <div className="form-group" style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-value`}>Value</label>
            <input id={`${formId}-value`} className="form-input" type="number" step="any" value={value} onChange={(e) => setValue(e.target.value)} />
          </div>
        </div>
        )}
        {levels && (
          <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
            <div className="form-group" style={{ flex: '1 1 8rem' }}>
              <label className="form-label" htmlFor={`${formId}-critical`}>Critical level (optional)</label>
              <input id={`${formId}-critical`} className="form-input" type="number" step="any" value={criticalValue} onChange={(e) => setCriticalValue(e.target.value)} />
            </div>
            <div className="form-group" style={{ flex: '1 1 8rem' }}>
              <label className="form-label" htmlFor={`${formId}-reset`}>Reset level (optional)</label>
              <input
                id={`${formId}-reset`}
                className="form-input"
                type="number"
                step="any"
                value={compound ? '' : resetValue}
                disabled={compound}
                onChange={(e) => setResetValue(e.target.value)}
                aria-describedby={compound ? `${formId}-reset-help` : undefined}
              />
              {compound && (
                <div className="form-help" id={`${formId}-reset-help`}>
                  A rule with more conditions resolves when the whole condition is false.
                </div>
              )}
            </div>
          </div>
        )}
        {compoundAllowed && (
          <CompoundConditionsFields
            formId={formId}
            match={conditionMatch}
            onMatch={setConditionMatch}
            groups={groupsDraft}
            onGroups={setGroupsDraft}
            metricOptions={metricOptions}
          />
        )}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-severity`}>Severity</label>
          <select id={`${formId}-severity`} className="form-select" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            {severityOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
        <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
          {!daily && (
            <div className="form-group" style={{ flex: '1 1 8rem' }}>
              <label className="form-label" htmlFor={`${formId}-consecutive`}>Polls in a row</label>
              <input id={`${formId}-consecutive`} className="form-input" type="number" min="1" max="100" value={consecutive} onChange={(e) => setConsecutive(e.target.value)} />
            </div>
          )}
          {!perInterface && (
            <div className="form-group" style={{ flex: '1 1 8rem' }}>
              <label className="form-label" htmlFor={`${formId}-duration`}>Held for (min)</label>
              <input id={`${formId}-duration`} className="form-input" type="number" min="0" max="10080" value={duration} onChange={(e) => setDuration(e.target.value)} />
            </div>
          )}
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={`${formId}-cooldown`}>Cooldown (min, 0=off)</label>
            <input id={`${formId}-cooldown`} className="form-input" type="number" min="0" max="1440" value={cooldown} onChange={(e) => setCooldown(e.target.value)} />
          </div>
          <div className="form-group" style={{ flex: '1 1 8rem' }}>
            <label className="form-label" htmlFor={`${formId}-escalate-after`}>Escalate After (min, 0=global)</label>
            <input id={`${formId}-escalate-after`} className="form-input" type="number" min="0" max="1440" value={escalateAfter} onChange={(e) => setEscalateAfter(e.target.value)} />
          </div>
        </div>
        <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '-0.4rem', marginBottom: '0.6rem' }}>
          The rule fires when its condition holds at that many polls in a row and for the minutes held (0: no
          wait), and resolves at the first poll that reads it gone, or, with a reset level, back past it. Past
          the critical level the alert is raised to critical. An alert back within the cooldown reopens without
          a new notification. An unacknowledged alert escalates after this wait (0: the global wait in
          Settings &gt; Monitoring).
        </div>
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
            {(hosts.data ?? []).map((h) => (
              <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>
            ))}
          </select>
        </div>
        <ScopeScheduleFields formId={formId} draft={scopeSchedule} onChange={setScopeSchedule} />
        <div className="form-group">
          <span className="form-label" id={`${formId}-channels`}>Notification Channels</span>
          {channels.length === 0 ? (
            <div className="text-muted" style={{ fontSize: '0.82em' }}>
              No channels configured. Add them under Settings → Notifications. Until then, alerts
              only appear in-app.
            </div>
          ) : (
            <>
              <div
                role="group"
                aria-labelledby={`${formId}-channels`}
                style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}
              >
                {channels.map((c) => (
                  <label key={c.id} style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.88em' }}>
                    <input
                      type="checkbox"
                      checked={channelIds.includes(c.id)}
                      onChange={(e) =>
                        setChannelIds((prev) =>
                          e.target.checked ? [...prev, c.id] : prev.filter((x) => x !== c.id),
                        )
                      }
                    />
                    <span>
                      {c.name || c.id}{' '}
                      <span className="text-muted">({c.type}{c.enabled ? '' : ', disabled'})</span>
                    </span>
                  </label>
                ))}
              </div>
              <div className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.25rem' }}>
                Leave all unchecked to use the default channel set from Settings → Notifications.
              </div>
            </>
          )}
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-policy`}>Escalation policy</label>
          <select id={`${formId}-policy`} className="form-select" value={policyId} onChange={(e) => setPolicyId(e.target.value)}>
            <option value="">{defaultPolicy ? `Default (${defaultPolicy.name})` : 'Default (none set)'}</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>{p.name}{p.enabled ? '' : ' (disabled)'}</option>
            ))}
          </select>
          <div className="text-muted" style={{ fontSize: '0.78em', marginTop: '0.25rem' }}>
            Who else hears about an alert, and when, while nobody acknowledges it. Policies are set
            under Settings → Notifications.
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-description`}>Description</label>
          <textarea id={`${formId}-description`} className="form-input" rows={2} value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
        {!perInterface && (
          <>
            <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-end', flexWrap: 'wrap' }}>
              <div className="form-group" style={{ flex: '0 1 10rem' }}>
                <label className="form-label" htmlFor={`${formId}-test-hours`}>Test over the last (hours)</label>
                <input id={`${formId}-test-hours`} className="form-input" type="number" min="1" max={RULE_TEST_MAX_HOURS} value={testHours} onChange={(e) => setTestHours(e.target.value)} />
              </div>
              <div className="form-group">
                <BusyButton type="button" className="btn btn-secondary" busy={testMut.isPending} onClick={handleTest}>
                  Test rule
                </BusyButton>
              </div>
            </div>
            {testMut.data && <RuleTestResults result={testMut.data} />}
          </>
        )}
      </form>
    </Modal>
  );
}

