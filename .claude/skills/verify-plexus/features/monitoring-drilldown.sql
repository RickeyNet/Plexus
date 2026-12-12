-- Seed of monitoring-drilldown.md: what no demo host sends here. One syslog
-- message and one trap from WAN-RTR1, and two IDS events (WAN-RTR1, CORE-SW1),
-- so Events and Security list a device row each. Documentation addresses only.
INSERT INTO trap_syslog_events (source_ip, host_id, event_type, facility, severity, message, received_at)
SELECT h.ip_address, h.id, v.event_type, v.facility, v.severity, v.message,
       to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
FROM hosts h
JOIN (VALUES
    ('syslog', 'local7', 'error', '%LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down (journey)'),
    ('trap', '', 'warning', 'linkDown GigabitEthernet0/2 (journey)')
) AS v (event_type, facility, severity, message) ON true
WHERE h.hostname = 'WAN-RTR1'
  AND NOT EXISTS (SELECT 1 FROM trap_syslog_events WHERE message LIKE '%(journey)');

INSERT INTO security_events (provider, org_ref, source_name, host_id, kind, event_key, occurred_at, received_at,
                             severity, priority, signature_id, signature, category, action, protocol,
                             src_ip, src_port, dest_ip, dest_port)
SELECT 'opnsense', 0, 'Journey IDS', h.id, 'ids', 'journey-' || h.hostname,
       to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
       to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
       'high', 1, 2010935, 'ET SCAN Journey port sweep', 'Attempted Information Leak', 'blocked', 'TCP',
       '198.51.100.7', 51515, h.ip_address, 22
FROM hosts h
WHERE h.hostname IN ('WAN-RTR1', 'CORE-SW1')
ON CONFLICT DO NOTHING;

-- Configure > Rules: one metric rule on WAN-RTR2 with one open alert (a down
-- host's polls evaluate no metric rule, so the alert is written here).
INSERT INTO alert_rules (name, metric, operator, value, severity, host_id, created_by)
SELECT 'Journey packet loss', 'packet_loss_pct', '>', 50, 'warning', h.id, 'verify-plexus'
FROM hosts h
WHERE h.hostname = 'WAN-RTR2'
  AND NOT EXISTS (SELECT 1 FROM alert_rules WHERE name = 'Journey packet loss');

INSERT INTO monitoring_alerts (host_id, rule_id, alert_type, metric, message, severity, value, threshold, dedup_key)
SELECT r.host_id, r.id, 'threshold', 'packet_loss_pct', 'packet_loss_pct is 100 (threshold > 50)', 'warning', 100, 50,
       r.host_id || ':packet_loss_pct:rule:' || r.id
FROM alert_rules r
WHERE r.name = 'Journey packet loss'
  AND NOT EXISTS (SELECT 1 FROM monitoring_alerts a WHERE a.rule_id = r.id);
