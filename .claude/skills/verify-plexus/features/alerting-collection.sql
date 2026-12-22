-- Seed of alerting-collection.md. Load it on a fresh database BEFORE
-- monitoring-drilldown-seed.py, whose two polls then raise WAN-RTR1's and
-- WAN-RTR2's host down alerts at one site: one incident.
-- A site holding WAN-RTR1 and WAN-RTR2 (incidents group a site's alerts).
INSERT INTO geo_sites (name, created_by)
SELECT 'Journey WAN site', 'verify-plexus'
WHERE NOT EXISTS (SELECT 1 FROM geo_sites WHERE name = 'Journey WAN site');

UPDATE hosts SET site_id = (SELECT id FROM geo_sites WHERE name = 'Journey WAN site')
WHERE hostname IN ('WAN-RTR1', 'WAN-RTR2');

-- Interface samples for WAN-RTR2 (no demo host answers SNMP), so its
-- Interfaces tab has rows and shows Polling choices.
INSERT INTO interface_ts (host_id, if_index, if_name, if_speed_mbps, in_octets, out_octets,
                          in_rate_bps, out_rate_bps, utilization_pct, sampled_at)
SELECT h.id, v.if_index, v.if_name, 1000, v.in_octets, v.out_octets, v.in_bps, v.out_bps, v.util,
       now() - v.age
FROM hosts h
JOIN (VALUES
    (1, 'GigabitEthernet0/0', 1000, 2000, 1000000.0, 2000000.0, 0.2, interval '5 minutes'),
    (1, 'GigabitEthernet0/0', 2000, 4000, 1200000.0, 2100000.0, 0.21, interval '1 minute'),
    (2, 'GigabitEthernet0/1', 500, 700, 300000.0, 400000.0, 0.04, interval '5 minutes'),
    (2, 'GigabitEthernet0/1', 900, 1100, 350000.0, 420000.0, 0.04, interval '1 minute')
) AS v (if_index, if_name, in_octets, out_octets, in_bps, out_bps, util, age) ON true
WHERE h.hostname = 'WAN-RTR2';
