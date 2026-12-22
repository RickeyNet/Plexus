-- Seed of the endpoint-tracking journey (endpoint-tracking.md), for a fresh
-- demo database: the MAC tables and ports of two switches (hosts 1 and 2),
-- their ports first read 45 days ago. Invented addresses only.
INSERT INTO mac_address_table (host_id, mac_address, vlan, port_name, ip_address, last_seen) VALUES
  (1, '00:00:5e:00:53:01', 10, 'Gi1/0/3', '192.0.2.31', now()::text),
  (1, '00:00:5e:00:53:02', 10, 'Gi1/0/4', '192.0.2.32', now()::text),
  (2, '00:00:5e:00:53:05', 20, 'Gi1/0/1', '192.0.2.35', now()::text);
INSERT INTO mac_known_addresses (mac_address, place, vlan, host_id)
  SELECT mac_address, 'h:' || host_id, vlan, host_id FROM mac_address_table;
INSERT INTO interface_inventory (host_id, if_index, name, description, admin_state, oper_state, speed_mbps, duplex, last_change, access_vlan, trunk_vlans, collected_at)
  SELECT h, n, 'GigabitEthernet1/0/' || n, 'Desk ' || n, CASE WHEN n = 8 THEN 'down' ELSE 'up' END,
         CASE WHEN n IN (3, 4) THEN 'up' ELSE 'down' END, 1000, 'full', '', 10, '', now()::text
  FROM generate_series(1, 2) h, generate_series(1, 8) n;
INSERT INTO switch_port_use (host_id, port_key, first_read_at, last_used_at)
  SELECT h, 'gi1/0/' || n, now() - interval '45 days',
         CASE n WHEN 5 THEN now() - interval '2 days' WHEN 6 THEN now() - interval '40 days' END
  FROM generate_series(1, 2) h, generate_series(1, 8) n;
