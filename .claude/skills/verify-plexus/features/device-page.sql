-- Seed of device-page.md: the newest vendor state of a UPS and a NAS, which
-- no demo host answers over SNMP, and some battery samples for a chart.
INSERT INTO host_vendor_status (host_id, kind, status, polled_at)
SELECT h.id, v.kind, v.status, to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD HH24:MI:SS')
FROM hosts h
JOIN (VALUES
    ('WAN-RTR1', 'apc_ups', '{"model":"Smart-UPS 1500","output_status":2,"output_status_label":"On line","battery_status":2,"battery_status_label":"Normal","battery_capacity_pct":87}'),
    ('WAN-RTR2', 'synology_dsm', '{"model":"DS1621+","system_status_label":"Normal","system_status_class":"ok"}')
) AS v (hostname, kind, status) ON v.hostname = h.hostname
ON CONFLICT (host_id) DO NOTHING;

INSERT INTO metric_samples (host_id, metric_name, value, sampled_at)
SELECT h.id, 'ups_battery_capacity_pct', 80 + m, now() - m * interval '5 minutes'
FROM hosts h, generate_series(0, 7) m
WHERE h.hostname = 'WAN-RTR1';

-- The health header's maintenance line: a window in force over every host
-- (no group scope).
INSERT INTO maintenance_windows (name, start_at, end_at, created_by)
SELECT 'Journey maintenance', '2000-01-01T00:00:00+00:00', '2100-01-01T00:00:00+00:00', 'verify-plexus'
WHERE NOT EXISTS (SELECT 1 FROM maintenance_windows WHERE name = 'Journey maintenance');
