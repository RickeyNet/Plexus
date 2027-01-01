/**
 * Monitoring, SLA, availability, capacity-planning, event-log and OID-profile
 * API hooks. Backend endpoints under /api/monitoring, /api/sla,
 * /api/availability, /api/metrics/capacity-planning, /api/metrics/events,
 * /api/metrics/event-volume, /api/metrics/event-searches,
 * /api/oid-profiles.
 */
import { keepPreviousData, type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest, errorMessage, getCsrfToken, queryString } from './client';
import type { FixProposal, FixStatus } from './fixProposals';
import type { TopologyAlertCounts } from './topology';
import type { PollRowPoller } from './remotePollers';
import { readStreamChunks, sseEventData } from './stream';

// ── Types ─────────────────────────────────────────────────────────────────

export interface MonitoringSummary {
  monitored_hosts?: number;
  /** Inventory devices in monitoring mode Off (`?by=off` of the Devices list). */
  off_hosts?: number;
  avg_cpu?: number | null;
  avg_memory?: number | null;
  interfaces_up?: number;
  interfaces_down?: number;
  vpn_tunnels_up?: number;
  vpn_tunnels_down?: number;
  total_routes?: number;
  open_alerts?: number;
}

export interface MonitoringPoll {
  host_id: number;
  hostname?: string | null;
  ip_address?: string | null;
  device_type?: string | null;
  cpu_percent?: number | null;
  memory_percent?: number | null;
  memory_used_mb?: number | null;
  memory_total_mb?: number | null;
  if_up_count: number;
  if_down_count: number;
  if_admin_down: number;
  vpn_tunnels_up: number;
  vpn_tunnels_down: number;
  route_count: number;
  uptime_seconds?: number | null;
  poll_status?: string;
  poll_error?: string | null;
  polled_at?: string | null;
  if_details?: string | null;
  vpn_details?: string | null;
  /** Reported down: `down` (the root cause, alert host_down), `unreachable`
   *  (behind a down host, alert host_unreachable), or "" when not down. */
  reachability?: 'down' | 'unreachable' | '';
  down_since?: string | null;
  /** For `unreachable`: the names of the down hosts it is behind. */
  unreachable_behind?: string[];
  /** The host's effective poll interval in seconds (latest-poll list only). */
  poll_interval_seconds?: number;
  /** Where that interval comes from: the host's own, its group's or the global one. */
  poll_interval_source?: 'host' | 'group' | 'global';
  /** The remote poller that polls the host (latest-poll list only); null when polled centrally. */
  poller?: PollRowPoller | null;
  /** The host's own monitoring mode; null inherits its group's (latest-poll list only). */
  monitoring_mode?: MonitoringMode | null;
  /** The mode the host is monitored in, and where it comes from. */
  effective_monitoring_mode?: MonitoringMode;
  monitoring_mode_source?: 'host' | 'group' | 'kind';
  /** What monitors the host. */
  monitored_by?: MonitoredBy | null;
  /** Whether the host is linked to a topology source device. */
  source_linked?: boolean;
  /** For a `source` host: its source device's state; null with no link or no stored state. */
  source?: MonitoringSource | null;
  /** Its state and top reason (latest-poll list only; `host_health.summary`). */
  health?: HostHealthSummary;
}

/** What a list row carries of a host's health (`netcontrol/host_health.py` `summary`). */
export interface HostHealthSummary {
  state: HostHealth['state'];
  /** The worst open reason; null when nothing is open. */
  top_reason: HealthReason | null;
  /** How many reasons are open, the top one included. */
  reason_count: number;
  alerts_open: number;
  alerts_acked: number;
  suppressed: boolean;
  maintenance: boolean;
}

/** How an inventory group or host is monitored (netcontrol.monitoring_mode). */
export type MonitoringMode = 'full' | 'ping' | 'source' | 'off';

/** What monitors a host: the central poller, a remote poller, ping only, its topology source, nothing. */
export type MonitoredBy = 'poll' | 'remote' | 'ping' | 'source' | 'off';

/** The topology source device a `source` host takes its state from. */
export interface MonitoringSource {
  provider: string;
  org_ref: number | null;
  org_name: string;
  device_id: string;
  name: string;
  state: 'up' | 'degraded' | 'down' | 'unknown';
  raw_status: string;
  state_since?: string | null;
  last_collected_at?: string | null;
  missing: boolean;
}

export type AlertSeverity = 'critical' | 'warning' | 'info';

/** The lifecycle states of an alert (`monitoring_alerts.state`). */
export type AlertLifecycleState = 'open' | 'acknowledged' | 'resolved';

/** A note an operator kept on an alert (`monitoring_alert_notes`). */
export interface AlertNote {
  id: number;
  alert_id: number;
  author: string;
  body: string;
  created_at: string;
}

export interface MonitoringAlert {
  id: number;
  /** Null: the alert is about a probe, path test or vendor feed entry with no inventory host. */
  host_id: number | null;
  hostname?: string | null;
  ip_address?: string | null;
  /** What the alert is about besides (or instead of) a host: `probe`, `path_test`, `vendor_alert`; '' for a host alert. */
  subject_kind?: string;
  /** The subject's id in its own store (a probe or path test id, `<provider>:<alert key>`). */
  subject_ref?: string;
  /** The subject's name when the alert was raised. */
  subject_name?: string;
  /** What kind of check raised it: `threshold`, `status`, `trap`, `syslog`, `sla_breach`, … */
  alert_type?: string;
  metric: string;
  severity: AlertSeverity | string;
  message: string;
  /** The value read, and the limit it was compared with, when the check has them. */
  value?: number | null;
  threshold?: number | null;
  /** The likely cause of the outage it is about, as JSON text (`parseOutageCause`). */
  outage_cause?: string | null;
  /** The key the same condition is counted under while the alert is open. */
  dedup_key?: string;
  acknowledged: boolean;
  acknowledged_by?: string | null;
  acknowledged_at?: string | null;
  created_at?: string | null;
  last_seen_at?: string | null;
  occurrence_count?: number;
  /** 0 or 1 from the server (a stored integer), true or false elsewhere. */
  escalated?: boolean | number;
  escalated_at?: string | null;
  escalation_count?: number;
  original_severity?: string | null;
  rule_id?: number | null;
  /** When the source saw the condition gone; null while it is still there. */
  cleared_at?: string | null;
  /** 1: acknowledged, but the condition is still there (the alert is held until it clears). */
  still_active?: number | boolean;
  /** Where the alert stands: open, acknowledged or resolved (`acknowledged` is false exactly when open). */
  state?: AlertLifecycleState;
  /** The user who owns the alert; '' for none. */
  owner?: string;
  /** When its acknowledgement runs out and it opens again; null: never. */
  ack_expires_at?: string | null;
  /** When and by whom (an operator, or `auto-resolved…` for its source) it was resolved. */
  resolved_at?: string | null;
  resolved_by?: string;
  /** The facts of its reason line (`host_health.alert_reason`): sent with each alert of the list. */
  reason?: HealthReason;
  /** The name of the rule that raised it; empty for none. */
  rule_name?: string;
  /** The key of its "what to check" entry (`netcontrol/alert_guidance.py`); sent with each alert of the list. */
  guidance_key?: string;
  /** The incident it is grouped into (`netcontrol/incidents.py`); null: none. */
  incident_id?: number | null;
}

/**
 * One incident (`GET /api/monitoring/incidents`): the alerts of one event,
 * grouped by root cause, site and time window. The counts are of the alerts
 * the caller may read.
 */
export interface MonitoringIncident {
  id: number;
  /** `site:<id>`, `root:<host id>` or `rule:<correlation rule id>`. */
  group_key: string;
  /** `site` (one site within the time window), `root_cause` (a down host with no site) or `rule` (a correlation rule). */
  cause: string;
  site_id: number | null;
  site_name: string;
  root_host_id: number | null;
  root_hostname: string;
  title: string;
  /** The worst severity of its alerts. */
  severity: string;
  /** How many alerts it has had (every scope). */
  alert_count: number;
  state: 'open' | 'resolved';
  opened_at: string;
  last_alert_at: string;
  resolved_at: string | null;
  /** Its alerts the caller may read, those not resolved, and their hosts. */
  alerts: number;
  unresolved_alerts: number;
  hosts: number;
}

export interface MonitoringIncidentsPage {
  incidents: MonitoringIncident[];
  /** Incidents matching the filter, every page. */
  total: number;
  /** Open incidents, whatever the filter. */
  open: number;
  /** Incidents of every state (absent from older servers). */
  all?: number;
}

/** GET /api/monitoring/incidents/{id}: the incident page. */
export interface MonitoringIncidentDetail {
  /** `root_ip_address`: the root cause device's address; '' when there is none or the caller may not read it. */
  incident: MonitoringIncident & { root_ip_address?: string };
  /** Its alerts the caller may read, newest first. */
  alerts: MonitoringAlert[];
}

/**
 * What an alert (or a health reason) means and what to check next: one
 * entry of the server's catalog (`netcontrol/alert_guidance.py`).
 */
export interface AlertGuidance {
  /** `type:<alert_type>`, `rule:<built-in rule key>`, `metric:<metric>`, `kind:<reason kind>` or `general`. */
  key: string;
  title: string;
  description: string;
  causes: string[];
  checks: string[];
  /** The device page tab that shows it (a `DEVICE_TABS` id), or null. */
  tab: string | null;
}

/** What is behind a health reason (`netcontrol/host_health.py`). */
export interface HealthReasonSubject {
  type: 'interface' | 'sla_target' | 'certificate' | 'probe' | 'service' | 'vendor' | string;
  id: number | null;
  name: string;
  /** A certificate's key (`scan:12`, `manual:3`): its detail opens by it (`?cert=`). */
  key?: string;
}

/** A host health reason kind, in the server's order at one severity. */
export type HealthReasonKind =
  | 'host_down'
  | 'host_unreachable'
  | 'vendor'
  | 'interface_down'
  | 'alert'
  | 'sla_missed'
  | 'certificate'
  | 'probe'
  | 'service';

/** A service member placed on the host (a `service` reason). */
export interface HealthReasonMember {
  member_type: string;
  if_name: string;
  probe_id: number | null;
  state: string;
}

/**
 * One open reason a host is flagged (`host_health.reason_fields`): the facts
 * of its reason line, written by `lib/healthReason.ts`.
 */
export interface HealthReason {
  kind: HealthReasonKind | string;
  severity: string;
  since: string | null;
  message: string;
  subject: HealthReasonSubject | null;
  alert_id: number | null;
  alert_type: string;
  metric: string;
  value: number | null;
  threshold: number | null;
  rule_id: number | null;
  rule_name: string;
  acknowledged: boolean;
  /** host_unreachable: the down hosts it is behind. */
  behind?: string[];
  /** sla_missed (`breach`, `warn`), probe, service (`down`, `degraded`). */
  status?: string;
  /** sla_missed */
  target_value?: number | null;
  warning_value?: number | null;
  window_days?: number | null;
  /** certificate */
  tier?: string;
  days_left?: number | null;
  /** probe: the failing checks (`down`, `latency`, `cert`). */
  failing?: string[];
  /** service: its members on this host. */
  members?: HealthReasonMember[];
  /** vendor: the host_vendor_status kind (`apc_ups`, `synology_dsm`). */
  vendor?: string;
  /** What it means and what to check (the host health route only, not the list rows' top reason). */
  guidance?: AlertGuidance;
}

/** `GET /api/monitoring/hosts/{id}/health`. */
export interface HostHealth {
  host_id: number;
  /** Its inventory address (the device page's answer only). */
  ip_address?: string;
  /** Its inventory device type (the device page's answer only). */
  device_type?: string;
  state: 'down' | 'unreachable' | 'critical' | 'warning' | 'ok' | string;
  reachability: string;
  reasons: HealthReason[];
  alerts_open: number;
  alerts_open_worst: string | null;
  alerts_acked: number;
  alerts_acked_worst: string | null;
  /** Active suppressions cover every metric of the host. */
  suppressed: boolean;
  /** Else the metrics active suppressions cover. */
  suppressed_metrics: string[];
  /** The names of the maintenance windows in force over the host's group. */
  maintenance: string[];
}

/** The inventory host of an alert as the alert detail shows it (`monitored_hosts.host_context`). */
export interface AlertHostContext {
  host_id: number;
  hostname?: string | null;
  ip_address?: string | null;
  device_type?: string | null;
  group_id?: number | null;
  group_name?: string | null;
  /** The host's own mode; null inherits its group's. */
  monitoring_mode: MonitoringMode | null;
  effective_monitoring_mode: MonitoringMode;
  monitoring_mode_source: 'host' | 'group' | 'kind';
  monitored_by: MonitoredBy;
  /** The remote poller that polls it; null when polled centrally or not polled. */
  poller: PollRowPoller | null;
  /** Whether the host is linked to a topology source device. */
  source_linked: boolean;
  /** The linked source device's stored state, whatever the mode; null with no link or no stored state. */
  source: MonitoringSource | null;
}

/** The alert rule that raised an alert (`alert_rules` columns). */
export interface AlertRuleSummary {
  id: number;
  name: string;
  metric: string;
  operator: string;
  value: number;
  severity: string;
  rule_type?: AlertRuleType;
  critical_value?: number | null;
  reset_value?: number | null;
  duration_minutes?: number;
  conditions?: AlertRuleConditions | null;
}

/** GET /api/monitoring/alerts/{id}: one alert, its host and the rule that raised it. */
export interface MonitoringAlertDetail {
  alert: MonitoringAlert;
  fix_proposal?: FixProposal;
  fix_outcome?: FixStatus;
  /** Null when the host row is gone. */
  host: AlertHostContext | null;
  /** Null with no rule, or one the caller cannot read. */
  rule: AlertRuleSummary | null;
  /** The notices its notification channels were sent, oldest first (absent from older servers). */
  notifications?: AlertNotification[];
  /** Operators' notes on the alert, oldest first. */
  notes?: AlertNote[];
  /** The escalation policy steps it reached, oldest first (absent from older servers). */
  escalation_steps?: AlertEscalationStep[];
  /** What it means and what to check next (absent from older servers). */
  guidance?: AlertGuidance;
  /** The incident it is grouped into; null for none (absent from older servers). */
  incident?: MonitoringIncident | null;
  /** The interface a per-interface alert is about, by name; null for any other (absent from older servers). */
  interface?: string | null;
  /** Its SNMP index from the host's last poll; null when the interface is no longer listed (absent from older servers). */
  interface_index?: number | null;
  /** For a Meraki topology availability alert, what Meraki reported while it was open; null for any other (absent from older servers). */
  vendor_evidence?: AlertVendorEvidence | null;
  /** For an Azure Backup failure alert, what Azure reported by who said it; null for any other (absent from older servers). */
  backup_failure?: AlertBackupFailure | null;
}

/** An Azure Backup failure (`netcontrol/integrations/azure/alerts.py` `backup_evidence`). */
export interface AlertBackupFailure {
  source: 'azure';
  kind: 'backup_failure';
  /** Where it failed: vault, item, operation, job ID and time, each with who supplied it. */
  /** `is_time` is set by the server for a time value, so a name that looks like a date is never reformatted. */
  fields: { label: string; value: string; source: string; is_time?: boolean }[];
  /** The error Azure reported; null when none was. */
  error: { code: string; title: string; message: string; source: string } | null;
  /** Azure's own recommendations for the error. */
  recommendations: string[];
  /** The alert rule's description: what the rule is for, not why this job failed. */
  rule_description: string;
  has_reason: boolean;
  /** Where to look when Azure gave no reason; empty otherwise. */
  jobs_hint: string;
}

/** The Meraki alerts that explain a topology availability alert (`netcontrol/integrations/meraki/incident_match.py`). */
export interface AlertVendorEvidence {
  source: 'meraki';
  /** Best first, at most 10. */
  matches: AlertVendorEvidenceMatch[];
  /** Every match, including those past the list. */
  total: number;
  /** More than one alert at the best match level: none is called the cause. */
  ambiguous: boolean;
  /** Matches left out because they are not on a device the viewer may read (absent when none). */
  hidden?: number;
}

/** One Meraki alert that explains a topology availability alert. */
export interface AlertVendorEvidenceMatch {
  alert_key: string;
  title: string;
  message: string;
  condition: string;
  alert_type: string;
  severity: string;
  /** `open` or `resolved`. */
  status: string;
  started_at: string;
  resolved_at: string;
  first_seen: string;
  last_seen: string;
  device_serial: string;
  device_name: string;
  product_type: string;
  network_name: string;
  /** How it is about the alert's subject: the device or network itself, a multi-device alert listing it, a link end, its network, a device of the site. */
  match: 'resource' | 'scope' | 'endpoint' | 'network' | 'member';
  /** Plexus first saw it after the alert was raised. */
  late: boolean;
  /** `poll`, `webhook`. */
  seen_via: string[];
  /** The Meraki alert's evidence, as the caller may read it (devices out of their scope are removed). */
  detail: Record<string, unknown>;
  /** The full incident detail: source, times, affected devices and a validated Dashboard link (absent from older servers). */
  incident?: AlertIncidentDetail;
  /** What the access point reports, on a wireless (MR) match. */
  wireless?: AlertWirelessDiagnostics;
  /** What the last collection knows of the switch port the alert is about, on a switch (MS) port match. */
  switch?: AlertSwitchDiagnostics;
  /** What the last collection knows of the WAN uplink or VPN tunnel the alert is about, on an appliance (MX, Z) or cellular gateway (MG) match. */
  wan?: AlertWanDiagnostics;
  /** What the Meraki alert carries about the sensor, on a sensor (MT) match. */
  sensor?: AlertSensorDiagnostics;
  /** What the Meraki alert carries about a camera (MV), Systems Manager device or a product type Plexus does not know yet. */
  device?: AlertDeviceDiagnostics;
}

/** What a Meraki alert says about itself (`netcontrol/integrations/meraki/incident_detail.py`). */
export interface AlertIncidentDetail {
  source: { provider: 'meraki'; organization: string; via: string[]; alert_type: string; category: string };
  times: {
    started_at: string;
    resolved_at: string;
    first_seen: string;
    last_seen: string;
    /** Times Meraki sent with the alert, labelled. */
    sent: { label: string; value: string }[];
  };
  /** Only the devices the caller may see. */
  resources: { name: string; serial: string; model: string; type: string; url: string }[];
  /** Every device the alert affects, seen or not. */
  resource_count: number;
  /** Affected devices outside the caller's access; never named. */
  hidden_resources: number;
  /** Affected devices Meraki did not list (cut from a long list). */
  unlisted_resources: number;
  readings: { label: string; value: string }[];
  /** A link to the Meraki Dashboard, only when it is a valid https Meraki address; empty otherwise. */
  dashboard_url: string;
}

/** The readings a Meraki alert carries about a camera or other device (`netcontrol/integrations/meraki/device_diagnostics.py`). */
export interface AlertDeviceDiagnostics {
  serial: string;
  family: 'camera' | 'systemsManager' | 'other';
  /** `ok`, or `no_detail` (the alert carries nothing beyond the device's name). */
  status: 'ok' | 'no_detail';
  readings: { label: string; value: string }[];
  text: string;
}

/** The sensor, reading, threshold and observation time a Meraki alert carries (`netcontrol/integrations/meraki/sensor_diagnostics.py`). */
export interface AlertSensorDiagnostics {
  serial: string;
  sensor_name: string;
  /** `ok`; `offline` (no reading is shown); or `no_reading` (the alert carries none). */
  status: 'ok' | 'offline' | 'no_reading';
  metric: string;
  reading: { value: number | boolean; unit: string; text: string } | null;
  /** Only a threshold the alert states; never worked out. */
  threshold: { value: number; unit: string; direction: string; duration_seconds: number | null } | null;
  /** When Meraki observed the reading (UTC); the alert's start for an offline sensor; empty when not reported. */
  observed_at: string;
  /** True when the alert resolved, the time is unknown or the reading is old. */
  stale: boolean;
  text: string;
}

/** An uplink's or tunnel's readings that bear on the alert (`netcontrol/integrations/meraki/wan_diagnostics.py`). */
export interface AlertWanDiagnostics {
  serial: string;
  /** `ok`; or `no_target` (the alert names no uplink or peer), `no_data` (no WAN reading collected) or `missing` (not in it). */
  status: 'ok' | 'no_target' | 'no_data' | 'missing';
  /** `wan1`, `wan2`, `wan3` or `cellular`; empty when the alert names none. */
  interface: string;
  peer: string;
  /** When the collection was made (UTC). */
  observed_at: string;
  readings: { label: string; value: string }[];
  text: string;
}

/** A switch port's readings that bear on the alert (`netcontrol/integrations/meraki/switch_diagnostics.py`). */
export interface AlertSwitchDiagnostics {
  serial: string;
  /** `ok`; or `no_port` (the alert names no port), `no_table` (no port table collected) or `missing` (port not in it). */
  status: 'ok' | 'no_port' | 'no_table' | 'missing';
  port: string;
  port_name?: string;
  /** When the collection was made (UTC). */
  observed_at: string;
  readings: { label: string; value: string }[];
  text: string;
}

/** An MR access point's Ethernet port and last-collection readings (`netcontrol/integrations/meraki/wireless_diagnostics.py`). */
export interface AlertWirelessDiagnostics {
  serial: string;
  /** `ok` is not used: a reading is `stale`, or `denied`, `unavailable`, `missing` (not in the read) or `not_needed` (not a link or power alert). */
  ethernet_status: 'stale' | 'denied' | 'unavailable' | 'pending' | 'missing' | 'not_needed' | 'ok';
  ethernet: {
    /** When Plexus read the statuses (UTC). */
    observed_at: string;
    stale: boolean;
    /** `cause` only when Meraki's own alert is about speed, duplex or negotiation. */
    role: 'cause' | 'context';
    reduced: boolean;
    text: string;
    /** The power source, for example `Power: POE (PoE connected, AC not connected)`; empty when not reported. */
    power_text: string;
    power: { mode: string; ac_connected: boolean | null; poe_connected: boolean | null };
    ports: { name: string; speed_mbps: number | null; duplex: string; reduced: boolean; text: string }[];
  } | null;
  telemetry: {
    observed_at: string;
    status: string;
    clients: number | null;
    radios_off: string[];
  } | null;
}

/** One notice a notification channel was sent for an alert (`monitoring_alert_notifications`). */
export interface AlertNotification {
  channel_id: string;
  channel_name: string;
  /** `email`, `pagerduty`, `webhook`, `teams`, `slack`, ... */
  channel_type: string;
  /**
   * `raised`, `escalated` (the alert's severity rose), `policy_step` (an
   * escalation policy step while it stayed unacknowledged), `incident` (the
   * notice of the incident it opened) or `resolved` (the recovery notice).
   */
  event: string;
  /** 1: delivered; 0: the channel gave up after its retries. */
  ok: number | boolean;
  attempts: number;
  error: string;
  sent_at: string;
}

/** One escalation policy step an alert reached (`alert_escalation_steps`). */
export interface AlertEscalationStep {
  policy_id: number | null;
  policy_name: string;
  /** 0 the first time through the policy, then each repeat. */
  cycle: number;
  /** From 0. */
  step: number;
  channel_ids: string[];
  rotation_name: string;
  oncall_name: string;
  /** Why nobody was notified (a removed rotation, no members), else ''. */
  note: string;
  fired_at: string;
}

export interface MonitoringRouteSnapshot {
  id: number;
  host_id: number;
  captured_at: string;
  route_count: number;
  routes_text?: string;
}

export interface AlertRule {
  id: number;
  name: string;
  metric: string;
  operator: string;
  value: number;
  severity: string;
  enabled: boolean;
  consecutive?: number;
  cooldown_minutes: number;
  escalate_after_minutes: number;
  escalate_to?: string;
  description?: string | null;
  hostname?: string | null;
  group_name?: string | null;
  host_id?: number | null;
  group_id?: number | null;
  // JSON-encoded list of notification-channel ids; empty means "use defaults".
  channel_ids?: string | null;
  /** The escalation policy its alerts follow; null: the default policy. */
  escalation_policy_id?: number | null;
  /** Which interfaces a per-interface metric covers; "" for any other metric. */
  interface_scope?: InterfaceScope;
  /** Case-insensitive glob over the interface name; "" for none. */
  interface_match?: string;
  /** The utilization percent an if_days_to_threshold rule counts the days to; null otherwise. */
  capacity_threshold_pct?: number | null;
  /** threshold (the value), rate_of_change (its change per minute) or no_data (no value read). */
  rule_type?: AlertRuleType;
  /** A second level that raises the alert at critical; null for one level. */
  critical_value?: number | null;
  /** An open alert resolves only once the value is back past this; null: when the trigger is false. */
  reset_value?: number | null;
  /** Minutes the condition must hold before the rule fires (0: none). */
  duration_minutes?: number;
  /** AND / OR groups of conditions on other metrics; null for none. */
  conditions?: AlertRuleConditions | null;
  /** Narrower scope on top of host and group: a site, a tag, a device type (null / "": any). */
  site_id?: number | null;
  site_name?: string | null;
  tag_id?: number | null;
  tag_name?: string | null;
  device_type?: string;
  /** Weekdays the rule is watched (bit 0 = Monday; 0: every day). */
  schedule_days?: number;
  /** HH:MM; both "" for all day. An end at or before the start crosses midnight. */
  schedule_start?: string;
  schedule_end?: string;
  /** IANA time zone of the hours; "" for UTC. */
  schedule_time_zone?: string;
}

/** How a group's conditions, and the rule's own condition and its groups, are joined. */
export type AlertRuleMatch = 'all' | 'any';

/** One comparison of a compound rule: another whole-device metric against a value. */
export interface AlertRuleCondition {
  metric: string;
  operator: string;
  value: number;
}

export interface AlertRuleConditionGroup {
  match: AlertRuleMatch;
  conditions: AlertRuleCondition[];
}

/** A rule's compound conditions: its own condition and each group, joined by `match`. */
export interface AlertRuleConditions {
  match: AlertRuleMatch;
  groups: AlertRuleConditionGroup[];
}

/** What a rule judges: the value, its change per minute, or that no value was read. */
export type AlertRuleType = 'threshold' | 'rate_of_change' | 'no_data';

/** The interfaces a per-interface alert rule covers: "" when the rule metric is not per interface. */
export type InterfaceScope = '' | 'all' | 'critical';

export interface AlertSuppression {
  id: number;
  name: string;
  starts_at: string;
  ends_at: string;
  metric?: string | null;
  reason?: string | null;
  hostname?: string | null;
  group_name?: string | null;
  host_id?: number | null;
  group_id?: number | null;
  created_by?: string | null;
  /** none (one shot), daily, weekly (on weekday_mask, bit 0 = Monday) or monthly. */
  recurrence?: string | null;
  weekday_mask?: number | null;
  /** In force now (the server's reading, repeats included). */
  is_active?: boolean;
}

/** Server-side SLA target evaluation result for one (target, host). */
export type SlaStatus = 'met' | 'warn' | 'breach' | 'no_data';

export interface SlaHostSummary {
  host_id: number;
  hostname?: string | null;
  ip_address?: string | null;
  /** Time-weighted uptime over the window (the Availability figure); null with no known state. */
  uptime_pct?: number | null;
  /** Seconds of the window with no known state, left out of the uptime. */
  unknown_seconds?: number | null;
  avg_latency_ms?: number | null;
  jitter_ms?: number | null;
  avg_packet_loss_pct?: number | null;
  /** Worst status of the host's SLA targets at the last evaluation; null without targets. */
  sla_status?: SlaStatus | null;
}

/** Hosts per worst SLA status at the last evaluation. */
export interface SlaComplianceCounts {
  met: number;
  warn: number;
  breach: number;
  no_data: number;
  hosts: number;
  evaluated_at?: string | null;
}

export interface SlaSummary {
  avg_uptime_pct?: number | null;
  avg_latency_ms?: number | null;
  avg_jitter_ms?: number | null;
  avg_packet_loss_pct?: number | null;
  mttr_minutes?: number | null;
  mtta_minutes?: number | null;
  mttd_minutes?: number | null;
  total_alerts?: number;
  resolved_alerts?: number;
  compliance?: SlaComplianceCounts;
  hosts: SlaHostSummary[];
}

export interface SlaDailyPoint {
  day: string;
  uptime_pct?: number | null;
  avg_latency_ms?: number | null;
  jitter_ms?: number | null;
  avg_packet_loss_pct?: number | null;
}

export interface SlaHostDetail {
  hostname?: string;
  ip_address?: string;
  device_type?: string;
  period_days: number;
  total_alerts: number;
  resolved_alerts: number;
  mttr_minutes?: number | null;
  mtta_minutes?: number | null;
  daily?: SlaDailyPoint[];
}

export interface SlaTarget {
  id: number;
  name: string;
  metric: string;
  target_value: number;
  warning_value: number;
  enabled: boolean;
  host_id?: number | null;
  group_id?: number | null;
  host_name?: string | null;
  group_name?: string | null;
  /** Days the target is evaluated over (1-365). */
  window_days?: number;
  /** Set on a target of integration (topology) entities instead of hosts. */
  provider?: string;
  /** Narrows an integration target to one kind of entity ('' = every kind). */
  entity_type?: string;
}

/** Latest evaluation of one SLA target for one host (GET /sla/compliance). */
export interface SlaComplianceRow {
  target_id: number;
  target_name: string;
  host_id: number;
  hostname?: string | null;
  ip_address?: string | null;
  group_id?: number | null;
  metric: string;
  value?: number | null;
  target_value: number;
  warning_value: number;
  status: SlaStatus;
  sample_count: number;
  window_days: number;
  window_start: string;
  window_end: string;
  evaluated_at: string;
  status_since: string;
}

/** One SLA status change (GET /sla/compliance/history). */
export interface SlaComplianceChange {
  id: number;
  target_id: number;
  target_name: string;
  host_id: number;
  hostname?: string | null;
  metric: string;
  value?: number | null;
  status: SlaStatus;
  previous_status: SlaStatus | '';
  evaluated_at: string;
}

export interface SlaEvaluateResult {
  rollups: { hourly_rows: number; daily_rows: number };
  evaluation: {
    targets: number;
    evaluated: number;
    met: number;
    warn: number;
    breach: number;
    no_data: number;
    alerts: number;
    suppressed: number;
    evaluated_at: string;
  };
  /** The targets of integration (topology) entities, evaluated in the same pass. */
  topology_evaluation?: {
    evaluated: number;
    met: number;
    warn: number;
    breach: number;
    no_data: number;
    alerts: number;
  };
}

export interface AvailabilityHost {
  host_id: number;
  hostname?: string | null;
  ip_address?: string | null;
  /** Time-weighted uptime over the window (the SLA figure); null with no known state. */
  uptime_pct?: number | null;
  /** Seconds of the window with no known state, left out of the uptime. */
  unknown_seconds?: number | null;
  /** The host's inventory status (online, offline, unreachable, unknown, ...). */
  current_state?: string;
  outage_count?: number;
}

export interface AvailabilitySummary {
  period_days?: number;
  host_count?: number;
  currently_down?: number;
  avg_uptime_pct?: number | null;
  total_outages?: number;
  hosts?: AvailabilityHost[];
}

export interface AvailabilityOutage {
  id: number;
  host_id: number;
  hostname?: string;
  entity_type?: string;
  entity_id?: string;
  /** When the entity went down, and when it next came back up (null while it is still down). */
  down_at?: string | null;
  up_at?: string | null;
  duration_seconds?: number | null;
}

export interface AvailabilityTransition {
  id: number;
  host_id: number;
  hostname?: string;
  entity_type?: string;
  entity_id?: string;
  old_state?: string;
  new_state?: string;
  transition_at?: string | null;
}

/** One daily rollup of one host. */
export interface CapacityRollupRow {
  host_id: number;
  hostname?: string | null;
  period_start: string;
  val_avg?: number | null;
}

/** The linear trend of one host, projected forward. */
export interface CapacityHostResult {
  /** null for rollup rows that name no host. Two hosts can share a hostname. */
  host_id?: number | null;
  hostname: string;
  trend: { slope: number; intercept: number } | null;
  projection: { date: string; value: number }[];
  /** Set when the host is below the threshold and rising toward it; `date` and `days_until` are null past ~100 years. */
  threshold_eta: { date: string | null; days_until: number | null; current_value: number } | null;
}

export interface CapacityPlanningResponse {
  metric: string;
  range: string;
  threshold?: number;
  projection_days?: number;
  count: number;
  data: CapacityRollupRow[];
  per_host: CapacityHostResult[];
}

/** One interface heading for the utilization threshold (`GET /metrics/interface-capacity`). */
export interface InterfaceCapacityEstimate {
  host_id: number;
  hostname: string;
  if_index: number;
  if_name: string;
  if_speed_mbps: number | null;
  /** Days of history the line was fitted over. */
  days: number;
  /** The newest day's value of the statistic, and its day (YYYY-MM-DD). */
  latest_value: number | null;
  latest_day: string | null;
  peak_value: number | null;
  /** The fitted line today, in percent. */
  current_value: number;
  /** Percentage points per day. */
  slope_per_day: number;
  /** The line is at or over the threshold already (`days_until` 0). */
  reached: boolean;
  /** null past ~100 years. */
  days_until: number | null;
  date: string | null;
}

export interface InterfaceCapacityResponse {
  range: string;
  stat: string;
  threshold: number;
  /** Interfaces with two days or more of daily utilization in the history. */
  fitted: number;
  /** Interfaces heading for the threshold; `truncated` when `limit` cut the list. */
  count: number;
  limit: number;
  truncated: boolean;
  interfaces: InterfaceCapacityEstimate[];
}

export interface PollNowEvent {
  /** `error`: the poll did not run (another poll started first); see `error`. */
  /** `remote`: hosts left to remote pollers, which were asked to poll them; see `message`. */
  type: 'start' | 'host_done' | 'host_error' | 'done' | 'error' | 'remote' | 'not_polled';
  error?: string;
  message?: string;
  total_hosts?: number;
  completed?: number;
  hostname?: string;
  status?: string;
  cpu?: number | null;
  memory?: number | null;
  alerts?: number;
  hosts_polled?: number;
  alerts_created?: number;
  errors?: number;
}

// ── Queries ──────────────────────────────────────────────────────────────

export function useMonitoringSummary(groupId: number | null = null) {
  const qs = groupId ? `?group_id=${groupId}` : '';
  return useQuery<MonitoringSummary>({
    queryKey: ['monitoring-summary', groupId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/summary${qs}`, { signal }),
    refetchInterval: 60_000,
  });
}

/** Rows per server page of the Devices and Alerts tabs. */
export const MONITORING_PAGE_SIZE = 200;

export interface MonitoringPollsQuery {
  group_id?: number | null;
  /** Hostname or IP address contains this (server side). */
  q?: string;
  limit?: number;
  offset?: number;
  /** Every inventory host, also those never polled (a `source` or `off` host). */
  all_hosts?: boolean | null;
  /** Only the hosts monitored this way. */
  monitored_by?: MonitoredBy | null;
  /** Only the hosts whose latest poll has a down interface or VPN tunnel. */
  down?: PollDownFilter | null;
  /** Only the hosts whose health state is not `ok` (server side, then paged). */
  problems?: boolean | null;
}

/** The `down` filter of the latest-poll list (`routes/db/monitoring.py` POLL_DOWN_SQL). */
export type PollDownFilter = 'if_down' | 'vpn_down';

export interface MonitoringPollsPage {
  polls: MonitoringPoll[];
  /** Hosts matching the filter, every page. */
  total: number;
}

/** GET path of one page of the latest poll per host, with the match count. */
export function monitoringPollsPath(q: MonitoringPollsQuery): string {
  return `/monitoring/polls${queryString({ ...q, with_total: true })}`;
}

/** GET path of the Devices list as a CSV file: the same search and filters, every page. */
export function monitoringPollsExportPath(q: Pick<MonitoringPollsQuery, 'group_id' | 'q' | 'all_hosts' | 'monitored_by' | 'down' | 'problems'>): string {
  return `/api/monitoring/polls/export${queryString({
    group_id: q.group_id ?? null,
    q: q.q ?? '',
    all_hosts: q.all_hosts ?? null,
    monitored_by: q.monitored_by ?? null,
    down: q.down ?? null,
    problems: q.problems || null,
  })}`;
}

/** The host ids of the Devices list with these filters, every page. */
export function monitoringPollHostIds(
  q: Pick<MonitoringPollsQuery, 'q' | 'monitored_by' | 'down' | 'problems'>,
): Promise<{ host_ids: number[] }> {
  return apiRequest(
    `/monitoring/polls/host-ids${queryString({
      q: q.q ?? '',
      monitored_by: q.monitored_by ?? null,
      down: q.down ?? null,
      problems: q.problems || null,
    })}`,
  );
}

/** The latest poll per host, one server page (searched on the server). */
export function useMonitoringPolls(q: MonitoringPollsQuery = {}) {
  const query = {
    group_id: q.group_id ?? null,
    q: q.q ?? '',
    limit: q.limit ?? MONITORING_PAGE_SIZE,
    offset: q.offset ?? 0,
    all_hosts: q.all_hosts ?? null,
    monitored_by: q.monitored_by ?? null,
    down: q.down ?? null,
    problems: q.problems || null,
  };
  return useQuery<MonitoringPollsPage>({
    queryKey: ['monitoring-polls', query],
    queryFn: ({ signal }) => apiRequest(monitoringPollsPath(query), { signal }),
    refetchInterval: 60_000,
    // Keep the current page on screen while the next one or a new search loads.
    placeholderData: keepPreviousData,
  });
}

export function useMonitoringPollHistory(hostId: number | null, limit = 50) {
  return useQuery<MonitoringPoll[]>({
    queryKey: ['monitoring-poll-history', hostId, limit],
    queryFn: ({ signal }) => apiRequest(`/monitoring/polls/${hostId}/history?limit=${limit}`, { signal }),
    enabled: hostId != null,
  });
}

export type AlertGroupBy = 'type' | 'source' | 'site' | 'device_type' | 'device';

/** One group of GET /api/monitoring/alerts/groups. */
export interface AlertGroup {
  /** What the list takes as `group_key`. */
  key: string;
  /** The site's or device's name; '' for the other groupings. */
  name: string;
  total: number;
  critical: number;
  warning: number;
  info: number;
  /** When its oldest alert was raised. */
  oldest: string;
}

export interface MonitoringAlertsQuery {
  /** With `group_key`: only the alerts of that group. */
  group_by?: AlertGroupBy | '';
  group_key?: string;
  /** Only the alerts of this host. */
  host_id?: number | null;
  acknowledged?: boolean | null;
  /** Only alerts in this state; `unresolved`: open or acknowledged. */
  state?: AlertLifecycleState | 'unresolved' | '';
  /** Only the alerts this user owns. */
  owner?: string;
  /** Only the alerts nobody owns. */
  unowned?: boolean;
  severity?: string;
  /** Hostname, message or metric contains this (server side). */
  q?: string;
  /** Only alerts of this metric, e.g. `route_churn`. */
  metric?: string;
  /** Only the alerts an integration raised (`meraki`, `cato`, `aws`, `azure`, `topology`). */
  source?: string;
  /** Only the alerts this alert rule raised. */
  rule_id?: number | null;
  /** With `subject_ref`: only the alerts about that one thing, exactly (`AlertSubjectKind`). */
  subject_kind?: AlertSubjectKind | '';
  subject_ref?: string;
  limit?: number;
  offset?: number;
}

/**
 * What the alert list's exact subject filter names: a probe, path test or
 * service (its id), a vendor feed entry (`<provider>:<alert key>`), an
 * integration entity (its key: its state, SLA and feed alerts), an access
 * point (its id), a certificate (its key), an endpoint (its MAC address) or
 * a source (`<provider>:<id>`: the availability alerts of all it reports).
 */
export type AlertSubjectKind =
  | 'probe'
  | 'path_test'
  | 'service'
  | 'vendor_alert'
  | 'system'
  | 'entity'
  | 'ap'
  | 'certificate'
  | 'flow'
  | 'saved_path'
  | 'endpoint'
  | 'single_point'
  | 'design_check'
  | 'source';

export interface MonitoringAlertsPage {
  alerts: MonitoringAlert[];
  /** Alerts matching the filter, every page. */
  total: number;
}

/** GET path of one page of alerts, newest first, with the match count. */
export function monitoringAlertsPath(q: MonitoringAlertsQuery): string {
  return `/monitoring/alerts${queryString({ ...q, with_total: true })}`;
}

/** GET path of the alert list as a CSV file: the same filters, every page. */
export function monitoringAlertsExportPath(q: Omit<MonitoringAlertsQuery, 'limit' | 'offset'>): string {
  return `/api/monitoring/alerts/export${queryString({
    ...(q.host_id != null ? { host_id: q.host_id } : {}),
    ...(q.rule_id != null ? { rule_id: q.rule_id } : {}),
    ...(q.subject_kind && q.subject_ref ? { subject_kind: q.subject_kind, subject_ref: q.subject_ref } : {}),
    acknowledged: q.acknowledged ?? null,
    state: q.state ?? '',
    owner: q.owner ?? '',
    unowned: q.unowned ? true : undefined,
    severity: q.severity ?? '',
    q: q.q ?? '',
    metric: q.metric ?? '',
    source: q.source ?? '',
    ...(q.group_by && q.group_key ? { group_by: q.group_by, group_key: q.group_key } : {}),
  })}`;
}

/** Monitoring alerts, newest first, one server page (filtered on the server). */
export function useMonitoringAlerts(params: MonitoringAlertsQuery = {}, { enabled = true } = {}) {
  const query = {
    ...(params.group_by && params.group_key ? { group_by: params.group_by, group_key: params.group_key } : {}),
    ...(params.host_id != null ? { host_id: params.host_id } : {}),
    ...(params.rule_id != null ? { rule_id: params.rule_id } : {}),
    ...(params.subject_kind && params.subject_ref
      ? { subject_kind: params.subject_kind, subject_ref: params.subject_ref }
      : {}),
    acknowledged: params.acknowledged ?? null,
    state: params.state ?? '',
    owner: params.owner ?? '',
    unowned: params.unowned ? true : undefined,
    severity: params.severity ?? '',
    q: params.q ?? '',
    metric: params.metric ?? '',
    source: params.source ?? '',
    limit: params.limit ?? MONITORING_PAGE_SIZE,
    offset: params.offset ?? 0,
  };
  return useQuery<MonitoringAlertsPage>({
    queryKey: ['monitoring-alerts', query],
    queryFn: ({ signal }) => apiRequest(monitoringAlertsPath(query), { signal }),
    enabled,
    refetchInterval: 60_000,
    // Keep the current page on screen while the next one or a new filter loads.
    placeholderData: keepPreviousData,
  });
}

/**
 * The alerts the list's filters match (every page), counted per group. Its key
 * is under `['monitoring-alerts']`, so acknowledging refreshes it.
 */
export function useMonitoringAlertGroups(groupBy: AlertGroupBy, filter: MonitoringAlertsQuery) {
  const query = { ...filter, group_by: groupBy, unowned: filter.unowned ? true : undefined };
  return useQuery<{ groups: AlertGroup[]; total: number }>({
    queryKey: ['monitoring-alerts', 'groups', query],
    queryFn: ({ signal }) => apiRequest(`/monitoring/alerts/groups${queryString(query)}`, { signal }),
    refetchInterval: 60_000,
  });
}

/** An integration entity an alert with no inventory device is about. */
export interface AlertStopEntity {
  provider: string;
  org_ref: number;
  entity_type: string;
  name: string;
  site: string;
  raw_status: string;
}

/** GET /api/monitoring/alerts/stop-targets: what "Stop monitoring" covers. */
export interface AlertStopTargets {
  host_ids: number[];
  entities: AlertStopEntity[];
}

/** The targets of the alerts the filters match (a group's, with `group_by` and `group_key`). */
export function fetchAlertStopTargets(filter: MonitoringAlertsQuery): Promise<AlertStopTargets> {
  return apiRequest(
    `/monitoring/alerts/stop-targets${queryString({ ...filter, unowned: filter.unowned ? true : undefined })}`,
  );
}

/** The targets of one alert; off while `alertId` is null. */
export function useAlertStopTargets(alertId: number | null) {
  return useQuery<AlertStopTargets>({
    queryKey: ['monitoring-alerts', 'stop-targets', alertId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/alerts/stop-targets?alert_id=${alertId}`, { signal }),
    enabled: alertId != null,
  });
}

/** Query key of one alert's detail: under `['monitoring-alerts']`, so acknowledging refreshes it. */
export function monitoringAlertKey(alertId: number | null) {
  return ['monitoring-alerts', 'detail', alertId] as const;
}

/** One alert with its host and rule (the alert detail page); off while `alertId` is null. */
export function useMonitoringAlert(alertId: number | null) {
  return useQuery<MonitoringAlertDetail>({
    queryKey: monitoringAlertKey(alertId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/alerts/${alertId}`, { signal }),
    enabled: alertId != null,
    refetchInterval: ({ state: { data } }) =>
      data?.alert.state === 'open' || (data?.fix_outcome && !data.fix_outcome.ended_at) ? 15_000 : false,
  });
}

/** One page of incidents, newest first (`state`: only the open or the resolved ones). */
export function useMonitoringIncidents(params: { state?: '' | 'open' | 'resolved'; limit?: number; offset?: number } = {}) {
  const query = { state: params.state ?? '', limit: params.limit ?? MONITORING_PAGE_SIZE, offset: params.offset ?? 0 };
  return useQuery<MonitoringIncidentsPage>({
    // Under `['monitoring-alerts']`: resolving an alert refreshes its incident.
    queryKey: ['monitoring-alerts', 'incidents', query],
    queryFn: ({ signal }) => apiRequest(`/monitoring/incidents${queryString(query)}`, { signal }),
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
  });
}

/** One incident with its alerts (the incident page); off while `incidentId` is null. */
export function useMonitoringIncident(incidentId: number | null) {
  return useQuery<MonitoringIncidentDetail>({
    queryKey: ['monitoring-alerts', 'incident', incidentId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/incidents/${incidentId}`, { signal }),
    enabled: incidentId != null,
    refetchInterval: 60_000,
  });
}

/** One device of the problem map: the topology around an alert or incident. */
export interface ProblemNode extends TopologyAlertCounts {
  /** The topology map's node id: the host id of an inventory device. */
  id: number | string;
  host_id: number | null;
  label: string;
  ip: string;
  device_category: string;
  in_inventory: boolean;
  /** Hops from the closest affected device. */
  distance: number;
  /** An alert is about it, or it is down behind one that is. */
  affected: boolean;
  /** An alert is about it. */
  subject: boolean;
  state: string;
  down_since?: string | null;
  unreachable_behind?: string[];
  suppressed?: boolean;
  suppressed_metrics?: string[];
  maintenance?: string[];
}

export interface ProblemLink {
  from: number | string;
  to: number | string;
  protocol: string;
  source_interface: string;
  target_interface: string;
  status: string;
  down: boolean;
  critical: boolean;
}

export interface ProblemChange {
  kind: 'config' | 'deployment' | 'upgrade' | 'topology';
  id: number;
  at: string;
  title: string;
  devices: string[];
  status: string;
}

export interface ProblemTopology {
  changes: ProblemChange[];
  changes_total: number;
  changes_hours: number;
  nodes: ProblemNode[];
  links: ProblemLink[];
  total: number;
  limit: number;
  truncated: boolean;
  omitted: number;
}

/** The devices around one alert or incident and the links among them. */
export function useProblemTopology(kind: 'alerts' | 'incidents', id: number, enabled = true) {
  return useQuery<ProblemTopology>({
    queryKey: ['monitoring-alerts', 'topology', kind, id],
    queryFn: ({ signal }) => apiRequest(`/monitoring/${kind}/${id}/topology`, { signal }),
    enabled,
    refetchInterval: 60_000,
  });
}

export function useMonitoringRouteSnapshots(hostId: number | null, limit = 10) {
  return useQuery<MonitoringRouteSnapshot[]>({
    queryKey: ['monitoring-route-snapshots', hostId, limit],
    queryFn: ({ signal }) => apiRequest(`/monitoring/routes/${hostId}?limit=${limit}`, { signal }),
    enabled: hostId != null,
  });
}

export function useAlertRules(enabled = true) {
  return useQuery<AlertRule[]>({
    queryKey: ['alert-rules'],
    enabled,
    queryFn: ({ signal }) => apiRequest('/monitoring/rules', { signal }),
  });
}

/**
 * The unacknowledged alerts each rule raised (Configure > Rules): `by_rule`
 * by alert rule id, `by_metric` by the metric of the alerts no alert rule
 * raised (`syslog_<key>`, `trap_<key>`). The alert list's object scope applies.
 */
export interface OpenAlertCountsByRule {
  by_rule: Record<string, number>;
  by_metric: Record<string, number>;
}

export function useOpenAlertCountsByRule() {
  return useQuery<OpenAlertCountsByRule>({
    // Under ['monitoring-alerts'], so acknowledging an alert refreshes the counts.
    queryKey: ['monitoring-alerts', 'counts-by-rule'],
    queryFn: ({ signal }) => apiRequest('/monitoring/alert-counts/by-rule', { signal }),
    refetchInterval: 60_000,
  });
}

export function useAlertSuppressions() {
  return useQuery<AlertSuppression[]>({
    queryKey: ['alert-suppressions'],
    queryFn: ({ signal }) => apiRequest('/monitoring/suppressions', { signal }),
  });
}

export function useSlaSummary(days = 30, groupId: number | null = null) {
  const params = new URLSearchParams();
  params.set('days', String(days));
  if (groupId) params.set('group_id', String(groupId));
  return useQuery<SlaSummary>({
    queryKey: ['sla-summary', days, groupId],
    queryFn: ({ signal }) => apiRequest(`/sla/summary?${params}`, { signal }),
  });
}

export function useSlaHostDetail(hostId: number | null, days = 30) {
  return useQuery<SlaHostDetail>({
    queryKey: ['sla-host-detail', hostId, days],
    queryFn: ({ signal }) => apiRequest(`/sla/host/${hostId}?days=${days}`, { signal }),
    enabled: hostId != null,
  });
}

export function useSlaTargets() {
  return useQuery<SlaTarget[]>({
    queryKey: ['sla-targets'],
    queryFn: ({ signal }) => apiRequest('/sla/targets', { signal }),
  });
}

export function useSlaCompliance(hostId: number | null = null, groupId: number | null = null) {
  const params = new URLSearchParams();
  if (hostId != null) params.set('host_id', String(hostId));
  if (groupId != null) params.set('group_id', String(groupId));
  return useQuery<SlaComplianceRow[]>({
    queryKey: ['sla-compliance', hostId, groupId],
    queryFn: ({ signal }) => apiRequest(`/sla/compliance?${params}`, { signal }),
  });
}

export function useSlaComplianceHistory(hostId: number | null = null, limit = 20) {
  const params = new URLSearchParams();
  if (hostId != null) params.set('host_id', String(hostId));
  params.set('limit', String(limit));
  return useQuery<SlaComplianceChange[]>({
    queryKey: ['sla-compliance-history', hostId, limit],
    queryFn: ({ signal }) => apiRequest(`/sla/compliance/history?${params}`, { signal }),
  });
}

export function useAvailabilitySummary(
  groupId: number | null = null,
  days = 7,
  /** Refetch on this interval (ms); the Dashboard passes its refresh interval. */
  refetchInterval: number | false = false,
) {
  const params = new URLSearchParams();
  params.set('days', String(days));
  if (groupId) params.set('group_id', String(groupId));
  return useQuery<AvailabilitySummary>({
    queryKey: ['availability-summary', groupId, days],
    queryFn: ({ signal }) => apiRequest(`/availability/summary?${params}`, { signal }),
    refetchInterval,
  });
}

/** GET path of the Availability list as a CSV file: the same period and group. */
export function availabilityExportPath(groupId: number | null, days: number): string {
  return `/api/availability/summary/export${queryString({ group_id: groupId, days })}`;
}

/** GET path of the SLA list as a CSV file: the same period, group and device search. */
export function slaExportPath(days: number, search = '', groupId: number | null = null): string {
  return `/api/sla/summary/export${queryString({ group_id: groupId, days, q: search.trim() })}`;
}

export function useAvailabilityOutages(
  params: { groupId?: number | null; hostId?: number | null; days?: number; limit?: number } = {},
) {
  const qs = new URLSearchParams();
  if (params.groupId) qs.set('group_id', String(params.groupId));
  if (params.hostId != null) qs.set('host_id', String(params.hostId));
  if (params.days) qs.set('days', String(params.days));
  qs.set('limit', String(params.limit ?? 200));
  return useQuery<{ outages: AvailabilityOutage[] }>({
    queryKey: ['availability-outages', params.groupId ?? null, params.hostId ?? null, params.days ?? 7, params.limit ?? 200],
    queryFn: ({ signal }) => apiRequest(`/availability/outages?${qs}`, { signal }),
  });
}

export function useAvailabilityTransitions(
  params: { groupId?: number | null; hostId?: number | null; days?: number; limit?: number } = {},
) {
  const qs = new URLSearchParams();
  if (params.groupId) qs.set('group_id', String(params.groupId));
  if (params.hostId != null) qs.set('host_id', String(params.hostId));
  if (params.days) qs.set('days', String(params.days));
  qs.set('limit', String(params.limit ?? 500));
  return useQuery<{ transitions: AvailabilityTransition[] }>({
    queryKey: ['availability-transitions', params.groupId ?? null, params.hostId ?? null, params.days ?? null, params.limit ?? 500],
    queryFn: ({ signal }) => apiRequest(`/availability/transitions?${qs}`, { signal }),
  });
}

export function useCapacityPlanning(params: {
  metric: string;
  range: string;
  group?: number | null;
  projectionDays?: number;
  /** Value to estimate a time-to-reach for; omit when the metric has no meaningful limit. */
  threshold?: number | null;
}) {
  const qs = new URLSearchParams();
  qs.set('metric', params.metric);
  qs.set('range', params.range);
  if (params.group) qs.set('group', String(params.group));
  qs.set('projection_days', String(params.projectionDays ?? 90));
  if (params.threshold != null) qs.set('threshold', String(params.threshold));
  return useQuery<CapacityPlanningResponse>({
    queryKey: ['capacity-planning', params.metric, params.range, params.group ?? null, params.projectionDays ?? 90, params.threshold ?? null],
    queryFn: ({ signal }) => apiRequest(`/metrics/capacity-planning?${qs}`, { signal }),
    // Keep the chart on screen while a new threshold or filter loads.
    placeholderData: keepPreviousData,
  });
}

export function useInterfaceCapacity(params: {
  range: string;
  group?: number | null;
  threshold: number;
  stat: string;
  limit?: number;
}) {
  const qs = new URLSearchParams();
  qs.set('range', params.range);
  if (params.group) qs.set('group', String(params.group));
  qs.set('threshold', String(params.threshold));
  qs.set('stat', params.stat);
  qs.set('limit', String(params.limit ?? 50));
  return useQuery<InterfaceCapacityResponse>({
    queryKey: ['interface-capacity', params.range, params.group ?? null, params.threshold, params.stat, params.limit ?? 50],
    queryFn: ({ signal }) => apiRequest(`/metrics/interface-capacity?${qs}`, { signal }),
    placeholderData: keepPreviousData,
  });
}

// ── Mutations ────────────────────────────────────────────────────────────

function invalidateAlerts(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
  qc.invalidateQueries({ queryKey: ['monitoring-summary'] });
  qc.invalidateQueries({ queryKey: ['monitoring-alert-changes'] });
}

/** An acknowledgement: `expiresMinutes` > 0 makes it run out (the alert opens again); `note` is kept on the alert. */
export interface AlertAckOptions {
  expiresMinutes?: number | null;
  note?: string;
}

/** Acknowledge one alert: its id, or its id with `AlertAckOptions`. */
export function useAcknowledgeAlert() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; acknowledged: boolean }, Error, number | ({ alertId: number } & AlertAckOptions)>({
    mutationFn: (arg) => {
      const { alertId, expiresMinutes, note } = typeof arg === 'number' ? { alertId: arg } : arg;
      const body = {
        ...(expiresMinutes ? { expires_minutes: expiresMinutes } : {}),
        ...(note?.trim() ? { note: note.trim() } : {}),
      };
      return apiRequest(`/monitoring/alerts/${alertId}/acknowledge`, {
        method: 'POST',
        ...(Object.keys(body).length ? { body } : {}),
      });
    },
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** An operator resolves one alert (`note` kept on it): the next occurrence of its condition is a new alert. */
export function useResolveAlert() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; resolved: boolean }, Error, { alertId: number; note?: string }>({
    mutationFn: ({ alertId, note }) =>
      apiRequest(`/monitoring/alerts/${alertId}/resolve`, {
        method: 'POST',
        ...(note?.trim() ? { body: { note: note.trim() } } : {}),
      }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** Make a user (by username; '' for none) an alert's owner. */
export function useSetAlertOwner() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; owner: string }, Error, { alertId: number; owner: string }>({
    mutationFn: ({ alertId, owner }) =>
      apiRequest(`/monitoring/alerts/${alertId}/owner`, { method: 'PUT', body: { owner } }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** Keep a note on an alert, under the signed-in user's name. */
export function useAddAlertNote() {
  const qc = useQueryClient();
  return useMutation<AlertNote, Error, { alertId: number; body: string }>({
    mutationFn: ({ alertId, body }) =>
      apiRequest(`/monitoring/alerts/${alertId}/notes`, { method: 'POST', body: { body } }),
    onSuccess: (_note, { alertId }) => qc.invalidateQueries({ queryKey: monitoringAlertKey(alertId) }),
  });
}

export function useBulkAcknowledgeAlerts() {
  const qc = useQueryClient();
  return useMutation<{ acknowledged: number }, Error, number[]>({
    mutationFn: (alertIds) =>
      apiRequest('/monitoring/alerts/bulk-acknowledge', {
        method: 'POST',
        body: { alert_ids: alertIds },
      }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** Resolve many open or acknowledged alerts at once. */
export function useBulkResolveAlerts() {
  const qc = useQueryClient();
  return useMutation<{ resolved: number }, Error, number[]>({
    mutationFn: (alertIds) =>
      apiRequest('/monitoring/alerts/bulk-resolve', { method: 'POST', body: { alert_ids: alertIds } }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/**
 * The Alerts tab's filters an acknowledge- or resolve-matching request
 * applies (the list's own, without the state filter and paging).
 */
export interface AlertMatchFilter {
  host_id?: number | null;
  rule_id?: number | null;
  severity?: string;
  q?: string;
  metric?: string;
  source?: string;
  /** The alerts this user owns ('' : nobody's); absent: any owner. */
  owner?: string | null;
  /** The alerts about one thing (`MonitoringAlertsQuery`). */
  subject_kind?: AlertSubjectKind | '';
  subject_ref?: string;
  /** The alerts of one group (`MonitoringAlertsQuery`). */
  group_by?: AlertGroupBy | '';
  group_key?: string;
}

/** The request body of the filters, for the actions on every matching alert. */
export function matchFilterBody(filter: AlertMatchFilter) {
  return {
    host_id: filter.host_id ?? null,
    rule_id: filter.rule_id ?? null,
    severity: filter.severity || null,
    q: filter.q ?? '',
    metric: filter.metric || null,
    source: filter.source ?? '',
    ...(filter.owner != null ? { owner: filter.owner } : {}),
    ...(filter.subject_kind && filter.subject_ref
      ? { subject_kind: filter.subject_kind, subject_ref: filter.subject_ref }
      : {}),
    ...(filter.group_by && filter.group_key ? { group_by: filter.group_by, group_key: filter.group_key } : {}),
  };
}

/** The filters and state filter a resolve-matching request applies. */
export type AlertResolveMatch = AlertMatchFilter & { state: NonNullable<MonitoringAlertsQuery['state']> };

/** Count the alerts "Resolve all matching" would resolve; nothing changes. */
export function usePreviewResolveMatchingAlerts() {
  return useMutation<{ matching: number; max_id: number }, Error, AlertResolveMatch>({
    mutationFn: ({ state, ...filter }) =>
      apiRequest('/monitoring/alerts/resolve-matching', {
        method: 'POST',
        body: { ...matchFilterBody(filter), state, preview: true },
      }),
  });
}

/** Resolve every alert the filters match, on every page, up to the preview's `max_id`. */
export function useResolveMatchingAlerts() {
  const qc = useQueryClient();
  return useMutation<{ resolved: number; change_id?: number | null }, Error, AlertResolveMatch & { max_id: number }>({
    mutationFn: ({ state, max_id, ...filter }) =>
      apiRequest('/monitoring/alerts/resolve-matching', {
        method: 'POST',
        body: { ...matchFilterBody(filter), state, max_id },
      }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** Acknowledge every unacknowledged alert the filters match, on every page. */
export function useAcknowledgeMatchingAlerts() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; acknowledged: number; change_id?: number | null }, Error, AlertMatchFilter>({
    mutationFn: (filter) =>
      apiRequest('/monitoring/alerts/acknowledge-matching', {
        method: 'POST',
        body: matchFilterBody(filter),
      }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

/** A bulk acknowledge or resolve that can still be undone, with what an undo would do. */
export interface AlertBulkChange {
  id: number;
  action: 'acknowledge' | 'resolve';
  created_by: string;
  created_at: string;
  /** The alerts an undo would restore. */
  alerts: number;
  /** Alerts of the change the caller may not change. */
  skipped: number;
  /** Alerts their source or another user changed since. */
  changed_since: number;
}

export function fetchAlertBulkChanges(signal?: AbortSignal) {
  return apiRequest<{ changes: AlertBulkChange[] }>('/monitoring/alert-changes', { signal });
}

export function useAlertBulkChanges() {
  return useQuery({ queryKey: ['monitoring-alert-changes'], queryFn: ({ signal }) => fetchAlertBulkChanges(signal) });
}

export function useUndoAlertBulkChange() {
  const qc = useQueryClient();
  return useMutation<{ restored: number; skipped: number; changed_since: number }, Error, number>({
    mutationFn: (changeId) => apiRequest(`/monitoring/alert-changes/${changeId}/undo`, { method: 'POST' }),
    onSuccess: () => invalidateAlerts(qc),
  });
}

export interface AlertRuleCreate {
  name: string;
  metric: string;
  operator: string;
  value: number;
  severity: string;
  consecutive?: number;
  cooldown_minutes: number;
  escalate_after_minutes: number;
  escalate_to?: string;
  description?: string;
  /** null clears the scope when a rule is edited. */
  host_id?: number | null;
  group_id?: number | null;
  channel_ids?: string[];
  /** The escalation policy its alerts follow; null: the default policy. */
  escalation_policy_id?: number | null;
  /** "all" or "critical" for a per-interface metric, "" for any other (the server answers 400 otherwise). */
  interface_scope?: InterfaceScope;
  /** Optional glob over the interface name (at most 128 characters); "" for none. */
  interface_match?: string;
  /** The utilization percent an if_days_to_threshold rule counts the days to; null otherwise. */
  capacity_threshold_pct?: number | null;
  /** threshold (the value), rate_of_change (its change per minute) or no_data (no value read). */
  rule_type?: AlertRuleType;
  /** A second level that raises the alert at critical; null for one level. */
  critical_value?: number | null;
  /** An open alert resolves only once the value is back past this; null: when the trigger is false. */
  reset_value?: number | null;
  /** Minutes the condition must hold before the rule fires (0: none). */
  duration_minutes?: number;
  /** null clears them. */
  conditions?: AlertRuleConditions | null;
  site_id?: number | null;
  tag_id?: number | null;
  device_type?: string;
  schedule_days?: number;
  schedule_start?: string;
  schedule_end?: string;
  schedule_time_zone?: string;
}

/** One stretch over which a tested rule's alert would have been open. */
export interface AlertRuleTestFiring {
  started_at: string;
  /** Null: still open at the end of the window. */
  ended_at: string | null;
  severity: string;
  peak: number | null;
  polls: number;
}

/** POST /api/monitoring/rules/test: when a rule would have fired over the stored samples. */
export interface AlertRuleTestResult {
  metric: string;
  hours: number;
  start: string;
  end: string;
  hosts: { host_id: number; hostname: string; samples: number; firings: AlertRuleTestFiring[] }[];
  hosts_truncated: boolean;
  samples_truncated: boolean;
  firing_hosts: number;
  firings: number;
}

export function useTestAlertRule() {
  return useMutation<AlertRuleTestResult, Error, AlertRuleCreate & { hours?: number }>({
    mutationFn: (data) => apiRequest('/monitoring/rules/test', { method: 'POST', body: data }),
  });
}

export function useCreateAlertRule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: AlertRuleCreate) =>
      apiRequest('/monitoring/rules', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alert-rules'] }),
  });
}

export function useUpdateAlertRule() {
  const qc = useQueryClient();
  return useMutation<AlertRule, Error, { id: number; data: Partial<AlertRuleCreate> & { enabled?: boolean } }>({
    mutationFn: ({ id, data }) =>
      apiRequest(`/monitoring/rules/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alert-rules'] }),
  });
}

export function useDeleteAlertRule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/monitoring/rules/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alert-rules'] }),
  });
}

// ── Critical interfaces ───────────────────────────────────────────────────

/** Why an interface is critical: flagged by an operator, or linked (CDP/LLDP)
 *  to another inventory device while `critical_links_auto` is on. */
export type CriticalInterfaceSource = 'manual' | 'link';

export interface CriticalInterface {
  if_name: string;
  source: CriticalInterfaceSource;
}

/** Why a port counts when it is down (the first four), or does not. */
export type PortDownReason =
  | 'critical'
  | 'port_channel'
  | 'port_channel_member'
  | 'network'
  | 'end_device'
  | 'unknown';

export interface PortDownVerdict {
  if_name: string;
  counts: boolean;
  reason: PortDownReason;
  /** The last known neighbor's name, or ''. */
  neighbor: string;
}

/** GET/PUT /api/monitoring/hosts/{host_id}/critical-interfaces. */
export interface CriticalInterfaces {
  host_id: number;
  /** Echoes the `critical_links_auto` monitoring setting. */
  auto_links: boolean;
  interfaces: CriticalInterface[];
  /** Whether each port counts when it is down; only with the interface down alert scope `network_links`. */
  ports?: PortDownVerdict[];
}

export const criticalInterfacesKey = (hostId: number | null) => ['critical-interfaces', hostId] as const;

export function useCriticalInterfaces(hostId: number | null) {
  return useQuery<CriticalInterfaces>({
    queryKey: criticalInterfacesKey(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/critical-interfaces`, { signal }),
    enabled: hostId != null,
  });
}

/** Replaces the whole flagged (manual) set of a host; answers the same shape as the GET. */
export function useSetCriticalInterfaces() {
  const qc = useQueryClient();
  return useMutation<CriticalInterfaces, Error, { hostId: number; ifNames: string[] }>({
    mutationFn: ({ hostId, ifNames }) =>
      apiRequest(`/monitoring/hosts/${hostId}/critical-interfaces`, {
        method: 'PUT',
        body: { if_names: ifNames },
      }),
    onSuccess: (data, { hostId }) => {
      qc.setQueryData(criticalInterfacesKey(hostId), data);
      void qc.invalidateQueries({ queryKey: criticalInterfacesKey(hostId) });
    },
  });
}

/** One interface of GET /api/monitoring/hosts/{host_id}/interfaces. */
export interface InterfaceChoice {
  if_index: number | null;
  name: string;
  alias: string;
  if_type: number | null;
  if_type_name: string | null;
  status: string;
  speed_mbps: number | null;
  /** Monitored in the last poll (false: left out; null: not reported by the device now). */
  monitored: boolean | null;
  /** Why it was left out: its own choice ("setting"), its type or its name. */
  skip_reason: '' | 'setting' | 'type' | 'name';
  /** The skip rule that would leave it out under "By rules", whatever its choice. */
  rule_reason: '' | 'type' | 'name';
  /** The stored choice: always (true), never (false) or by the rules (null). */
  setting_monitored: boolean | null;
  in_bandwidth_mbps: number | null;
  out_bandwidth_mbps: number | null;
}

export interface InterfaceChoices {
  host_id: number;
  interfaces: InterfaceChoice[];
  /** Names of the common interface type numbers. */
  type_names: Record<string, string>;
}

export interface InterfaceChoiceUpdate {
  if_name: string;
  monitored: boolean | null;
  in_bandwidth_mbps: number | null;
  out_bandwidth_mbps: number | null;
}

export const interfaceChoicesKey = (hostId: number | null) => ['interface-choices', hostId] as const;

export function useInterfaceChoices(hostId: number | null) {
  return useQuery<InterfaceChoices>({
    queryKey: interfaceChoicesKey(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/interfaces`, { signal }),
    enabled: hostId != null,
  });
}

/** Set one interface's monitored choice and bandwidth override. */
export function useSetInterfaceChoice() {
  const qc = useQueryClient();
  return useMutation<InterfaceChoices, Error, { hostId: number; choice: InterfaceChoiceUpdate }>({
    mutationFn: ({ hostId, choice }) =>
      apiRequest(`/monitoring/hosts/${hostId}/interfaces`, { method: 'PUT', body: choice }),
    onSuccess: (data, { hostId }) => {
      qc.setQueryData(interfaceChoicesKey(hostId), data);
    },
  });
}

export interface SuppressionCreate {
  name: string;
  starts_at: string;
  ends_at: string;
  metric?: string;
  reason?: string;
  host_id?: number;
  group_id?: number;
  recurrence?: 'none' | 'daily' | 'weekly' | 'monthly';
  weekday_mask?: number;
}

export function useCreateSuppression() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: SuppressionCreate) =>
      apiRequest('/monitoring/suppressions', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alert-suppressions'] }),
  });
}

export function useDeleteSuppression() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/monitoring/suppressions/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alert-suppressions'] }),
  });
}

export interface SlaTargetCreate {
  name: string;
  metric: string;
  target_value: number;
  warning_value: number;
  host_id?: number | null;
  group_id?: number | null;
  window_days?: number;
  /** '' for a target of hosts. */
  provider?: string;
  entity_type?: string;
}

export function useCreateSlaTarget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: SlaTargetCreate) =>
      apiRequest('/sla/targets', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sla-targets'] }),
  });
}

export function useUpdateSlaTarget() {
  const qc = useQueryClient();
  return useMutation<SlaTarget, Error, { id: number; data: Partial<SlaTargetCreate> & { enabled?: boolean } }>({
    mutationFn: ({ id, data }) =>
      apiRequest(`/sla/targets/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sla-targets'] }),
  });
}

export function useDeleteSlaTarget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/sla/targets/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sla-targets'] }),
  });
}

/** Admin: roll up and evaluate every enabled SLA target now. */
export function useEvaluateSla() {
  const qc = useQueryClient();
  return useMutation<SlaEvaluateResult, Error, void>({
    mutationFn: () => apiRequest('/sla/evaluate', { method: 'POST' }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['sla-compliance'] });
      qc.invalidateQueries({ queryKey: ['sla-compliance-history'] });
      qc.invalidateQueries({ queryKey: ['sla-summary'] });
      qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
    },
  });
}

/** The answer of a poll of one device: the sweep's figures, and `message` saying why it was left out. */
export interface HostPollNowResult {
  host_id: number;
  enabled: boolean;
  hosts_polled: number;
  alerts_created: number;
  errors: number;
  message: string;
}

/** Poll one device now (the device page's Poll now); needs write access to its group. */
export function usePollHostNow(hostId: number) {
  const qc = useQueryClient();
  return useMutation<HostPollNowResult, Error, void>({
    mutationFn: () => apiRequest(`/monitoring/hosts/${hostId}/poll-now`, { method: 'POST' }),
    onSuccess: () => {
      for (const key of [
        'device-poll-history',
        'device-health',
        'device-alerts',
        'metrics',
        'interface-timeseries',
        'interface-choices',
        'monitoring-polls',
        'monitoring-alerts',
      ]) {
        void qc.invalidateQueries({ queryKey: [key] });
      }
    },
  });
}

// ── Streaming poll-now ───────────────────────────────────────────────────

export async function streamPollNow(
  onEvent: (event: PollNowEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  };
  const csrf = getCsrfToken();
  if (csrf) headers['X-CSRF-Token'] = csrf;

  const res = await fetch('/api/monitoring/poll-now/stream', {
    method: 'POST',
    credentials: 'include',
    headers,
    signal,
  });

  if (!res.ok || !res.body) {
    // A 409 (a poll is already running) and other errors carry the API's
    // JSON error body: show its message, not the raw JSON.
    const text = await res.text().catch(() => '');
    let message: string | null = null;
    try {
      message = errorMessage(JSON.parse(text));
    } catch {
      /* not JSON */
    }
    throw new Error(message || text || `Poll stream failed: ${res.status}`);
  }

  await readStreamChunks(res.body, '\n\n', (block) => {
    const payload = sseEventData(block);
    if (!payload) return;
    try {
      onEvent(JSON.parse(payload) as PollNowEvent);
    } catch {
      // ignore non-JSON heartbeats
    }
  });
}

// ── Syslog Events ──────────────────────────────────────────────────────────

export interface SyslogEvent {
  /** The stored row's id. */
  id?: number;
  received_at?: string;
  host_id?: number;
  hostname?: string;
  /** The address the event came from (also for a source that is no inventory host). */
  source_ip?: string;
  severity?: string;
  /** `syslog` or `trap`. */
  event_type?: string;
  /** A trap's snmpTrapOID (`1.3.6.1.6.3.1.1.5.3`); empty for syslog. */
  oid?: string;
  /** A trap: `<name>: <varbinds>` from the trap registry (docs/snmp-traps.md). */
  message?: string;
  event_data?: string;
  /** The syslog priority's facility code (`23`); empty for a trap. */
  facility?: string;
  /** `udp`, `tcp` or `tls`. */
  transport?: string;
  /** The sender is an inventory host (`host_id` set); false: an unknown source. */
  in_inventory?: boolean;
  /** The alert the event raised or counted on, else null. */
  alert?: EventAlert | null;
}

/**
 * The monitoring alert a received event raised or counted on, and the rule
 * that raised it (`netcontrol/event_alerts.py`). `rule_source`: `syslog`,
 * `trap` or `security_event`.
 */
export interface EventAlert {
  id: number;
  rule_key: string;
  rule_name: string;
  rule_source: string;
  severity: string;
  acknowledged: boolean;
}

/** A rule the event raises or clears (`syslog_rules.explain_message`, `trap_rules.explain_trap`). */
export interface EventRuleMatch {
  key: string;
  name: string;
  builtin: boolean;
  enabled: boolean;
  action: 'raise' | 'clear' | string;
  instance: string;
}

export interface EventVarbind {
  oid: string;
  /** The MIB object's name, '' when unknown. */
  name: string;
  index: string;
  value: string;
  /** The value as text (an enum's name). */
  label: string;
}

/**
 * The decoded fields of an event: a syslog message's tag, program and text,
 * or a trap's name, OID and varbinds; both with the rules it matches.
 */
export interface EventDecoded {
  matches: EventRuleMatch[];
  config_change?: boolean;
  repoll?: string | boolean;
  /** Syslog. */
  tag?: string;
  match_tag?: string;
  text?: string;
  program?: string;
  /** Trap. */
  name?: string;
  trap_oid?: string;
  varbinds?: EventVarbind[];
  syslog_line?: string;
}

/** GET /metrics/events/{id}: one event, its decoded fields and its alert. */
export interface SyslogEventDetail extends SyslogEvent {
  id: number;
  ip_address?: string | null;
  /** The facility's name (`local7`), else its code. */
  facility_name?: string;
  /** A syslog message as received, priority included. */
  raw?: string;
  /** Null for a trap that cannot be decoded again (SNMPv3, or cut at 1000 bytes). */
  decoded: EventDecoded | null;
}

export function useSyslogEvent(id: number | null) {
  return useQuery<SyslogEventDetail>({
    queryKey: ['syslog-event', id],
    queryFn: ({ signal }) => apiRequest(`/metrics/events/${id}`, { signal }),
    enabled: id != null,
  });
}

/** The event viewer's filters (GET /metrics/events and /metrics/event-volume). */
export interface SyslogEventsFilter {
  hostId?: number;
  severity?: string;
  eventType?: string;
  /** Message, sender address, hostname, OID or facility contains this (server side). */
  q?: string;
  /** Received in the last this many hours, counted when the request is sent (overrides `since`). */
  lastHours?: number;
  /** Received at or after this (`YYYY-MM-DD HH:MM:SS` UTC or ISO). */
  since?: string;
  /** Received before this. */
  until?: string;
}

export interface SyslogEventsParams extends SyslogEventsFilter {
  limit?: number;
  offset?: number;
}

/** One page of events and how many match the filter, every page. */
export interface SyslogEventsPage {
  events: SyslogEvent[];
  total: number;
}

function eventFilterQuery(params: SyslogEventsFilter): Record<string, string | number> {
  return {
    event_type: params.eventType || 'syslog',
    ...(params.hostId != null ? { host_id: params.hostId } : {}),
    ...(params.severity ? { severity: params.severity } : {}),
    ...(params.q ? { q: params.q } : {}),
    ...(params.lastHours ? { last_hours: params.lastHours } : {}),
    ...(params.since && !params.lastHours ? { since: params.since } : {}),
    ...(params.until && !params.lastHours ? { until: params.until } : {}),
  };
}

/** The query sent: a `last_hours` window becomes `since`, counted now. */
function eventRequestQuery(query: Record<string, string | number>): Record<string, string | number> {
  const { last_hours: lastHours, ...rest } = query;
  if (!lastHours) return rest;
  return { ...rest, since: new Date(Date.now() - Number(lastHours) * 3_600_000).toISOString() };
}

/** GET path of the event viewer as a CSV file: the same filters, every page (a `last_hours` window counted now). */
export function syslogEventsExportPath(params: SyslogEventsFilter): string {
  return `/api/metrics/events/export${queryString(eventRequestQuery(eventFilterQuery(params)))}`;
}

/** One server page of received syslog messages or traps, newest first, filtered on the server. */
export function useSyslogEvents(params: SyslogEventsParams) {
  const query = {
    ...eventFilterQuery(params),
    limit: params.limit ?? EVENTS_PAGE_SIZE,
    offset: params.offset ?? 0,
    with_total: 'true',
  };
  return useQuery<SyslogEventsPage>({
    queryKey: ['syslog-events', query],
    queryFn: ({ signal }) => apiRequest(`/metrics/events${queryString(eventRequestQuery(query))}`, { signal }),
    // Keep the current page on screen while the next one or a new filter loads.
    placeholderData: keepPreviousData,
  });
}

/** Rows on one page of Monitoring > Events. */
export const EVENTS_PAGE_SIZE = 100;

/** GET /metrics/event-volume: matching events per hour or day (UTC) and severity, and the top senders. */
export interface EventVolume {
  bucket: 'hour' | 'day';
  since: string;
  until: string;
  /** Days received events are kept (the monitoring setting). */
  retention_days: number;
  buckets: { start: string; severity: string; count: number }[];
  senders: { host_id: number | null; hostname: string | null; source_ip: string; count: number }[];
}

export function useEventVolume(params: SyslogEventsFilter) {
  const query = eventFilterQuery(params);
  return useQuery<EventVolume>({
    queryKey: ['syslog-event-volume', query],
    queryFn: ({ signal }) => apiRequest(`/metrics/event-volume${queryString(eventRequestQuery(query))}`, { signal }),
    placeholderData: keepPreviousData,
  });
}

/** A saved search of Monitoring > Events: the URL filters it restores. */
export interface EventSavedSearch {
  id: number;
  name: string;
  /** Query parameters of the Events list (`type`, `severity`, `q`, `range`, `since`, `until`). */
  filters: Record<string, string>;
  created_at?: string;
}

const EVENT_SEARCHES_KEY = ['event-saved-searches'];

/** The signed-in user's saved event searches, by name. */
export function useEventSavedSearches() {
  return useQuery<EventSavedSearch[]>({
    queryKey: EVENT_SEARCHES_KEY,
    queryFn: ({ signal }) => apiRequest('/metrics/event-searches', { signal }),
  });
}

/** Save the filters under a name (one of the same name is replaced). */
export function useSaveEventSearch() {
  const qc = useQueryClient();
  return useMutation<{ id: number; name: string }, Error, { name: string; filters: Record<string, string> }>({
    mutationFn: (body) => apiRequest('/metrics/event-searches', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: EVENT_SEARCHES_KEY }),
  });
}

export function useDeleteEventSearch() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, number>({
    mutationFn: (id) => apiRequest(`/metrics/event-searches/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: EVENT_SEARCHES_KEY }),
  });
}

// ── OID Profiles ───────────────────────────────────────────────────────────

export interface OidProfile {
  id: number;
  name: string;
  vendor?: string;
  device_type?: string;
  description?: string;
  oids_json?: string;
  /** Assignment: the hosts and inventory groups it applies to ([]: none). */
  host_ids?: number[];
  group_ids?: number[];
}

export interface OidProfilePayload {
  name: string;
  vendor: string;
  device_type: string;
  description: string;
  oids_json: string;
  host_ids: number[];
  group_ids: number[];
}

export function useOidProfiles(vendor?: string | null, enabled = true) {
  const qs = vendor ? `?vendor=${encodeURIComponent(vendor)}` : '';
  return useQuery<{ profiles: OidProfile[] } | OidProfile[]>({
    queryKey: ['oid-profiles', vendor ?? ''],
    queryFn: ({ signal }) => apiRequest(`/oid-profiles${qs}`, { signal }),
    enabled,
  });
}

export function useOidProfile(id: number | null) {
  return useQuery<OidProfile>({
    queryKey: ['oid-profile', id],
    queryFn: ({ signal }) => apiRequest(`/oid-profiles/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useCreateOidProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: OidProfilePayload) =>
      apiRequest('/oid-profiles', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['oid-profiles'] }),
  });
}

export function useUpdateOidProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: OidProfilePayload }) =>
      apiRequest(`/oid-profiles/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['oid-profiles'] }),
  });
}

export function useDeleteOidProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/oid-profiles/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['oid-profiles'] }),
  });
}

// ── Custom pollers: uploaded MIBs, the walk tool, a host's latest values ────

export interface SnmpMib {
  id: number;
  module: string;
  filename: string;
  object_count: number;
  /** Parents no uploaded MIB defines (comma separated): their objects were left out. */
  unresolved: string;
  uploaded_by: string;
  uploaded_at: string;
}

export interface SnmpMibObject {
  module: string;
  name: string;
  oid: string;
  /** scalar, table, row, column, node or notification. */
  kind: string;
  syntax: string;
  enums: Record<string, string>;
}

export function useSnmpMibs() {
  return useQuery<{ mibs: SnmpMib[] }>({
    queryKey: ['snmp-mibs'],
    queryFn: ({ signal }) => apiRequest('/snmp-mibs', { signal }),
  });
}

export function useSnmpMibObjects(q: string) {
  const text = q.trim();
  return useQuery<{ objects: SnmpMibObject[] }>({
    queryKey: ['snmp-mib-objects', text],
    queryFn: ({ signal }) => apiRequest(`/snmp-mibs/objects?q=${encodeURIComponent(text)}&limit=30`, { signal }),
    enabled: text.length >= 2,
  });
}

export function useUploadSnmpMib() {
  const qc = useQueryClient();
  return useMutation<SnmpMib & { unresolved: string[] }, Error, { filename: string; content: string }>({
    mutationFn: (body) => apiRequest('/snmp-mibs', { method: 'POST', body }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['snmp-mibs'] });
      void qc.invalidateQueries({ queryKey: ['snmp-mib-objects'] });
    },
  });
}

export function useDeleteSnmpMib() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/snmp-mibs/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['snmp-mibs'] });
      void qc.invalidateQueries({ queryKey: ['snmp-mib-objects'] });
    },
  });
}

export interface OidWalkRow {
  oid: string;
  value: string;
  /** MODULE::name.<instance> of the uploaded MIB object, '' when none. */
  name: string;
  /** The enum name of the value, '' when none. */
  enum: string;
}

export interface OidWalkResult {
  host_id: number;
  oid: string;
  rows: OidWalkRow[];
  truncated: boolean;
  error: string;
}

export function useOidWalk() {
  return useMutation<OidWalkResult, Error, { host_id: number; oid: string; max_rows?: number }>({
    mutationFn: (body) => apiRequest('/oid-profiles/walk', { method: 'POST', body }),
  });
}

export interface CustomOidValue {
  metric: string;
  /** The table row's name, '' for a scalar. */
  row_label: string;
  label: string;
  num_value: number | null;
  text_value: string | null;
  read_at: string;
}

export function useHostCustomValues(hostId: number | null, enabled = true) {
  return useQuery<{ host_id: number; values: CustomOidValue[] }>({
    queryKey: ['host-custom-values', hostId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/custom-values`, { signal }),
    enabled: enabled && hostId != null,
  });
}

// ── Topology availability (API-collected devices, sites, links) ─────────────

export type TopologyAvailabilityState = 'up' | 'degraded' | 'down' | 'unknown';

export interface TopologyAvailabilityFilters {
  provider?: string | null;
  orgRef?: number | null;
  entityType?: string | null;
  /** One entity (outages and transitions only). */
  entityId?: string | null;
  days?: number;
  limit?: number;
}

export interface TopologyAvailabilityEntity {
  provider: string;
  org_ref: number;
  org_name: string;
  entity_type: string;
  entity_id: string;
  name: string;
  site: string;
  model: string;
  host_id: number | null;
  raw_status: string;
  missing: boolean;
  current_state: TopologyAvailabilityState;
  last_change: string | null;
  first_seen: string | null;
  last_seen: string | null;
  outage_count: number;
  uptime_pct: number | null;
  up_seconds: number;
  degraded_seconds: number;
  down_seconds: number;
  unknown_seconds: number;
  /** An unresolved alert is about it (the summary list only). */
  alerting?: boolean;
  /** Covered by a mute: left out of the state counts, the Dashboard and notifications. */
  muted: boolean;
  /**
   * The mute that covers it; `site` (when sent) names a site mute's site, which an uplink or tunnel may not share.
   * `through_device`: it is the mute of the device at one of the entity's ends (an uplink, tunnel, link, service
   * or certificate of a muted device), so deleting it unmutes that device; `device_name` names it ('' when unknown).
   */
  mute:
    | (Pick<TopologyMute, 'id' | 'scope' | 'reason' | 'created_by' | 'created_at'> & {
        site?: string;
        through_device?: boolean;
        device_name?: string;
      })
    | null;
  /** Window means of what the vendor measures (null when it measures nothing: most entities). */
  avg_latency_ms?: number | null;
  jitter_ms?: number | null;
  avg_packet_loss_pct?: number | null;
  /** Traffic received / sent through the entity, bits per second (OPNsense tunnels and OpenVPN servers). */
  avg_in_bps?: number | null;
  avg_out_bps?: number | null;
  /** A source measures values of it by name (a vSphere host's CPU, a datastore's space). */
  has_values?: boolean;
  sla_status?: SlaStatus | null;
  /**
   * What it is down behind (the root cause): the `<type>:<id>` keys and
   * names of the down entities, and the ids of the down inventory hosts;
   * null (or absent) when it is not behind anything.
   */
  behind?: { keys: string[]; names: string[]; hosts: number[] } | null;
  /** The rule that marks it as not monitored (left out of the counts, raises nothing); null when none. */
  not_monitored?: TopologyRule | null;
}

/** The latest evaluation of one SLA target for one integration entity. */
export interface TopologySlaRow {
  target_id: number;
  target_name: string;
  metric: string;
  value: number | null;
  target_value: number;
  warning_value: number;
  status: SlaStatus;
  sample_count: number;
  window_days: number;
  window_start: string;
  window_end: string;
  evaluated_at: string;
  status_since: string;
}

/** GET /availability/topology/entity: one tracked entity for its detail view. */
export interface TopologyEntityDetail {
  period_days: number;
  window_start: string;
  window_end: string;
  entity: TopologyAvailabilityEntity;
  sla: TopologySlaRow[];
  /** The inventory device it is matched to. */
  host: { id: number; hostname: string; ip_address: string } | null;
  /** Its state, failover and expiry alerts, newest first. */
  alerts: MonitoringAlert[];
}

/** Which tracked entity: the four parts of its key. */
export type TopologyEntityRef = Pick<TopologyAvailabilityEntity, 'provider' | 'org_ref' | 'entity_type' | 'entity_id'>;

/** One raw measurement of a topology entity (each value null when not measured). */
export interface TopologyEntityMetricSample {
  sampled_at: string;
  latency_ms: number | null;
  jitter_ms: number | null;
  loss_pct: number | null;
  in_bps?: number | null;
  out_bps?: number | null;
}

/**
 * One value a source measures of an entity (a vSphere host's CPU, memory,
 * storage, disk latency or traffic), over the period.
 */
export interface TopologyEntityValueSeries {
  metric: string;
  label: string;
  /** `%`, `MHz`, `MB`, `bytes`, `ms`, `bps` or `days`. */
  unit: string;
  /** One per collection, oldest first; `value` is null where the collection did not read it (a gap). */
  samples: { sampled_at: string; value: number | null }[];
  /** One per day from the daily rollups, which outlive the raw samples. */
  daily: { day: string; avg: number | null; min: number | null; max: number | null; samples: number }[];
}

/** GET /availability/topology/metrics: the measurements of one entity. */
export interface TopologyEntityMetricHistory {
  provider: string;
  org_ref: number;
  entity_type: string;
  entity_id: string;
  period_days: number;
  window_start: string;
  window_end: string;
  summary: {
    avg_latency_ms: number | null;
    jitter_ms: number | null;
    avg_packet_loss_pct: number | null;
    avg_in_bps?: number | null;
    avg_out_bps?: number | null;
  };
  samples: TopologyEntityMetricSample[];
  /** The values measured by name; absent or empty when the source measures none. */
  values?: TopologyEntityValueSeries[];
}

export interface TopologyAvailabilityOrg {
  provider: string;
  org_ref: number;
  org_name: string;
  entity_count: number;
  /** Its last full collection (a cloud: the newest discovery of its accounts); null when never. */
  last_collection_at?: string | null;
  /** Its last status-only read, and the last one that worked; null when none. */
  last_status_read_at?: string | null;
  last_status_ok_at?: string | null;
  /** Why the last status read failed; empty when it worked. */
  status_read_error?: string;
}

export interface TopologyAvailabilitySummary {
  period_days: number;
  window_start: string;
  window_end: string;
  entity_count: number;
  up: number;
  degraded: number;
  down: number;
  unknown: number;
  /** Muted entities, in any state; up / degraded / down / unknown leave them out. */
  muted: number;
  /** Entities a rule marks as not monitored (and no mute covers), in any state. */
  not_monitored?: number;
  avg_uptime_pct: number | null;
  total_outages: number;
  orgs: TopologyAvailabilityOrg[];
  entities: TopologyAvailabilityEntity[];
}

export interface TopologyAvailabilityOutage {
  provider: string;
  org_ref: number;
  org_name: string;
  entity_type: string;
  entity_id: string;
  name: string;
  site: string;
  host_id: number | null;
  started_at: string;
  ended_at: string | null;
  ongoing: boolean;
  duration_seconds: number | null;
  /** The entity is muted now (listed only when the outages are read with `includeMuted`). */
  muted: boolean;
}

/** The outages list's filters; `includeMuted: false` leaves muted entities' outages out (before `limit`). */
export interface TopologyOutageFilters extends TopologyAvailabilityFilters {
  includeMuted?: boolean;
}

export interface TopologyAvailabilityTransition {
  id: number;
  provider: string;
  org_ref: number;
  entity_type: string;
  entity_id: string;
  name: string;
  site: string;
  old_state: TopologyAvailabilityState;
  new_state: TopologyAvailabilityState;
  transition_at: string;
  snapshot_ref: string;
}

function topologyAvailabilityQuery(f: TopologyAvailabilityFilters, defaultLimit?: number): string {
  const params = new URLSearchParams();
  if (f.provider) params.set('provider', f.provider);
  if (f.orgRef != null) params.set('org_ref', String(f.orgRef));
  if (f.entityType) params.set('entity_type', f.entityType);
  if (f.entityId) params.set('entity_id', f.entityId);
  params.set('days', String(f.days ?? 7));
  if (defaultLimit != null) params.set('limit', String(f.limit ?? defaultLimit));
  return params.toString();
}

export function useTopologyAvailabilitySummary(f: TopologyAvailabilityFilters = {}) {
  return useQuery<TopologyAvailabilitySummary>({
    queryKey: ['topology-availability-summary', f.provider ?? null, f.orgRef ?? null, f.entityType ?? null, f.days ?? 7],
    queryFn: ({ signal }) => apiRequest(`/availability/topology/summary?${topologyAvailabilityQuery(f)}`, { signal }),
  });
}

/** The measurements (latency, loss, traffic) of one tracked entity; idle while `entity` is null. */
export function useTopologyEntityMetrics(
  entity: Pick<TopologyAvailabilityEntity, 'provider' | 'org_ref' | 'entity_type' | 'entity_id'> | null,
  days = 7,
) {
  const params = new URLSearchParams({
    provider: entity?.provider ?? '',
    org_ref: String(entity?.org_ref ?? ''),
    entity_type: entity?.entity_type ?? '',
    entity_id: entity?.entity_id ?? '',
    days: String(days),
  });
  return useQuery<TopologyEntityMetricHistory>({
    queryKey: ['topology-entity-metrics', entity?.provider, entity?.org_ref, entity?.entity_type, entity?.entity_id, days],
    queryFn: ({ signal }) => apiRequest(`/availability/topology/metrics?${params.toString()}`, { signal }),
    enabled: entity != null,
  });
}

/** One tracked entity with its SLA rows, inventory device and alerts; idle while `entity` is null. */
export function useTopologyEntityDetail(entity: TopologyEntityRef | null, days = 7) {
  const params = new URLSearchParams({
    provider: entity?.provider ?? '',
    org_ref: String(entity?.org_ref ?? ''),
    entity_type: entity?.entity_type ?? '',
    entity_id: entity?.entity_id ?? '',
    days: String(days),
  });
  return useQuery<TopologyEntityDetail>({
    queryKey: ['topology-entity-detail', entity?.provider, entity?.org_ref, entity?.entity_type, entity?.entity_id, days],
    queryFn: ({ signal }) => apiRequest(`/availability/topology/entity?${params.toString()}`, { signal }),
    enabled: entity != null,
  });
}

/** The GET /availability/topology/outages query string: the filters, `limit` (200) and `include_muted`. */
export function topologyOutagesQuery(f: TopologyOutageFilters = {}): string {
  const params = new URLSearchParams(topologyAvailabilityQuery(f, 200));
  params.set('include_muted', String(f.includeMuted ?? true));
  return params.toString();
}

export function useTopologyAvailabilityOutages(f: TopologyOutageFilters = {}) {
  return useQuery<{ outages: TopologyAvailabilityOutage[] }>({
    queryKey: [
      'topology-availability-outages',
      f.provider ?? null,
      f.orgRef ?? null,
      f.entityType ?? null,
      f.entityId ?? null,
      f.days ?? 7,
      f.limit ?? 200,
      f.includeMuted ?? true,
    ],
    queryFn: ({ signal }) => apiRequest(`/availability/topology/outages?${topologyOutagesQuery(f)}`, { signal }),
  });
}

export function useTopologyAvailabilityTransitions(f: TopologyAvailabilityFilters = {}) {
  return useQuery<{ transitions: TopologyAvailabilityTransition[] }>({
    queryKey: [
      'topology-availability-transitions',
      f.provider ?? null,
      f.orgRef ?? null,
      f.entityType ?? null,
      f.entityId ?? null,
      f.days ?? 7,
      f.limit ?? 500,
    ],
    queryFn: ({ signal }) => apiRequest(`/availability/topology/transitions?${topologyAvailabilityQuery(f, 500)}`, { signal }),
  });
}

/**
 * A mute of one entity (and the uplinks and tunnels of a device) or of
 * everything at a site of one source. It lasts until it is deleted.
 */
export interface TopologyMute {
  id: number;
  provider: string;
  org_ref: number;
  scope: 'entity' | 'site';
  entity_type: string;
  entity_id: string;
  site: string;
  reason: string;
  created_by: string;
  created_at: string;
}

/** What the mute dialog is opened on: an availability entity or a Dashboard problem row. */
export interface TopologyMuteTarget {
  provider: string;
  org_ref: number;
  entity_type: string;
  entity_id: string;
  name: string;
  site: string;
}

export type TopologyMuteCreate = Pick<TopologyMute, 'provider' | 'org_ref' | 'scope' | 'reason'> &
  Partial<Pick<TopologyMute, 'entity_type' | 'entity_id' | 'site'>>;

/** One entity of a bulk mute (entity scope only). */
export type TopologyMuteEntityRef = Pick<TopologyMute, 'provider' | 'org_ref' | 'entity_type' | 'entity_id'>;

/** POST /availability/topology/mutes/bulk: 1 to 500 entities with one reason, all or nothing. */
export interface TopologyMuteBulkCreate {
  reason: string;
  entities: TopologyMuteEntityRef[];
}

/**
 * Refreshes what a mute changes: the availability summary and outages (the
 * outages list hides muted entities by default), an entity's detail, the
 * Dashboard and the Meraki alerts.
 */
export function invalidateTopologyMutes(qc: Pick<QueryClient, 'invalidateQueries'>) {
  qc.invalidateQueries({ queryKey: ['topology-availability-summary'] });
  qc.invalidateQueries({ queryKey: ['topology-entity-detail'] });
  qc.invalidateQueries({ queryKey: ['topology-availability-outages'] });
  qc.invalidateQueries({ queryKey: ['dashboard'] });
  qc.invalidateQueries({ queryKey: ['meraki-alerts'] });
}

export function useMuteTopologyEntity() {
  const qc = useQueryClient();
  return useMutation<{ mute: TopologyMute; acknowledged: number }, Error, TopologyMuteCreate>({
    mutationFn: (body) => apiRequest('/availability/topology/mutes', { method: 'POST', body }),
    onSuccess: () => invalidateTopologyMutes(qc),
  });
}

export function useUnmuteTopologyEntity() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, number>({
    mutationFn: (muteId) => apiRequest(`/availability/topology/mutes/${muteId}`, { method: 'DELETE' }),
    onSuccess: () => invalidateTopologyMutes(qc),
  });
}

/** Mutes many entities in one request; an already-muted entity is skipped (`created` false, reason and author kept); `acknowledged` counts the open host alerts acknowledged as `muted`. */
export function useBulkMuteTopologyEntities() {
  const qc = useQueryClient();
  return useMutation<{ mutes: Array<TopologyMute & { created: boolean }>; acknowledged: number }, Error, TopologyMuteBulkCreate>({
    mutationFn: (body) => apiRequest('/availability/topology/mutes/bulk', { method: 'POST', body }),
    onSuccess: () => invalidateTopologyMutes(qc),
  });
}

/** Deletes 1 to 500 mutes by id; ids already gone are skipped (not counted in `deleted`). */
export function useBulkUnmuteTopologyEntities() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; deleted: number }, Error, number[]>({
    mutationFn: (ids) => apiRequest('/availability/topology/mutes/bulk-delete', { method: 'POST', body: { ids } }),
    onSuccess: () => invalidateTopologyMutes(qc),
  });
}

// ── Cato checks (egress vs cloud allow-lists, shared hosts vs Azure) ────────

/** A finding of a server-side Cato check; both checks store the same row. */
export interface CatoCheckFinding {
  id: number;
  finding_key: string;
  cato_org_ref: number;
  cato_org_name: string;
  /** ``aws`` / ``azure`` / ``gcp``; empty for a note about the Cato account. */
  provider: string;
  resource_id: string;
  resource_name: string;
  public_ip: string;
  private_ip: string;
  protocol: string;
  ports: string;
  filter_name: string;
  rule_name: string;
  rule_id: string;
  kind: string;
  kind_label: string;
  severity: 'warning' | 'info';
  message: string;
  detail: Record<string, unknown>;
  status: 'open' | 'resolved';
  first_seen: string;
  last_seen: string;
  resolved_at: string;
  /** The tracked entity of its cloud resource (its detail `?entity=`); '' for none. */
  entity_key?: string;
}

export interface CatoCheckRunResult {
  ok: boolean;
  error?: string;
  findings: number;
  warnings: number;
  alerted: number;
}

export type CatoEgressFinding = CatoCheckFinding;
export type CatoEgressRunResult = CatoCheckRunResult;
export type CatoSharedHostFinding = CatoCheckFinding;

/** The path segment of each check under /api/monitoring. */
type CatoCheck = 'cato-egress' | 'cato-shared-hosts';

function useCatoCheckFindings(check: CatoCheck, includeResolved: boolean) {
  return useQuery<{ findings: CatoCheckFinding[] }>({
    queryKey: [`${check}-findings`, includeResolved],
    queryFn: ({ signal }) => apiRequest(`/monitoring/${check}/findings?include_resolved=${includeResolved}`, { signal }),
  });
}

function useRunCatoCheck(check: CatoCheck) {
  const qc = useQueryClient();
  return useMutation<CatoCheckRunResult, Error, void>({
    mutationFn: () => apiRequest(`/monitoring/${check}/run`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [`${check}-findings`] }),
  });
}

export function useCatoEgressFindings(includeResolved = false) {
  return useCatoCheckFindings('cato-egress', includeResolved);
}

/** Run the Cato egress vs cloud allow-list check now. */
export function useRunCatoEgressCheck() {
  return useRunCatoCheck('cato-egress');
}

export function useCatoSharedHostFindings(includeResolved = false) {
  return useCatoCheckFindings('cato-shared-hosts', includeResolved);
}

/** Run the Cato shared hosts vs Azure check now. */
export function useRunCatoSharedHostCheck() {
  return useRunCatoCheck('cato-shared-hosts');
}

// ── Not monitored rules ─────────────────────────────────────────────────────

/** The conditions of a rule; an entity must meet every one set ('' and null: not set). */
export interface TopologyRuleConditions {
  provider: string;
  org_ref: number | null;
  entity_type: string;
  raw_status: string;
  site: string;
  name_contains: string;
  down_days: number | null;
}

export interface TopologyRuleBody extends TopologyRuleConditions {
  reason: string;
}

export interface TopologyRule extends TopologyRuleBody {
  id: number;
  enabled: boolean;
  created_by: string;
  created_at: string;
  updated_at: string;
}

/** A rule as listed, with what it matches now (for one turned off: would match). */
export interface ListedTopologyRule extends TopologyRule {
  match_count: number;
  /** The first few names of `match_count`. */
  match_names: string[];
}

export interface TopologyRulePreview {
  count: number;
  /** The first 50. */
  entities: Pick<
    TopologyAvailabilityEntity,
    'provider' | 'org_ref' | 'org_name' | 'entity_type' | 'entity_id' | 'name' | 'site' | 'raw_status'
  >[];
}

const TOPOLOGY_RULES = '/availability/topology/rules';

export function useTopologyRules() {
  return useQuery<{ rules: ListedTopologyRule[] }>({
    queryKey: ['topology-rules'],
    queryFn: ({ signal }) => apiRequest(TOPOLOGY_RULES, { signal }),
  });
}

/** What a rule with these conditions would match now; null sends nothing. Never served stale. */
export function useTopologyRulePreview(conditions: TopologyRuleConditions | null) {
  return useQuery<TopologyRulePreview>({
    queryKey: ['topology-rule-preview', conditions],
    queryFn: ({ signal }) =>
      apiRequest(`${TOPOLOGY_RULES}/preview`, { method: 'POST', body: conditions, signal }),
    enabled: conditions != null,
    staleTime: 0,
    gcTime: 0,
  });
}

/** A rule changes what is counted, listed and alerted; a failed write (gone meanwhile) refreshes the list too. */
function invalidateTopologyRules(qc: Pick<QueryClient, 'invalidateQueries'>) {
  qc.invalidateQueries({ queryKey: ['topology-rules'] });
  qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
  invalidateTopologyMutes(qc);
}

/** Add a rule (`id` null) or replace one's conditions and reason. */
export function useSaveTopologyRule() {
  const qc = useQueryClient();
  return useMutation<{ rule: TopologyRule; closed: number }, Error, { id: number | null; body: TopologyRuleBody }>({
    mutationFn: ({ id, body }) =>
      id == null
        ? apiRequest(TOPOLOGY_RULES, { method: 'POST', body })
        : apiRequest(`${TOPOLOGY_RULES}/${id}`, { method: 'PUT', body }),
    onSettled: () => invalidateTopologyRules(qc),
  });
}

export function useSetTopologyRuleEnabled() {
  const qc = useQueryClient();
  return useMutation<{ rule: TopologyRule; closed: number }, Error, { id: number; enabled: boolean }>({
    mutationFn: ({ id, enabled }) =>
      apiRequest(`${TOPOLOGY_RULES}/${id}/enabled`, { method: 'POST', body: { enabled } }),
    onSettled: () => invalidateTopologyRules(qc),
  });
}

export function useDeleteTopologyRule() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, number>({
    mutationFn: (id) => apiRequest(`${TOPOLOGY_RULES}/${id}`, { method: 'DELETE' }),
    onSettled: () => invalidateTopologyRules(qc),
  });
}
