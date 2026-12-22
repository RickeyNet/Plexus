-- The next read of both switches (endpoint-tracking.md): the printer is now
-- on port 7 of host 2, and that switch lists an address never seen before.
BEGIN;
UPDATE mac_address_table SET last_seen = now()::text WHERE mac_address <> '00:00:5e:00:53:01';
INSERT INTO mac_address_table (host_id, mac_address, vlan, port_name, ip_address, last_seen) VALUES
  (2, '00:00:5e:00:53:01', 10, 'Gi1/0/7', '192.0.2.31', now()::text),
  (2, '00:00:5e:00:53:99', 20, 'Gi1/0/8', '192.0.2.99', now()::text);
INSERT INTO mac_known_addresses (mac_address, place, vlan, host_id, pending) VALUES
  ('00:00:5e:00:53:01', 'h:2', 10, 2, 1), ('00:00:5e:00:53:99', 'h:2', 20, 2, 1);
COMMIT;
