-- Seed of saved-paths.md: two hosts of a fresh demo database linked to each
-- other. Host 1 let web traffic through until five days ago, when an access
-- list was bound to its user interface. Invented addresses only.
INSERT INTO topology_links (source_host_id, source_ip, source_interface, target_host_id, target_ip,
                            target_device_name, target_interface, protocol)
SELECT a.id, a.ip_address, 'Gi0/1', b.id, b.ip_address, b.hostname, 'Gi0/1', 'cdp'
FROM hosts a, hosts b WHERE a.id = 1 AND b.id = 2;

INSERT INTO config_backups (host_id, config_text, status, captured_at)
SELECT 1, replace(E'hostname core\n!\ninterface Vlan910\n ip address 10.91.10.1 255.255.255.0\n@ACL@!\ninterface GigabitEthernet0/1\n ip address 10.91.1.1 255.255.255.252\n!\nip route 0.0.0.0 0.0.0.0 10.91.1.2\n!\nip access-list extended NO-WEB\n 10 deny tcp any any eq 443\n 20 permit ip any any\n!\nend\n',
                  '@ACL@', acl), 'success', to_char(now() AT TIME ZONE 'UTC' - age, 'YYYY-MM-DD HH24:MI:SS')
FROM (VALUES ('', interval '10 days'), (E' ip access-group NO-WEB in\n', interval '5 days')) AS v(acl, age);

INSERT INTO config_backups (host_id, config_text, status, captured_at)
VALUES (2, E'hostname servers\n!\ninterface GigabitEthernet0/1\n ip address 10.91.1.2 255.255.255.252\n!\ninterface Vlan920\n ip address 10.92.0.1 255.255.255.0\n!\nip route 10.91.0.0 255.255.0.0 10.91.1.1\n!\nend\n',
        'success', to_char(now() AT TIME ZONE 'UTC' - interval '10 days', 'YYYY-MM-DD HH24:MI:SS'));
