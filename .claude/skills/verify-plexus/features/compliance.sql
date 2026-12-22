-- Seed of compliance.md: a config backup read just now for two of the demo
-- hosts, so a scan reads it and opens no SSH session. Run it again before
-- every run: a scan accepts a backup for 15 minutes only.
INSERT INTO config_backups (host_id, config_text, capture_method, captured_at)
SELECT h.id, c.config_text, 'manual', to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD HH24:MI:SS')
FROM hosts h
JOIN (VALUES
-- An access switch: port 1 is good, port 2 lacks both settings, port 3 only
-- sets a port security limit; 4 to 6 are not access ports in use. The second
-- VTY block takes Telnet.
('ACC-A1', 'hostname ACC-A1
!
spanning-tree mode rapid-pvst
!
interface GigabitEthernet1/0/1
 switchport access vlan 10
 switchport mode access
 switchport port-security
 storm-control broadcast level 5.00
!
interface GigabitEthernet1/0/2
 switchport access vlan 10
 switchport mode access
!
interface GigabitEthernet1/0/3
 switchport access vlan 20
 switchport mode access
 switchport port-security maximum 2
 storm-control broadcast level pps 1k
!
interface GigabitEthernet1/0/4
 switchport access vlan 999
 switchport mode access
 shutdown
!
interface GigabitEthernet1/0/5
 description uplink
 switchport access vlan 10
 switchport trunk native vlan 900
 switchport mode trunk
!
interface Vlan10
 ip address 192.0.2.2 255.255.255.0
!
line con 0
line vty 0 4
 transport input ssh
line vty 5 15
 transport input all
line vty 16 31
 transport input ssh
!
end
'),
-- A distribution switch: trunks only, and SSH on every VTY block.
('DIST-SW1', 'hostname DIST-SW1
!
spanning-tree mode rapid-pvst
!
interface GigabitEthernet1/0/1
 switchport trunk native vlan 900
 switchport mode trunk
!
line con 0
line vty 0 4
 transport input ssh
line vty 5 15
 transport input ssh
!
end
')
) AS c (hostname, config_text) ON c.hostname = h.hostname;

-- The seeded credential has no owner, so the form offers it to nobody: give it
-- to the admin. Its password is random; no journey sends it anywhere.
UPDATE credentials SET owner_id = (SELECT id FROM users WHERE username = 'admin')
WHERE name = 'Default SSH' AND owner_id IS NULL;
