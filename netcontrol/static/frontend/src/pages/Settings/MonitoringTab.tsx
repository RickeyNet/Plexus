import { useId, useState } from 'react';

import {
  MonitoringConfig,
  useMonitoringConfig,
  useRunMonitoringPoll,
  useUpdateMonitoringConfig,
} from '@/api/settings';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Disclosure } from '@/components/Disclosure';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';

import { HARD_MIN_POLL_INTERVAL } from '@/lib/pollInterval';

import { CheckboxField, NumberField, SettingList, TextField } from './FormFields';
import { SkipTypesField } from './SkipTypesField';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

type NumKey = {
  [K in keyof MonitoringConfig]: MonitoringConfig[K] extends number ? K : never;
}[keyof MonitoringConfig];
type BoolKey = {
  [K in keyof MonitoringConfig]: MonitoringConfig[K] extends boolean ? K : never;
}[keyof MonitoringConfig];

export function MonitoringTab() {
  const query = useMonitoringConfig();
  const update = useUpdateMonitoringConfig();
  const runNow = useRunMonitoringPoll();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);
  const fid = useId();

  if (!draft) {
    if (query.isError)
      return (
        <QueryError what="monitoring config" query={query} />
      );
    return <LoadingState />;
  }

  const num = (label: string, key: NumKey, min: number, help?: string, max?: number) => (
    <NumberField
      label={label}
      value={draft[key]}
      min={min}
      max={max}
      help={help}
      onChange={(v) => setDraft({ ...draft, [key]: v })}
    />
  );

  const check = (label: string, key: BoolKey) => (
    <CheckboxField
      label={label}
      checked={draft[key]}
      onChange={(v) => setDraft({ ...draft, [key]: v })}
    />
  );

  const onOff = (on: boolean) => <Badge tone={on ? 'success' : 'neutral'}>{on ? 'On' : 'Off'}</Badge>;
  const onOffText = (on: boolean) => (on ? 'on' : 'off');

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({ kind: 'success', message: 'Monitoring configuration saved' });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save monitoring config: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <div className="stack">
        <SectionCard title="Polling" description="How often hosts are read and how long raw results are kept.">
          <SettingList>
            {check('Enabled', 'enabled')}
            {num(
              'Interval (s)',
              'interval_seconds',
              draft.min_interval_seconds,
              'Time between polls of a host with no interval of its own or of its group.',
            )}
            {num(
              'Minimum interval (s)',
              'min_interval_seconds',
              HARD_MIN_POLL_INTERVAL,
              "No poll interval can be set below this: the global one, a group's or a host's (30 to 86400). A stored one under it is polled at this.",
            )}
            {num(
              'Status poll interval (s)',
              'status_poll_interval_seconds',
              0,
              'Time between status polls: a ping and the interface up/down state of every device this server polls. A change polls the device in full at once, so a device down is reported within "Host down after" status polls. 0 turns it off; 10 to 3600.',
              3600,
            )}
            {num(
              'Source status interval (s)',
              'source_status_interval_seconds',
              0,
              'Time between status-only reads of each topology source (Meraki, Cato, AWS, Azure): device, uplink and tunnel states between full collections. 0 turns them off; saved no lower than the minimum interval. A source can set its own.',
            )}
            {num('Retention (days)', 'retention_days', 1, 'Raw poll results older than this are purged.')}
            {num(
              'Syslog and trap retention (days)',
              'event_retention_days',
              1,
              'Received syslog messages and SNMP traps (Monitoring > Events) older than this are purged (1 to 3650). Longer periods use more disk.',
              3650,
            )}
            {num(
              'Devices polled at once',
              'poll_concurrency',
              1,
              'How many devices a sweep polls at the same time (1 to 256). Raise it when System health shows sweeps longer than the interval. A raise applies to SSH reads after a restart.',
              256,
            )}
            {num(
              'Device poll timeout (s)',
              'per_host_timeout_seconds',
              5,
              "The longest one device's poll may take before it is stored as a failed poll (5 to 3600).",
              3600,
            )}
          </SettingList>
        </SectionCard>

        <SectionCard
          title="Interfaces left out"
          description="Interfaces these rules match are not monitored: no traffic, errors, history or alerts. An interface's own choice on the device page overrides them."
        >
          <SettingList>
            <SkipTypesField
              key={(query.data?.interface_skip_types ?? []).join(',')}
              value={draft.interface_skip_types ?? []}
              onChange={(v) => setDraft({ ...draft, interface_skip_types: v })}
            />
            <TextField
              label="Name or alias pattern"
              value={draft.interface_skip_name_pattern ?? ''}
              onChange={(v) => setDraft({ ...draft, interface_skip_name_pattern: v })}
              placeholder="^(Null|Loopback)"
              help="A regular expression matched anywhere in the interface name or alias (at most 256 characters). Empty: none."
              wide
            />
          </SettingList>
        </SectionCard>

        <SectionCard title="Thresholds">
          <SettingList>
            {num('CPU threshold (%)', 'cpu_threshold', 0, 'Alert when CPU use goes above this.')}
            {num('Memory threshold (%)', 'memory_threshold', 0, 'Alert when memory use goes above this.')}
          </SettingList>
        </SectionCard>

        <SectionCard title="Alerting and escalation">
          <SettingList>
            {num(
              'Cooldown (min)',
              'default_cooldown_minutes',
              0,
              'A poll alert back within this long after it cleared reopens without a new notification (0 to 1440; 0: a new alert every time). A rule uses its own.',
            )}
            <CheckboxField
              label="Group alerts into incidents"
              checked={draft.incidents_enabled}
              onChange={(v) => setDraft({ ...draft, incidents_enabled: v })}
              help="The alerts of one event share one incident with one notice: a device down and the devices behind it, and the alerts of one site raised close together. Off: every alert stands alone and is notified."
            />
            {num(
              'Incident window (min)',
              'incident_window_minutes',
              1,
              'Alerts of one site raised within this long of each other join one incident (1 to 240). Alerts behind a down device join its incident whenever they come.',
              240,
            )}
            <CheckboxField
              label="Run show commands when an alert is raised"
              checked={draft.alert_commands_on_raise}
              onChange={(v) => setDraft({ ...draft, alert_commands_on_raise: v })}
              help="Plexus signs in to the device with the service credential, runs the read-only show commands of the alert's What to check, and keeps the output with the alert. At most 3 runs per device in 10 minutes."
            />
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-commands-severity`}>Run them for</label>
              <select
                id={`${fid}-commands-severity`}
                className="form-select"
                value={draft.alert_commands_min_severity}
                disabled={!draft.alert_commands_on_raise}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    alert_commands_min_severity: e.target.value as MonitoringConfig['alert_commands_min_severity'],
                  })
                }
              >
                <option value="critical">Critical alerts</option>
                <option value="warning">Warning and critical alerts</option>
                <option value="info">All alerts</option>
              </select>
            </div>
            <CheckboxField
              label="Run diagnosis runbooks when an alert is raised"
              checked={draft.diagnosis_on_alert_raise}
              onChange={(v) => setDraft({ ...draft, diagnosis_on_alert_raise: v })}
              help="A new alert starts the runbooks that name it (Delegator > Diagnosis), signing in with the service credential, and keeps the finding with the alert. At most 3 runs per device in 10 minutes."
            />
            {num(
              'Host down after (polls)',
              'host_down_after_polls',
              1,
              'Failed polls in a row before a host is reported down (1 to 10).',
            )}
            {num(
              'Flapping after (changes)',
              'flap_change_count',
              0,
              'Changes between up and down that make a device, link or tunnel flapping: one alert holds back its down and recovery notices (2 to 100; 0 turns it off).',
            )}
            {num(
              'Flapping window (minutes)',
              'flap_window_minutes',
              5,
              'The time those changes happen in, and how long without a change ends the flapping alert (5 to 1440).',
            )}
            {num(
              'Not polled after (intervals)',
              'not_polled_after_intervals',
              2,
              'Poll intervals without a stored poll before a device this server polls raises its not polled alert (2 to 50).',
            )}
            <CheckboxField
              label="Ping decides down"
              checked={draft.icmp_down_detection}
              onChange={(v) => setDraft({ ...draft, icmp_down_detection: v })}
              help="A host that gave no SNMP, SSH or API answer is down when it does not answer the ping. Off: only a failed SSH session, or a ping-only host that does not answer, marks a host down."
            />
            {num(
              'Poller offline after (intervals)',
              'poller_offline_after_intervals',
              2,
              'Poll intervals without a check-in before a remote poller raises its offline alert (2 to 20; at least 5 minutes).',
            )}
            {num(
              'Poll loop behind after (intervals)',
              'poll_behind_after_intervals',
              2,
              'Poll intervals without a finished scheduled sweep before Plexus raises an alert that its own poll loop is behind (2 to 20).',
            )}
            {check('Escalation enabled', 'escalation_enabled')}
            {num(
              'Escalate after (min)',
              'escalation_after_minutes',
              0,
              'An unacknowledged alert escalates after this long (5 to 1440), unless its rule has its own wait.',
            )}
            {num(
              'Escalation check (s)',
              'escalation_check_interval',
              30,
              'How often alerts are checked for escalation (30 to 3600).',
            )}
          </SettingList>
        </SectionCard>

        <SectionCard title="Interfaces">
          <SettingList>
            <div className="form-group">
              <label className="form-label" htmlFor={`${fid}-if-down-scope`}>Interface down alerts</label>
              <select
                id={`${fid}-if-down-scope`}
                className="form-select"
                value={draft.interface_down_alert_scope}
                aria-describedby={`${fid}-if-down-scope-help`}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    interface_down_alert_scope: e.target.value as MonitoringConfig['interface_down_alert_scope'],
                  })
                }
              >
                <option value="all">All interfaces (count per device)</option>
                <option value="critical">Critical interfaces only</option>
                <option value="network_links">Links between network devices</option>
              </select>
              <div className="form-help" id={`${fid}-if-down-scope-help`}>
                Critical only: no &quot;N interfaces down&quot; warning; critical interfaces and interface rules still alert.
                Links between network devices: a down port counts only if it is critical, in a port-channel, or its last
                known CDP/LLDP neighbor is a switch, router, firewall or access point. An unplugged computer, printer or
                phone does not. Needs topology discovery or a Meraki source.
                The Dashboard and Alerts &gt; Right now count interfaces down the same way.
              </div>
            </div>
            <CheckboxField
              label="Linked interfaces are critical"
              checked={draft.critical_links_auto}
              onChange={(v) => setDraft({ ...draft, critical_links_auto: v })}
              help="Interfaces with a CDP/LLDP link to another inventory device count as critical."
            />
          </SettingList>
        </SectionCard>

        <SectionCard
          title="Interface history"
          description="How long interface traffic is kept at each level of detail. Longer periods use more disk."
        >
          <SettingList>
            {num(
              'Per-poll samples (days)',
              'interface_detail_retention_days',
              7,
              'Every poll\'s rates, and the charts up to 30 days (7 to 365). Bandwidth billing reads these: keep at least 35 for monthly periods.',
              365,
            )}
            {num(
              'Hourly history (days)',
              'interface_hourly_retention_days',
              7,
              'Hourly average, peak and 95th percentile of each interface, kept after the samples are gone (7 to 1095).',
              1095,
            )}
            {num(
              'Daily history (days)',
              'interface_daily_retention_days',
              30,
              'Daily average, peak and 95th percentile of each interface, for a year or more of history (30 to 3650).',
              3650,
            )}
          </SettingList>
        </SectionCard>

        <SectionCard
          title="Feature monitoring"
          description="Checks that apply to some devices only. Open one to change its settings."
        >
          <div className="stack stack-sm">
            <Disclosure
                  title="Spanning tree and LACP"
                  summary={`Spanning tree ${onOffText(draft.stp_health_enabled)}, LACP ${onOffText(draft.lacp_health_enabled)}`}
                >
              <SettingList>
                <CheckboxField
                  label="Spanning tree health"
                  checked={draft.stp_health_enabled}
                  onChange={(v) => setDraft({ ...draft, stp_health_enabled: v })}
                  help="Alert when a switch's spanning tree root changes or its topology changes come in a storm. Off: not read, and its open alerts resolve."
                />
                {num(
                  'PVST+ VLANs read',
                  'stp_max_vlans',
                  0,
                  'On a Cisco IOS / IOS XE switch, the spanning tree of this many VLANs besides VLAN 1 is read, lowest first (0 to 256; one request each per poll).',
                )}
                <CheckboxField
                  label="LACP member health"
                  checked={draft.lacp_health_enabled}
                  onChange={(v) => setDraft({ ...draft, lacp_health_enabled: v })}
                  help="Alert when a port-channel member that was bundled leaves its bundle. Off: not read, and its open alerts resolve."
                />
              </SettingList>
            </Disclosure>
            <Disclosure
                  title="Routes and VPN"
                  badge={onOff(draft.route_monitoring_enabled)}
                  summary="Route and VPN collection, route table alerts"
                >
              <SettingList>
                {check('Collect routes', 'collect_routes')}
                {check('Collect VPN', 'collect_vpn')}
                {num(
                  'SSH read interval (s)',
                  'cli_poll_interval_seconds',
                  60,
                  'Time between SSH reads of VPN tunnels and routes. Saved no lower than the poll interval.',
                )}
                {num(
                  'Full route table interval (s)',
                  'route_full_interval_seconds',
                  0,
                  'Time between reads of the whole route table (0 to 86400). 0 reads it at every SSH read.',
                )}
                <CheckboxField
                  label="Route table monitoring"
                  checked={draft.route_monitoring_enabled}
                  onChange={(v) => setDraft({ ...draft, route_monitoring_enabled: v })}
                  help="Keep the per-prefix history of each route table read (device page > Routes) and alert on watched prefixes, mass withdrawals and churn."
                />
                <CheckboxField
                  label="Alert on default route lost"
                  checked={draft.route_alert_default_lost}
                  onChange={(v) => setDraft({ ...draft, route_alert_default_lost: v })}
                  help="A default route (0.0.0.0/0 or ::/0) that was in the table and is withdrawn alerts, watched or not."
                />
                {num(
                  'Mass withdrawal (prefixes)',
                  'route_mass_withdraw_count',
                  0,
                  'Prefixes withdrawn between two reads that raise one mass withdrawal alert (0: off).',
                )}
                {num(
                  'Mass withdrawal (%)',
                  'route_mass_withdraw_pct',
                  0,
                  'Or this share of the table withdrawn between two reads (0 to 100; 0: off).',
                )}
                {num(
                  'Smallest table judged by %',
                  'route_mass_withdraw_min_routes',
                  1,
                  'A smaller table is judged by the prefix count only.',
                )}
                {num(
                  'Route churn alert (prefixes)',
                  'route_churn_threshold',
                  0,
                  'Prefixes added, withdrawn or changed in one read that raise a route churn alert (0: off). Smaller changes are history only.',
                )}
              </SettingList>
            </Disclosure>
            <Disclosure title="DHCP pools" badge={onOff(draft.collect_dhcp_pools)}>
              <SettingList>
                <CheckboxField
                  label="DHCP pool monitoring"
                  checked={draft.collect_dhcp_pools}
                  onChange={(v) => setDraft({ ...draft, collect_dhcp_pools: v })}
                  help="Read the DHCP pools of Cisco IOS / IOS XE hosts with the SSH reads and keep those of Meraki appliances and IPAM DHCP servers (Monitoring > Capacity)."
                />
                {num('DHCP pool warning %', 'dhcp_pool_warning_pct', 1)}
                {num('DHCP pool critical %', 'dhcp_pool_critical_pct', 2)}
                {num(
                  'Critical under free addresses',
                  'dhcp_pool_min_free',
                  0,
                  'A pool with fewer free addresses is critical whatever its percentage (0: off).',
                )}
                {num(
                  'Smallest pool judged by %',
                  'dhcp_pool_min_size',
                  1,
                  'A smaller pool (a /29 or /30) alerts only when it has no free address.',
                )}
                {num(
                  'DHCP pool hysteresis (points)',
                  'dhcp_pool_hysteresis_pct',
                  0,
                  'A pool leaves a level only this many points below its threshold, so one at the edge does not flap.',
                )}
              </SettingList>
            </Disclosure>
            <Disclosure title="Wireless" badge={onOff(draft.wireless_health_enabled)}>
              <SettingList>
                <CheckboxField
                  label="Wireless access points"
                  checked={draft.wireless_health_enabled}
                  onChange={(v) => setDraft({ ...draft, wireless_health_enabled: v })}
                  help="Read the access points of Cisco, Aruba, Ruckus and Extreme wireless controllers and UniFi access points over SNMP and alert on an AP down, a busy channel or a crowded AP (Monitoring > Devices > Wireless). Off: not read, and the controllers' wireless alerts resolve."
                />
                {num('Wireless read interval (s)', 'wireless_interval_seconds', 60, 'Time between reads of a controller (60 to 86400).')}
                {num('Channel utilization alert %', 'wireless_util_threshold', 1)}
                {num('Busy reads in a row', 'wireless_util_consecutive', 1, 'Reads at or over the level before a radio alerts (1 to 20).')}
                {num('Clients per AP alert', 'wireless_clients_threshold', 0, 'Alert on an AP with this many clients or more (0: off).')}
                {num(
                  'APs down for one summary alert',
                  'wireless_down_summary_min',
                  2,
                  'When this many APs of one controller go down in one read, one alert names them instead of one alert each.',
                )}
              </SettingList>
            </Disclosure>
            <Disclosure title="QoS" badge={onOff(draft.qos_monitoring_enabled)}>
              <SettingList>
                <CheckboxField
                  label="QoS monitoring"
                  checked={draft.qos_monitoring_enabled}
                  onChange={(v) => setDraft({ ...draft, qos_monitoring_enabled: v })}
                  help="Read the class statistics of the service policies of Cisco IOS / IOS XE hosts and alert on drops. Off: not read, and its open alerts resolve."
                />
                {num('QoS read interval (s)', 'qos_poll_interval_seconds', 60, 'Time between QoS reads of a host (60 to 86400).')}
                {num('QoS classes per device', 'qos_max_classes', 10, 'Classes read per device at most (10 to 2000); the rest are left out and the device page says how many.')}
                <NumberField
                  label="QoS drop threshold (%)"
                  value={draft.qos_drop_pct_threshold}
                  min={0.01}
                  step="any"
                              help="A class that is not priority alerts at this share of its offered bytes dropped."
                  onChange={(v) => setDraft({ ...draft, qos_drop_pct_threshold: v })}
                />
                {num('QoS drop minimum (bps)', 'qos_drop_min_bps', 0, 'And at this drop rate, so a near idle class does not alert.')}
                {num('QoS reads with drops', 'qos_drop_consecutive', 1, 'Reads in a row with drops before a class alerts (1 to 20).')}
                <CheckboxField
                  label="Alert on class-default drops"
                  checked={draft.qos_alert_class_default}
                  onChange={(v) => setDraft({ ...draft, qos_alert_class_default: v })}
                  help="Off: drops in class-default (normal under congestion) do not alert."
                />
                <TextField
                  wide
                  label="Priority QoS classes"
                  value={draft.qos_priority_classes}
                  help="Comma-separated name patterns (* matches anything, case ignored). A class with a priority queue, or whose name matches, alerts at any sustained drop, critical."
                  onChange={(v) => setDraft({ ...draft, qos_priority_classes: v })}
                />
              </SettingList>
            </Disclosure>
          </div>
        </SectionCard>
      </div>

      <SaveBar
        name="Monitoring"
        dirty={dirty}
        busy={update.isPending}
        label="Save Monitoring Settings"
        status={status}
        onDiscard={discard}
      >
        <BusyButton
          className="btn btn-secondary"
          busy={runNow.isPending}
          busyLabel="Polling…"
          title="Run one monitoring poll now with the saved settings"
          onClick={() => {
            setStatus(null);
            runNow.mutate(undefined, {
              onSuccess: (res) => {
                const errors = res.errors ?? 0;
                setStatus({
                  kind: errors > 0 ? 'error' : 'success',
                  message: `Monitoring poll complete: ${res.hosts_polled ?? 0} hosts, ${res.alerts_created ?? 0} alerts, ${errors} errors${res.remote_message ? `. ${res.remote_message}` : ''}`,
                });
              },
              onError: (err) =>
                setStatus({
                  kind: 'error',
                  message: `Monitoring poll failed: ${(err as Error).message}`,
                }),
            });
          }}
        >
          Poll Now
        </BusyButton>
      </SaveBar>
    </form>
  );
}
