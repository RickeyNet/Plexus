-- Seed of ipam-overlaps-export-fill.md, after POST /api/sources/sample (the
-- demo Meraki organization). All of it is invented.

-- 1. A pair of overlapping ranges: an invented cloud network whose subnet
-- uses the range the demo site Branch-Atlanta already holds as VLAN 10
-- (10.2.10.0/24). The network is a /22, so the site (which also holds
-- 10.2.0.0/24, 10.2.20.0/24 and 10.2.30.0/24) does not sit in it, and a
-- network alone is address space, no finding: the subnet is what overlaps.
-- The "sample" sign-in type keeps Plexus from trying to discover the account.
INSERT INTO cloud_accounts (provider, name, account_identifier, auth_type, created_by)
SELECT 'aws', 'Journey cloud account', 'sample', 'sample', 'verify-plexus'
WHERE NOT EXISTS (SELECT 1 FROM cloud_accounts WHERE name = 'Journey cloud account');

INSERT INTO cloud_resources (account_id, provider, resource_uid, resource_type, name, region, cidr, status, metadata_json)
SELECT a.id, 'aws', r.uid, r.kind, r.name, 'us-east-1', r.cidr, 'available', r.metadata
FROM cloud_accounts a,
     (VALUES
        ('aws:vpc:vpc-journey01', 'vpc', 'journey-vpc', '10.2.8.0/22', '{"cidr_blocks":["10.2.8.0/22"]}'),
        ('aws:subnet:subnet-journey01', 'subnet', 'journey-app', '10.2.10.0/24',
         '{"subnet_id":"subnet-journey01","vpc_id":"vpc-journey01","availability_zone":"us-east-1a"}')
     ) AS r (uid, kind, name, cidr, metadata)
WHERE a.name = 'Journey cloud account'
  AND NOT EXISTS (SELECT 1 FROM cloud_resources WHERE resource_uid = r.uid);

-- 2. A nearly full subnet: a /29 of the built-in IPAM source with five of its
-- six usable addresses allocated (83%, above the default 80% warning), and
-- the first demo host as its gateway, so the fill alert has a device.
INSERT INTO ipam_prefixes (source_id, external_id, subnet, description, vrf, metadata_json, namespace_id)
SELECT s.id, '192.0.2.0/29', '192.0.2.0/29', 'Journey near-full subnet', '', '{"notes":""}', 1
FROM ipam_sources s
WHERE s.provider = 'plexus'
  AND NOT EXISTS (SELECT 1 FROM ipam_prefixes WHERE subnet = '192.0.2.0/29');

INSERT INTO ipam_allocations (source_id, prefix_subnet, address, dns_name, status, description, metadata_json, vrf_name)
SELECT s.id, '192.0.2.0/29', '192.0.2.' || n, 'journey-' || n || '.example.com', 'active', 'Journey allocation',
       '{"created_by":"verify-plexus"}', ''
FROM ipam_sources s, generate_series(1, 5) n
WHERE s.provider = 'plexus'
  AND NOT EXISTS (SELECT 1 FROM ipam_allocations WHERE address = '192.0.2.' || n);

INSERT INTO interface_addresses (host_id, interface, interface_key, address, prefix_length, network, vrf_name)
SELECT h.id, 'Vlan920', 'vlan920', '192.0.2.1', 29, '192.0.2.0/29', ''
FROM hosts h
WHERE h.hostname = 'CORE-SW1'
  AND NOT EXISTS (SELECT 1 FROM interface_addresses WHERE address = '192.0.2.1');

-- 3. Make the scheduled snapshot due: forget the time of the last one, so
-- saving the snapshot setting in the page starts a pass (and its fill alerts)
-- at once and not a day later.
DELETE FROM auth_settings WHERE key = 'run:ipam_snapshot';
