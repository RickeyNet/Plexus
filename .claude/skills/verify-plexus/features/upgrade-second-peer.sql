-- Seed of upgrade-second-peer.md: a campaign whose first vPC switch was
-- upgraded and whose second one waits for someone to confirm it. Invented
-- names and addresses; nothing answers at 192.0.2.0/24.
UPDATE credentials SET owner_id = (SELECT id FROM users WHERE username = 'admin') WHERE name = 'Default SSH';

INSERT INTO upgrade_campaigns (name, status, image_map, options, created_by)
SELECT 'Lab vPC pair', 'activate_complete', '{"C93180": "nxos64-cs.10.6.2.F.bin"}',
       json_build_object('credential_id', id)::text, 'admin'
FROM credentials WHERE name = 'Default SSH';

INSERT INTO upgrade_devices (campaign_id, ip_address, hostname, model, current_version, target_image, pair_key,
                             prestage_status, transfer_status, activate_status, verify_status, phase, phase_detail,
                             pair_state, state_reasons, error_message, held_at, started_at)
SELECT c.id, d.ip, d.name, 'N9K-C93180YC-FX', d.version, 'nxos64-cs.10.6.2.F.bin',
       '10/00005e00530a/00005e005311-00005e005312', 'completed', 'completed', d.activate, 'pending', d.phase,
       d.detail, d.pair_state, '["vPC peer: peer link is down"]', d.message, now()::text, now()::text
FROM (SELECT max(id) AS id FROM upgrade_campaigns WHERE name = 'Lab vPC pair') c,
     (VALUES ('192.0.2.11', 'lab-leaf-1', '10.6(2)', 'completed', 'pair_check_pending',
              'Upgraded, pair check pending', 'pending', ''),
             ('192.0.2.12', 'lab-leaf-2', '10.5(3)', 'held', 'awaiting_commit', 'Waiting for confirmation', 'waiting',
              'Waiting for confirmation: the vPC pair is not healthy after its first switch (vPC peer: peer link is down).')
     ) AS d(ip, name, version, activate, phase, detail, pair_state, message);
