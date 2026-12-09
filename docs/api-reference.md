# API Reference

### Help
The user guides shown under **Help**: the pages of `netcontrol/docs_catalog.py` and the front page `wiki/Home.md`. Any signed-in user.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/help` | `{home, sections: [{title, pages: [{name, title}]}]}`; a page whose file this install does not ship is left out |
| GET    | `/api/help/search?q=` | `{query, results: [{name, title, section, snippet}]}`: up to 25 pages holding every word of `q` (case-insensitive), pages whose title holds them first |
| GET    | `/api/help/pages/{name}` | `{name, title, section, source, source_url, headings: [{id, text, level}], html}`. The HTML escapes any HTML in the source; links between guides are `/help/<name>#<heading>`, links to other repository files go to GitHub. `404` for an unknown name |

### Authentication and single sign-on
OpenID Connect single sign-on next to the password login. See [sso-oidc.md](sso-oidc.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/auth/status` | Signed out, the body also holds `sso: {oidc: {enabled, label, primary}}` (`enabled` only when SSO is on and an issuer and client id are set). A cookie every other route refuses (deleted user, revoked, past the 24 h cap or idle) answers `authenticated: false` and is deleted. A user who must change their password gets `authenticated: true` with `must_change_password: true` |
| POST   | `/api/auth/heartbeat` | Signed in. Renews the session's last activity to now (the web interface's **Stay signed in**) and returns `{ok, session_last_activity, idle_timeout_seconds, server_time}`. On every other route a request moves the last activity to its own time, or to the earlier time the header `X-Plexus-User-Idle: <seconds since the user's last input>` reports (sent by the web interface, so its background refreshes keep no session alive; see [administration.md](administration.md), "API") |
| POST   | `/api/auth/logout` | Always `200 {ok: true}` and deletes the cookie. A valid session is also revoked on the server, which ends every session of that account (all browsers and devices); audited `logout`. A missing, invalid, expired or revoked cookie revokes nothing |
| GET    | `/api/auth/oidc/login?next=/path` | Public. Redirects (302) to the provider's authorization endpoint with `state`, `nonce` and an S256 `code_challenge`, setting the signed `oidc_tx` cookie (HttpOnly, SameSite=Lax, 600 s, path `/api/auth/oidc`). `next` is kept only when it is a same-site path, else `/`. When SSO is off or discovery fails, 303 to `/login?sso_error=disabled` or `provider`; `setup` when OIDC is enabled but no redirect URI is stored. The redirect URI sent is always the stored one, never derived from the request |
| GET    | `/api/auth/oidc/callback` | Public. On success sets the session cookie, drops `oidc_tx` and redirects (303) to `next`; audited `login.success` with `source=oidc`. On failure 303 to `/login?sso_error=<code>` with `code` one of `disabled`, `setup`, `state`, `provider`, `token`, `claims`, `account`, `denied`; a failure after the state check is audited `login.failure` naming the failed step and counted toward the per-IP login lockout; a request without the transaction cookie or while OIDC is off is logged only, and a state mismatch is audited (bounded per address) but not counted |
| GET    | `/api/admin/auth-config` | Admin. Includes `oidc` (see sso-oidc.md for the fields); `client_secret` is the mask when one is stored, else `""` |
| PUT    | `/api/admin/auth-config` | Admin. `oidc` is optional (omitted = keep the saved block); its `client_secret` set to the mask keeps the stored secret, `""` clears it (public client), any other value replaces it (stored encrypted). A blank `oidc.redirect_uri` is filled from the address of this request (scheme, host, `/api/auth/oidc/callback`) and stored; sign-in uses only the stored value. `400` when `oidc.enabled` and the issuer is empty or not https or the client id is empty, on a non-https `redirect_uri` (other than the value a blank one stores), more than 200 `group_mappings` or a `button_label` over 60 characters |
| POST   | `/api/admin/auth-config/oidc/test` | Admin. Optional body `{issuer, ca_cert_file}` (default: the saved values). Fetches discovery and the JWKS fresh. Returns `{ok, issuer, authorization_endpoint, token_endpoint, userinfo_endpoint, algorithms, key_count, redirect_uri, configured, error}`. `redirect_uri` is the stored one; while none is stored, `configured` is false and `redirect_uri` is what a save would store |

### Object-level permissions
Access groups limited to selected inventory groups. See [object-permissions.md](object-permissions.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/auth/status` | Signed in, the body also holds `object_scope: {restricted, write_group_ids}` (ids expanded with sub-groups; empty when unrestricted). The login response carries the same field |
| GET    | `/api/admin/access-groups` | Admin. Each group carries `object_scope` (`all` or `groups`) and `inventory_scopes: [{inventory_group_id, can_write}]` |
| POST   | `/api/admin/access-groups` | Admin. Body `{name, description, feature_keys, object_scope?, inventory_scopes?}` (default `all`). Unknown inventory group id or `object_scope`: 400. With `all` the grants are ignored and cleared. Audited `access_group.create` |
| PUT    | `/api/admin/access-groups/{id}` | Admin. As create; `object_scope` left out keeps the scope and grants. Audited `access_group.update` with the scope change |
| DELETE | `/api/admin/access-groups/{id}` | Admin. Audited `access_group.delete` |
| GET    | `/api/admin/users` | Admin. Each user carries `object_scope_restricted` and `disabled` |
| PUT    | `/api/admin/users/{id}` | Admin. Body fields are optional: `username`, `display_name`, `role`, `session_never_expires`, `auth_provider`, `disabled`. `disabled: true` blocks every sign-in of the account, ends its sessions and refuses its MCP tokens; disabling your own account or the last enabled admin is refused (`400`). Audited `user.update` with what changed |

For a scoped user the inventory, config backup, config drift and intended configuration routes answer `404` (same body as an unknown id) for groups, hosts and records of hosts (backups, policies, baselines, snapshots, drift events, intended configurations, capture jobs) outside the read scope and `403 Read-only access to this inventory group` for writes to read-only ones (in the configuration modules: captures, checks, analyses, restores, reverts, status changes, baselines, deletes, policy changes and runs, generate). Lists, counts, summaries, searches, the CSV export, the backup ZIP download and the Ansible inventory hold readable rows only; `POST /api/intended-config/generate` with no ids acts on writable hosts only. Feature gates other than `inventory`, `config-backups` and `config-drift` answer `403`, and MCP tokens they own are refused with `403`.

### Dashboard
| Method | Endpoint         | Description                                          |
|--------|------------------|------------------------------------------------------|
| GET    | `/api/dashboard` | Stats for every holder of the `dashboard` feature; with `jobs` also recent jobs (a non-admin sees only their own); with `inventory` the inventory groups; with `monitoring` the monitoring summary, device health (the latest poll of every polled host, each with `reachability`, `down_since` and `unreachable_behind` as in `GET /api/monitoring/polls`), open alerts and `topology`: entity counts by state (total, per provider, and `by_source`: one `{provider, org_ref, entity_type, up, degraded, down, unknown}` row per entity type of each source; the AWS, Azure and GCP accounts of one cloud share one `org_ref`) and the down / degraded integration entities, down first, newest first, at most 50 |
| GET    | `/api/dashboard/checks` | For the Dashboard's Checks row: `services` (`total`, `disabled`, `up`, `degraded`, `down`, `unknown`), `probes` (`total`, `disabled`, `up`, `down`, `unknown`), `path_tests` (`total`, `disabled`, `reached`, `unreached`, `error`, `unknown`), `sla` (hosts per worst target status: `met`, `warn`, `breach`, `no_data`, with `hosts` and `evaluated_at`) and `software` (`tracked`, `with_open`, `with_critical`: devices with an unresolved advisory alert, and with a critical or high one). State counts cover enabled checks only. `software` needs the `software` feature and the others `monitoring`; a section the caller lacks is left out. A caller limited to selected inventory groups gets counts over what each section's own list shows them |
| GET    | `/api/dashboard/top-interface-errors` | `?range=6h&limit=5` (`range` 1h, 6h or 24h; `limit` 1-20). The interfaces with the highest average error rate in the range: `{range, interfaces: [{host_id, hostname, if_index, if_name, in_errors_per_sec, out_errors_per_sec, errors_per_sec, peak_errors_per_sec, sample_count}]}`. Discards are not counted; an interface with no error in the range is left out; a caller limited to selected inventory groups gets interfaces of hosts in those groups |
| GET    | `/api/health`    | Service health: `{ok, status}` for anyone (200 healthy, 503 degraded); uptime, counters/timing metrics and the database probe result only with a session or the API token. Callers share one database probe: a result is kept 2 seconds |
| GET    | `/api/version`   | Release number for anyone; with a session or the API token also the git SHA of the build and, while an update is queued or running, `update` (`action`: `upgrade` or `rollback`, `target_version`). Does not refresh the session |

### Inventory
| Method | Endpoint                      | Description                                      |
|--------|-------------------------------|--------------------------------------------------|
| GET    | `/api/inventory`              | List all groups (with host counts)               |
| POST   | `/api/inventory`              | Create group `{name, description}`               |
| GET    | `/api/inventory/{id}`         | Group detail with hosts                          |
| DELETE | `/api/inventory/{id}`         | Delete group and its hosts                       |
| GET    | `/api/inventory/{id}/hosts`   | List hosts in group                              |
| POST   | `/api/inventory/{id}/hosts`   | Add host `{hostname, ip_address, device_type, snmp_profile_id?}`; `snmp_profile_id` (default `""`: use the group's SNMP config) names the host's own SNMP profile; unknown: 400 `SNMP profile not found` |
| PUT    | `/api/hosts/{id}`             | Update a host `{hostname, ip_address, device_type, vrf_name?, vlan_id?, snmp_profile_id?, ...}`; `vrf_name`, `vlan_id` and `snmp_profile_id` are each left alone when absent or null and set (`""` clears) when sent |
| DELETE | `/api/hosts/{id}`             | Remove a host                                    |
| POST   | `/api/hosts/snmp-profile`     | `{host_ids, snmp_profile_id}`: give the hosts their own SNMP profile (`""`: back to the group's). Write access to every host. `{"ok": true, "updated": <n>}`; empty `host_ids` or an unknown profile: 400 |
| POST   | `/api/hosts/monitoring-mode`  | `{host_ids, monitoring_mode}`: give the hosts their own monitoring mode (`full`, `ping`, `source`, `off`; `null`: back to the group's). Write access to every host. `{"ok": true, "updated": <n>}`; empty `host_ids` or an unknown mode: 400. Audited (`inventory` / `host.monitoring_mode_updated`) |
| POST   | `/api/hosts/{id}/snmp-profile/test` | SNMP GET of the host's address with its effective SNMP config (own profile, else the group's). Write access to the host. `{success, target_ip, result?, error?}`, like the group test; 400 when SNMP is off for the host; 403 for a non-admin while the host's address awaits admin confirmation |
| POST   | `/api/admin/hosts/{id}/confirm-address` | Admin only. Confirm the host's address (`address_confirmed`), so shared secrets may go to it. Audited. `{ok, confirmed, already_confirmed}`; unknown host: 404 |
| POST   | `/api/admin/hosts/confirm-address` | Admin only. `{host_ids?, group_id?}`: confirm the addresses of those hosts and of every host of the group. Audited. `{ok, confirmed, already_confirmed}`; neither given: 400 |

Poll intervals: `POST /api/inventory`, `PUT /api/inventory/{id}`, `POST /api/inventory/{id}/hosts`, the bulk adds and `PUT /api/hosts/{id}` take `poll_interval_seconds`, the monitoring poll interval of the group's hosts or of the host (null: inherit the group's, else the global `interval_seconds`). On an update it is left alone when absent; null clears it. A value under the `min_interval_seconds` of `/api/admin/monitoring` or over 86400 is `400` with `detail.message` and `detail.fields.poll_interval_seconds` (a bulk add lists it under `errors`); a stored value sent back unchanged is accepted even when a raised minimum is now above it (it is polled at the minimum). Changes are audited (`inventory` / `group.poll_interval_updated`, `host.poll_interval_updated`). Group and host rows carry `poll_interval_seconds`. `GET` / `PUT /api/admin/monitoring` carry `min_interval_seconds` (default 60, 30 to 86400); a `PUT` with `min_interval_seconds` under 30 or `interval_seconds` under the minimum is `400`. `GET /api/monitoring/polls` rows carry `poll_interval_seconds` (the effective interval) and `poll_interval_source` (`host`, `group` or `global`). See [monitoring.md](monitoring.md#poll-intervals-per-group-and-host).

Monitoring modes: `POST /api/inventory`, `PUT /api/inventory/{id}`, `POST /api/inventory/{id}/hosts`, the bulk adds and `PUT /api/hosts/{id}` take `monitoring_mode`: `full`, `ping`, `source` or `off` (a host's `null` inherits its group's; a group has no `null`, and a new group without one is `full`). On an update it is left alone when absent. Another value is `400` with `detail.message` and `detail.fields.monitoring_mode`. Changes are audited (`inventory` / `group.monitoring_mode_updated`, `host.monitoring_mode_updated`). Group rows carry `monitoring_mode`; host rows carry `monitoring_mode` (their own, `null`: inherit), `effective_monitoring_mode`, `monitoring_mode_source` (`host` or `group`) and `source_linked` (linked to a topology source device). `GET /api/monitoring/polls` takes `all_hosts=true` (every inventory host once, also those never polled; their poll columns `null`) and `monitored_by` (`poll`, `remote`, `ping`, `source`, `off`; other values 422), counted alike by `with_total`; its rows carry the same mode fields, `monitored_by` and `source` (for a `source` host its device's `{provider, org_ref, org_name, device_id, name, state, raw_status, state_since, last_collected_at, missing}`, else `null`; such a row's `poll_status` and `polled_at` come from it and its poll metrics are `null`). A manual poll answers `not_polled_source`, `not_polled_off` and `not_polled_message`; the stream sends a `{"type": "not_polled", "source", "off", "message"}` event. `GET /api/dashboard` device health leaves `off` hosts out and lists each linked `source` host from its device's state. See [monitoring.md](monitoring.md#monitoring-mode-per-group-and-host).

Host rows carry `address_confirmed` (1: an admin or the API token set or confirmed the address; 0: a non-admin did, and no shared credential or SNMP secret is sent to it until an admin confirms it). They also carry `address_set_by`, the id of the user who last wrote the address, or null when no signed-in user did. Deferred work with a user's own credential (a scheduled backup or compliance scan, a syslog-triggered backup, a queued or approved job, a deployment executed or rolled back by someone other than the credential's owner) signs in only to a confirmed address or one the credential's owner set.

### VRFs, VLANs and interface addresses
Reads need the `ipam` feature, writes are admin only and audited (`network_objects`). See [vrfs-and-vlans.md](vrfs-and-vlans.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/ipam/vrfs` | `{"vrfs": [Vrf]}` by name. A Vrf: `id`, `name`, `rd`, `description`, `origin` (`manual`, `discovered`), `created_at`, `tenant_id`, `tenant_name`, `host_count`, `device_count`, `prefix_count`, `address_count` |
| POST   | `/api/ipam/vrfs` | `{name, rd?, description?, tenant_id?}`. `201` with the Vrf; `409` when a VRF has the name ignoring case |
| GET    | `/api/ipam/vrfs/{id}` | The Vrf plus `devices` (`host_id`, `hostname`, `interface_count`), `interfaces` (at most 2000 interface addresses), `truncated`, `prefixes` (`subnet`, `source`: the IPAM source's provider or `interface`) |
| PUT    | `/api/ipam/vrfs/{id}` | `{rd?, description?, tenant_id?}` (`tenant_id` null clears it); a `name` key gives `422` |
| DELETE | `/api/ipam/vrfs/{id}` | `{"ok": true}`; `409` with `detail = {message, affected}` while hosts, IPAM prefixes or allocations, interface addresses or devices use the name (`message` names them, `affected` is the total) |
| GET    | `/api/ipam/vlans` | `{"vlans": [Vlan]}` by site name then VLAN id; `site_id=<id>` or `site_id=none`, `vid=<n>`. A Vlan: `id`, `vid`, `name`, `site_id`, `site` (`{id, name}` or null), `description`, `origin`, `created_at`, `tenant_id`, `tenant_name`, `device_count`, `interface_count`, `prefix_count`, `name_mismatch` |
| POST   | `/api/ipam/vlans` | `{vid, name?, site_id?, description?, tenant_id?}`. `201` with the Vlan; `409` when the site (or no site) has the VLAN id; `400` with `detail.fields.site_id` for an unknown site |
| GET    | `/api/ipam/vlans/{id}` | The Vlan plus `devices` (`host_id`, `hostname`, `name`, `state`, `name_matches`), `interfaces` (`host_id`, `hostname`, `interface`, `mode`: `access` or `trunk`; at most 2000), `truncated`, `prefixes` (`network`, `vrf_name`, `host_id`, `hostname`, `interface`, `address`) |
| PUT    | `/api/ipam/vlans/{id}` | `{name?, site_id?, description?, tenant_id?}` (`site_id` null: no site; `tenant_id` null: no tenant); `409` when the move collides; a `vid` key gives `422` |
| DELETE | `/api/ipam/vlans/{id}` | `{"ok": true}` |
| POST   | `/api/ipam/interface-addresses/rebuild` | Admin. Reads the newest stored configuration of every host again: `{"ok": true, "hosts": <read>, "addresses": <stored>}` |
| GET    | `/api/hosts/{host_id}/interface-addresses` | `reports` feature, like `/api/hosts/{host_id}/interface-inventory`. `{host_id, addresses, vrfs}`: each address `host_id`, `hostname`, `interface`, `address`, `prefix_length`, `network`, `vrf_name`, `role` (`primary`, `secondary`, `virtual`), `protocol` (`HSRP`, `VRRP`, `GLBP` or `""`), `svi_vid`, `collected_at`, `vrf_id`, `vlan_id`; each VRF `name`, `vrf_id`, `interface_count` |

`GET /api/ipam/address/{ip}` adds `interfaces`: the interface addresses equal to the address (only those of `vrf` when it is given). `GET /api/ipam/subnets/{subnet}` adds `interfaces`: the interface addresses inside the subnet, at most 1024; with `vrf` empty or absent they come from every VRF (each row carries its `vrf_name`), with `vrf` only from that VRF.

### Routing (intended BGP state)
Reads need the `routing` feature, writes `routing.write` (admins have both); writes are audited (`routing`) and tracked in the change log. A refused write is `422` with `detail = {message, fields}`; a duplicate is `409`. Not available to accounts limited to selected inventory groups. See [routing.md](routing.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/routing/autonomous-systems` | `{"autonomous_systems": [AS]}` by number; `tenant_id`, `search`. An AS: `id`, `asn`, `description`, `tenant_id`, `tenant_name`, `rir`, `comments`, the stamps, `instance_count`, `peering_count` |
| POST   | `/api/routing/autonomous-systems` | `{asn, description?, tenant_id?, rir?, comments?}` (`asn` 1 to 4294967295, `65001`, `AS65001` or asdot `1.10`). `201`; `409` when the number exists |
| GET    | `/api/routing/autonomous-systems/{id}` | The AS plus `routing_instances` (local AS) and `peerings` (local or remote AS) |
| PUT    | `/api/routing/autonomous-systems/{id}` | `{description?, tenant_id?, rir?, comments?}`; an `asn` key gives `422` |
| DELETE | `/api/routing/autonomous-systems/{id}` | `{"ok": true}`; `409` with `detail = {message, affected, usage: {routing_instances, bgp_peerings, bgp_peer_groups}}` while an instance or peering uses it |
| GET    | `/api/routing/instances` | `{"routing_instances": [Instance]}`; `host_id`, `asn` (local), `status`, `tenant_id` (of the device or the AS), `search`. An Instance: `id`, `host_id`, `hostname`, `name`, `vrf_id`, `vrf_name`, `autonomous_system_id`, `asn`, `router_id`, `status` (`planned`, `active`, `decommissioned`), `description`, the stamps, `peering_count`, `peer_group_count` |
| POST   | `/api/routing/instances` | `{host_id, name, autonomous_system_id, vrf_id?, router_id?, status?, description?}`. `201`; `409` when the device has the name ignoring case |
| GET / PUT / DELETE | `/api/routing/instances/{id}` | GET adds `peer_groups` and `peerings`; PUT takes the create fields but `host_id` (`422`); DELETE takes its peer groups and peerings |
| GET    | `/api/routing/peer-groups` | `{"peer_groups": [PeerGroup]}`; `routing_instance_id`, `host_id`, `search`. A PeerGroup: `id`, `routing_instance_id`, `routing_instance_name`, `host_id`, `hostname`, `name`, `remote_asn_id`, `remote_asn`, `import_policy`, `export_policy`, `description`, the stamps, `peering_count` |
| POST   | `/api/routing/peer-groups` | `{routing_instance_id, name, remote_asn_id?, import_policy?, export_policy?, description?}`. `201`; `409` when the instance has the name |
| GET / PUT / DELETE | `/api/routing/peer-groups/{id}` | DELETE keeps its peerings, without a group |
| GET    | `/api/routing/peerings` | `{"peerings": [Peering]}`; `host_id`, `routing_instance_id`, `asn` (local or remote), `status`, `tenant_id`, `search`. A Peering: `id`, `routing_instance_id`, `routing_instance_name`, `host_id`, `hostname`, `local_asn`, `peer_group_id`, `peer_group_name`, `local_address`, `remote_address`, `remote_asn_id`, `remote_asn`, `remote_host_id`, `remote_hostname`, `status` (`planned`, `active`, `disabled`, `decommissioned`), `address_families` (list), `import_policy`, `export_policy`, `description`, the stamps |
| POST   | `/api/routing/peerings` | `{routing_instance_id, remote_address, remote_asn_id, local_address?, peer_group_id?, remote_host_id?, status?, address_families?, import_policy?, export_policy?, description?}`. Addresses are IPs of one family; the peer group must belong to the instance. `201`; `409` when the instance has a peering with the remote address |
| GET / PUT / DELETE | `/api/routing/peerings/{id}` | PUT takes the create fields but `routing_instance_id` (`422`) |
| GET    | `/api/routing/compliance` | `host_id?`, `state?`. `{rows, summary, hosts}`: a row per active peering (and per observed one of another status) and per unexpected neighbor, `state` one of `matched`, `down`, `missing`, `unexpected`, `asn_mismatch`, `no_data`, with `host_id`, `hostname`, `peering_id`, `routing_instance_id`, `routing_instance`, `status`, `remote_address`, `intended_remote_asn`, `observed_remote_asn`, `observed_state`, `discovered_at`, `detail`; `summary` counts per state; `hosts` `{host_id, hostname, has_data, last_discovered_at, counts}` |
| GET    | `/api/routing/suggestions` | `host_id`. `{host_id, hostname, has_data, routing_instances, proposed_instance, autonomous_systems: [{asn, autonomous_system_id}], peerings: [{remote_address, remote_asn, observed_state, established, status, remote_host_id, remote_hostname}]}`; creates nothing |
| POST   | `/api/routing/suggestions/accept` | `{host_id, routing_instance_id? \| new_instance?: {name, asn, router_id?, status?}, peerings: [{remote_address, remote_asn?, status (planned, active), remote_host_id?}]}`. Each remote address must be an observed neighbor without a peering; all is checked first. `201` with `{autonomous_systems, routing_instance, peerings}` created |

### Circuits
Reads need the `circuits` feature, writes `circuits.write` (admins have both); writes are audited (`circuits`) and tracked in the change log. A refused write is `422` with `detail = {message, fields}` (termination fields as `terminations.<A|Z>.<field>`); a duplicate is `409`. See [circuits.md](circuits.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/circuits/providers` | `{"providers": [Provider]}` by name. A Provider: `id`, `name`, `account`, `portal_url`, `noc_contact`, `admin_contact`, `comments`, the stamps (`created_by`, `created_at`, `updated_at`, `updated_by`), `circuit_count`, `network_count` |
| POST   | `/api/circuits/providers` | `{name, account?, portal_url?, noc_contact?, admin_contact?, comments?}`. `201`; `409` when the name is taken ignoring case |
| GET    | `/api/circuits/providers/{id}` | The Provider plus `networks` ([ProviderNetwork]) |
| PUT    | `/api/circuits/providers/{id}` | Any Provider field; left out keeps the value |
| DELETE | `/api/circuits/providers/{id}` | `{"ok": true}` (its networks go too); `409` with `detail = {message, affected, usage: {circuits, terminations}}` while it has circuits or terminations in its networks |
| GET    | `/api/circuits/provider-networks` | `{"provider_networks": [ProviderNetwork]}`; `provider_id=<id>`. A ProviderNetwork: `id`, `provider_id`, `provider_name`, `name`, `description`, the stamps, `termination_count` |
| POST   | `/api/circuits/provider-networks` | `{provider_id, name, description?}`. `201`; `409` when the provider has the name |
| GET / PUT / DELETE | `/api/circuits/provider-networks/{id}` | PUT `{name?, description?}` (another `provider_id` is `422`); DELETE `409` while terminations end in it |
| GET    | `/api/circuits/circuit-types` | `{"circuit_types": [CircuitType]}`: `id`, `name`, `description`, the stamps, `circuit_count` |
| POST   | `/api/circuits/circuit-types` | `{name, description?}`. `201`; `409` when the name is taken |
| GET / PUT / DELETE | `/api/circuits/circuit-types/{id}` | DELETE `409` while circuits use it |
| GET    | `/api/circuits/circuits` | `{"circuits": [Circuit]}` by provider then circuit ID; filters `provider_id`, `circuit_type_id`, `status`, `tenant_id`, `site_id`, `host_id` (a termination there), `q` (part of the circuit ID or description). A Circuit: `id`, `cid`, `provider_id`, `provider_name`, `circuit_type_id`, `circuit_type_name`, `status`, `tenant_id`, `tenant_name`, `install_date`, `termination_date`, `commit_rate_kbps`, `description`, `comments`, `billing_circuit_id`, `billing_circuit_name`, `billing_customer`, the stamps, `terminations` ([Termination], A first) |
| POST   | `/api/circuits/circuits` | `{cid, provider_id, circuit_type_id, status?, tenant_id?, install_date?, termination_date?, commit_rate_kbps?, description?, comments?, billing_circuit_id?, terminations?}`. A Termination: `term_side` (`A`, `Z`), exactly one of `site_id` / `provider_network_id`, `host_id?`, `interface_name?` (needs `host_id`), `port_speed_kbps?`, `upstream_speed_kbps?`, `xconnect_id?`, `pp_info?`, `description?`; read back with `id`, `circuit_id`, `site_name`, `provider_network_name`, `hostname` and the stamps. `201`; `409` when the provider has the circuit ID |
| GET    | `/api/circuits/circuits/{id}` | The Circuit plus `utilisation`: per termination on a device port with a commit rate, `term_side`, `host_id`, `interface_name`, `in_bps`, `out_bps`, `polled_at`, `commit_rate_kbps`, `in_pct_of_commit`, `out_pct_of_commit` (from the stored interface counters) |
| PUT    | `/api/circuits/circuits/{id}` | Any circuit field; `terminations` left out keeps them, a list replaces them (a side not listed is deleted) |
| DELETE | `/api/circuits/circuits/{id}` | `{"ok": true}`; its terminations go too |
| PUT    | `/api/circuits/circuits/{id}/terminations/{A\|Z}` | Create or change that side's termination (fields left out keep their value) |
| DELETE | `/api/circuits/circuits/{id}/terminations/{A\|Z}` | `{"ok": true}`; `404` when the side has none |
| GET    | `/api/circuits/hosts/{host_id}/circuits` | `{host_id, circuits}`: the Circuits with a termination on the device, each with `utilisation` |
| GET    | `/api/circuits/hosts/{host_id}/interfaces` | `{host_id, interfaces}`: the interface names Plexus knows for the device |
| GET    | `/api/circuits/choices` | `{hosts: [{id, hostname, ip_address}], sites: [{id, name}], tenants: [{id, name}]}` for the dialog's pickers |

### DCIM (racks, cables, patch panels, power)
Reads need the `dcim` feature, writes `dcim.write` (admins have both); writes are audited (`dcim`) and tracked in the change log. A refused value or broken rule is `422` with `detail = {message, fields}`; a duplicate name, an endpoint that already has a cable, or a delete of a record in use is `409`. See [dcim.md](dcim.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/dcim/{kind}` | A list of records; `kind` is `rack-roles`, `racks`, `rack-reservations`, `rear-ports`, `front-ports`, `modules`, `power-panels`, `power-feeds`, `power-ports` or `power-outlets`. Filters per kind (`site_id`, `floor_id`, `role_id`, `tenant_id`, `status`, `rack_id`, `host_id`, `type`, `rear_port_id`, `power_panel_id`, `power_port_id`) and `q` (name search). Rows carry display fields (`site_name`, `host_name`, `cable_id`, `cable_label`, counts) |
| POST   | `/api/dcim/{kind}` | Create; `201`. Racks: `{site_id, name, floor_id?, status?, role_id?, tenant_id?, u_height? (1-100, 42), desc_units?, width? (19/23), facility_id?, serial?, asset_tag?, description?, comments?}`; reservations `{rack_id, units: [int], user?, description?, tenant_id?}`; rear ports `{host_id, name, type?, positions?}`; front ports `{host_id, name, type?, rear_port_id, rear_port_position?}`; modules `{host_id, bay, module_type?, part_number?, serial?, asset_tag?, status?}`; panels `{site_id, name, floor_id?}`; feeds `{power_panel_id, name, rack_id?, status?, type?, supply?, phase?, voltage?, amperage?, max_utilization?}`; power ports `{host_id, name, maximum_draw?, allocated_draw?}`; outlets `{host_id, name, power_port_id?, feed_leg?}` |
| GET / PUT / DELETE | `/api/dcim/{kind}/{id}` | PUT changes the keys sent (the parent device, rack or panel is fixed); DELETE `409` while in use |
| GET    | `/api/dcim/racks/{id}/elevation` | `{rack, u_height, desc_units, units, faces: {front, rear}: [Block], unmounted, used_units, free_units, reservations}`; a Block is `{kind: device\|reservation\|empty, units, height, host_id?, name?, face?, mounted_here?}`, top first |
| GET    | `/api/dcim/racks/{id}/power` | `{feeds: [{id, name, type, status, available_power, allocated_draw, utilization}], capacity, allocated_draw, unfed_draw, utilization, port_count, ports}` (watts) |
| GET    | `/api/dcim/cables` | `[Cable]`; filters `host_id` (either end), `type`, `status`, `tenant_id`, `endpoint_type`, `q`. A Cable: `id`, `a_*`/`b_*` columns, `a` and `b` (endpoint with `type`, `id`, `host_id`, `name`, `host_name`, `label`), `status`, `type`, `label`, `color`, `length`, `length_unit`, `tenant_id`, `tenant_name`, `description`, the stamps |
| POST   | `/api/dcim/cables` | `{a: Endpoint, b: Endpoint, status?, type?, label?, color?, length?, length_unit?, tenant_id?, description?}`; an Endpoint is `{type, id}` or `{type: "interface", host_id, name}`. `201`; `409` when an end already has a cable; `422` for a bad pairing or an unknown end |
| GET / PUT / DELETE | `/api/dcim/cables/{id}` | PUT may change either end |
| GET    | `/api/dcim/trace` | `type` with `id`, or `type=interface&host_id=&name=`. `{start, steps: [{kind: cable\|internal, near, far, cable?, position?}], status: complete\|dead_end\|unconnected\|missing\|ambiguous\|loop, is_loop, destination, power_panel?}`; `404` for an unknown endpoint |
| GET    | `/api/dcim/hosts/{host_id}` | `{placement: {rack_id, rack_position, rack_face, height, rack_name, site_id, ...}, cables, counts}` |
| GET    | `/api/dcim/hosts/{host_id}/interfaces` | `{interfaces: [name]}` the interface names Plexus knows for the device |
| PUT    | `/api/dcim/hosts/{host_id}/placement` | `{rack_id?, rack_position?, rack_face?}`: mount, move or (`rack_id: null`) unrack; `422` when it does not fit, overlaps a device or reservation, or the rack is at another site. `PUT /api/hosts/{id}` accepts the same three keys |
| GET    | `/api/dcim/choices` | Every fixed choice set (statuses, port, cable and endpoint types, feed options) |

### Sync (NetBox, Nautobot, ServiceNow)
Reads need the `sync` feature; adding, editing, deleting and running jobs need `sync.write`; connections are admin only. A job that writes into Plexus (`import`, `bidirectional`) also needs admin, or only `inventory.write` when devices are its only object type, when it is saved and run for real (`403` otherwise). Every write and run is audited (`sync`). A refused value is `422` with `detail = {message, fields}`; a taken name, a connection used by jobs or a job already running is `409`. See [sync-framework.md](sync-framework.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/sync/catalog` | `{kinds: [{id, label, auth_types, notes}], object_types: [{id, label, key, fields, optional}], directions, conflict_policies, default_mappings: {kind: {object_type: {endpoint, paths, read_only, optional}}}, interval_min, interval_max}` |
| GET    | `/api/sync/connections` | `{"connections": [Connection]}`. A Connection: `id`, `name`, `kind` (`netbox`, `nautobot`, `servicenow`), `base_url`, `auth_type` (`token`, `basic`, `oauth`), `credential_id`, `credential_name`, `verify_tls`, `has_ca_pem`, `timeout_seconds`, `description`, `last_test_at`, `last_test_ok`, `last_test_message`, `job_count`, the stamps. Never a secret |
| GET    | `/api/sync/connections/{id}` | One Connection |
| POST   | `/api/sync/connections` | Admin. `{name, kind, base_url (https), auth_type, credential_id (a service credential), verify_tls?, ca_pem?, timeout_seconds? (5-300), description?}`. `201`; `409` for a taken name |
| PUT / DELETE | `/api/sync/connections/{id}` | Admin. PUT takes the POST body (`ca_pem: null` keeps the stored bundle, `""` removes it; the kind cannot change while jobs use it); DELETE `409` while jobs use it |
| POST   | `/api/sync/connections/{id}/test` | Admin. Signs in and reads one record: `{ok, message}` (also stored on the connection) |
| GET    | `/api/sync/jobs` | `{"jobs": [Job]}` (`?connection_id=`). A Job: `id`, `name`, `connection_id`, `connection_name`, `connection_kind`, `object_types`, `direction` (`import`, `export`, `bidirectional`), `conflict_policy` (`source_wins`, `plexus_wins`, `skip_conflicts`), `delete_missing`, `mappings`, `options` (`host_group`), `interval_minutes`, `enabled`, `description`, `last_run_id`, `last_run_status`, `last_run_at`, `last_attempt_at`, `running`, the stamps |
| GET    | `/api/sync/jobs/{id}` | One Job |
| POST   | `/api/sync/jobs` | `{name, connection_id, object_types: [sites\|manufacturers\|device_types\|vrfs\|vlans\|prefixes\|ip_addresses\|devices], direction?, conflict_policy?, delete_missing?, mappings?, host_group?, interval_minutes? (0 or 5-10080), enabled?, description?}`. `201`; `422` for a mapping that does not resolve against the connection's system |
| PUT / DELETE | `/api/sync/jobs/{id}` | PUT takes the POST body; DELETE removes the job with its runs (`409` while it runs) |
| POST   | `/api/sync/jobs/{id}/run` | `{dry_run: true}` (default) or `false`. `202` with the `running` Run; the run continues after the answer. `409` when the job is running |
| GET    | `/api/sync/runs` | `{"runs": [Run]}` newest first (`?job_id=`, `limit` up to 500). A Run: `id`, `job_id`, `job_name`, `dry_run`, `trigger` (`manual`, `schedule`), `status` (`running`, `success`, `partial`, `failed`), `started_by`, `started_at`, `finished_at`, `summary` (per object type: `remote_records`, `plexus_records`, `unchanged`, `create`, `update`, `delete`, `conflict`, `planned`, `applied`, `failed`, `skipped`, `fields`, `warnings?`, or `error`), `message` |
| GET    | `/api/sync/runs/{id}` | One Run |
| GET    | `/api/sync/runs/{id}/entries` | `{entries, total, limit, offset}` (`?object_type=&outcome=&limit=` up to 1000 `&offset=`). An entry: `id`, `object_type`, `key`, `action` (`create`, `update`, `delete`, `conflict`), `target` (`plexus`, `remote`), `changes` (`{field: {before, after}}`, a conflict `{field: {plexus, remote}}`), `outcome` (`planned`, `applied`, `failed`, `skipped`), `message` |

### Hardware lifecycle
Reads need the `lifecycle` feature, writes `lifecycle.write` (admins have both); writes are audited (`lifecycle`) and notices and contracts are tracked in the change log. A refused write is `422` with `detail = {message, fields}`; a duplicate device type, part number or contract ID is `409`. Dates are `YYYY-MM-DD` (`""` when unset). See [hardware-lifecycle.md](hardware-lifecycle.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/lifecycle/notices` | `{"notices": [Notice]}`; filters `device_type_id`, `q` (part of the model, part number or comments). A Notice: `id`, `device_type_id`, `device_type_model`, `device_type_part_number`, `manufacturer_name`, `part_number`, `end_of_sale`, `end_of_sw_maintenance`, `end_of_security_fixes`, `end_of_support`, `documentation_url`, `comments`, the stamps, `host_count` (devices it applies to), `stage` and `next` (`{milestone, label, date, days}` or null) as of today |
| POST   | `/api/lifecycle/notices` | `{device_type_id? \| part_number?, end_of_sale?, end_of_sw_maintenance?, end_of_security_fixes?, end_of_support?, documentation_url?, comments?}`: exactly one of `device_type_id` / `part_number`; a milestone may not be before an earlier one. `201`; `409` when the device type has a notice or the part number is taken ignoring case |
| GET    | `/api/lifecycle/notices/{id}` | The Notice plus `hosts`: `[{id, hostname, ip_address, via}]`, `via` listing `device_type`, `part_number` and/or `module` |
| PUT / DELETE | `/api/lifecycle/notices/{id}` | PUT takes any Notice field (left out keeps the value; send `device_type_id: null` with a `part_number` to switch); DELETE `{"ok": true}` |
| GET    | `/api/lifecycle/contracts` | `{"contracts": [Contract]}` by provider then contract ID; filters `host_id`, `state` (`covered`, `expiring`, `expired`, `not_started`), `q` (part of the provider, contract ID or support level). A Contract: `id`, `provider`, `contract_id`, `start_date`, `end_date`, `cost` (text with two decimals, or null), `currency`, `support_level`, `description`, `comments`, the stamps, `host_count`, `hosts` (`[{id, hostname, ip_address}]`), `state` |
| POST   | `/api/lifecycle/contracts` | `{provider, contract_id, start_date?, end_date?, cost?, currency?, support_level?, description?, comments?, host_ids?}`. `201`; `409` when the provider has the contract ID ignoring case; `422` with `fields.host_ids` for an unknown device |
| GET / PUT / DELETE | `/api/lifecycle/contracts/{id}` | PUT takes any Contract field; `host_ids` left out keeps the covered devices, a list replaces them |
| GET    | `/api/lifecycle/status` | `stage?`, `coverage?`, `q?`. `{summary: {devices, with_notice, past_end_of_support, by_stage, by_coverage}, devices: [Status], settings, stages, coverage_states}`; a Status: `host_id`, `hostname`, `ip_address`, `serial_number`, `model`, `device_type_id`, `device_type_model`, `manufacturer_name`, `lifecycle_status_name`, `notice_ids`, `stage` (`none`, `supported`, `end_of_sale`, `end_of_sw_maintenance`, `end_of_security_fixes`, `end_of_support`), `next`, `end_of_sale`, `days_to_end_of_sale`, `end_of_support`, `days_to_end_of_support`, `coverage` (`covered`, `expiring`, `expired`, `not_started`, `none`), `coverage_end`, `coverage_days`, `contracts` (`[{id, provider, contract_id, end_date, state}]`). The summary counts every device |
| GET    | `/api/lifecycle/status/export` | The filtered statuses as CSV (`hardware_lifecycle.csv`), user text guarded against formulas |
| GET    | `/api/lifecycle/hosts/{host_id}` | `{host_id, status: Status, notices: [Notice with via], contracts: [Contract]}`; `404` for an unknown device |
| GET    | `/api/lifecycle/choices` | `{hosts: [{id, hostname, ip_address}], device_types: [{id, manufacturer, model, part_number}], milestones: [{key, label}]}` for the dialogs' pickers |
| GET    | `/api/lifecycle/settings` | `{alerts_enabled, contract_warn_days, support_warn_days, last_check_at, last_check_alerts}` |
| PUT    | `/api/lifecycle/settings` | `{alerts_enabled?, contract_warn_days?, support_warn_days?}` (days 1 to 3650) |
| POST   | `/api/lifecycle/check` | Run the alert check now: `{ok, conditions, raised, cleared, resolved}`; `500` when it failed (details in the server log) |

### Hardware inventory
Components with a serial per host and their history ([hardware-inventory.md](hardware-inventory.md)). Reads need the `inventory` feature, the refresh `inventory.write`. Object scope: a host route answers `404` outside the caller's groups (the refresh `403` on a read-only group); the fleet lists keep the caller's readable hosts, and history of a deleted host is shown to unrestricted callers only. Times are UTC `YYYY-MM-DD HH:MM:SS`. A Component: `id`, `host_id`, `hostname`, `category` (`chassis`, `module`, `power_supply`, `fan`, `transceiver`, `other`), `slot`, `name`, `description`, `model`, `serial`, `hardware_rev`, `firmware_rev`, `software_rev`, `status` (`present`, `missing`, `removed`), `source` (`snmp`, `ssh`), `first_seen`, `last_seen`, `removed_at` (or null). An Event: `id`, `host_id` (null once the host is deleted), `hostname`, `occurred_at`, `event` (`baseline`, `installed`, `removed`, `replaced`, `moved`, `changed`), `category`, `slot`, `name`, `model`, `serial`, `previous_serial`, `previous_model`, `previous_slot`, `previous_host_id`, `previous_hostname`, `changes` (`{field: {before, after}}`, `{}` unless `changed`), `detail` (one sentence; the baseline count; it never names another host). For a caller limited to selected inventory groups, `previous_host_id` and `previous_hostname` are returned as `null` and `""` unless that host is readable to the caller (a deleted host: always cleared); this applies to all three routes that return events. The `event`, `category` and `status` filters take one value or a comma-separated list (`event=installed,removed,replaced,moved,changed`) matching any of them; an unknown value is `422`. `limit` is 1 to 500, `offset` 0 to 100,000; `total` counts the matching rows.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/hosts/{host_id}/hardware` | `{host_id, collected_at, source, state, message, components: [Component]}`; `state` is `ok`, `never` (no read yet) or `not_read` (the last attempt was not read: `message` says why); removed components included |
| GET    | `/api/hosts/{host_id}/hardware/events` | `event?`, `limit?`, `offset?`. `{total, events: [Event]}`, newest first |
| POST   | `/api/hosts/{host_id}/hardware/refresh` | Read the host now over SNMP with its effective SNMP profile and store the read: the body of `GET .../hardware` plus `new_events: [Event]`. `403` when the host's address awaits an admin's confirmation (admins may), `409` when SNMP is not enabled for the host, its device type is not read, it has no address, or another read of it is being stored; `502` when the device did not answer the read completely (nothing changed). Audited (`inventory` / `host.hardware_refresh`) |
| GET    | `/api/hardware/components` | `search?` (case-insensitive part of the serial, model, name, slot or hostname), `category?`, `status?`, `group_id?`, `limit?`, `offset?`. `{total, components: [Component]}` |
| GET    | `/api/hardware/components/export` | The same filters as CSV (`hardware_components.csv`, up to 50,000 rows); device text guarded against spreadsheet formulas |
| GET    | `/api/hardware/events` | `search?` (part of the serial, previous serial, model, hostname or slot), `event?`, `host_id?` (`404` outside the caller's scope), `category?`, `limit?`, `offset?`. `{total, events: [Event]}`, newest first |

`POST /api/hosts/{host_id}/fetch-serial` and `POST /api/groups/{group_id}/fetch-serials` also run `show inventory` on Cisco hosts and store the components (source `ssh`): the single-host response and each group result row carry `components` (the number stored; 0 for a driver without `show inventory`, a failed command or an empty list).

### Virtualization
Reads need the `virtualization` feature, writes `virtualization.write` (admins have both); the cloud sync is admin only. Writes are audited (`virtualization`) and tracked in the change log. A refused value is `422` with `detail = {message, fields}`; a duplicate name is `409`. See [virtualization.md](virtualization.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/virtualization/cluster-types` | `{"cluster_types": [ClusterType]}` by name: `id`, `name`, `description`, the stamps (`created_by`, `created_at`, `updated_at`, `updated_by`), `cluster_count` |
| POST   | `/api/virtualization/cluster-types` | `{name, description?}`. `201`; `409` when the name is taken ignoring case |
| GET / PUT / DELETE | `/api/virtualization/cluster-types/{id}` | PUT `{name?, description?}`; DELETE `409` while clusters have the type |
| GET / POST | `/api/virtualization/cluster-groups` | As cluster types (`{"cluster_groups": [...]}`) |
| GET / PUT / DELETE | `/api/virtualization/cluster-groups/{id}` | DELETE `409` while clusters are in the group |
| GET    | `/api/virtualization/clusters` | `{"clusters": [Cluster]}` by name; filters `cluster_type_id`, `cluster_group_id`, `site_id`, `tenant_id`, `search` (name or description). A Cluster: `id`, `name`, `cluster_type_id`, `cluster_type_name`, `cluster_group_id`, `cluster_group_name`, `site_id`, `site_name`, `tenant_id`, `tenant_name`, `description`, `comments`, `origin`, `cloud_key`, the stamps, `host_count`, `vm_count` |
| POST   | `/api/virtualization/clusters` | `{name, cluster_type_id, cluster_group_id?, site_id?, tenant_id?, description?, comments?}`. `201`; `422` naming an id that does not exist; `409` when the name is taken |
| GET    | `/api/virtualization/clusters/{id}` | The Cluster plus `hosts` (`id`, `hostname`, `ip_address`, `device_type`, `status`, `added_at`, `added_by`) and `virtual_machines` ([VM]) |
| PUT    | `/api/virtualization/clusters/{id}` | Any Cluster field; left out keeps the value, `null` clears a group, site or tenant |
| DELETE | `/api/virtualization/clusters/{id}` | `{"ok": true}`; `409` while it holds VMs |
| POST   | `/api/virtualization/clusters/{id}/hosts` | `{host_id}`: add a hypervisor host. `201` with `hosts`; `409` when a member already |
| DELETE | `/api/virtualization/clusters/{id}/hosts/{host_id}` | `{"ok": true}`; `404` when not a member |
| GET    | `/api/virtualization/hosts/{host_id}/clusters` | `{host_id, clusters}`: the clusters the host is a hypervisor of |
| GET    | `/api/virtualization/virtual-machines` | `{"virtual_machines": [VM]}` by name; filters `cluster_id`, `cluster_type_id`, `cluster_group_id`, `site_id` (the cluster's), `tenant_id`, `role_id`, `status`, `origin`, `search` (name, description, platform, primary IPs). A VM: `id`, `name`, `cluster_id`, `cluster_name`, `cluster_type_id`, `cluster_type_name`, `cluster_group_id`, `cluster_group_name`, `site_id`, `site_name`, `status`, `role_id`, `role_name`, `role_color`, `tenant_id`, `tenant_name`, `platform`, `vcpus`, `memory_mb`, `disk_gb`, `primary_ip4`, `primary_ip6`, `cloud_resource_id`, `cloud_account_id`, `cloud_resource_uid`, `cloud_provider`, `cloud_resource_type`, `cloud_resource_name`, `cloud_account_name`, `origin`, `description`, `comments`, the stamps, `interface_count` |
| POST   | `/api/virtualization/virtual-machines` | `{name, cluster_id, status?, role_id?, tenant_id?, platform?, vcpus?, memory_mb?, disk_gb?, primary_ip4?, primary_ip6?, cloud_resource_id?, description?, comments?}`. `cloud_resource_id` must be a compute instance (`422` otherwise) not mirrored by another VM (`409`). `201`; `409` when the cluster has the name |
| GET    | `/api/virtualization/virtual-machines/{id}` | The VM plus `interfaces` ([Interface]) |
| PUT    | `/api/virtualization/virtual-machines/{id}` | Any VM field; makes the VM `manual` (the cloud sync keeps its values) |
| DELETE | `/api/virtualization/virtual-machines/{id}` | `{"ok": true}`; its interfaces go too |
| GET    | `/api/virtualization/virtual-machines/{id}/interfaces` | `{"interfaces": [Interface]}`. An Interface: `id`, `vm_id`, `name`, `enabled`, `mac_address`, `mtu`, `mode`, `untagged_vlan_id`, `untagged_vlan_vid`, `untagged_vlan_name`, `vrf_id`, `vrf_name`, `description`, `addresses` (CIDR text), the stamps |
| POST   | `/api/virtualization/virtual-machines/{id}/interfaces` | `{name, enabled?, mac_address?, mtu?, mode?, untagged_vlan_id?, vrf_id?, description?, addresses?}`. `201`; `409` when the VM has the name |
| PUT / DELETE | `/api/virtualization/virtual-machines/{id}/interfaces/{interface_id}` | PUT any field; `addresses` given replace the set. Both make the VM `manual` |
| GET    | `/api/virtualization/tenants` | `{"tenants": [{id, name}]}` for the dialogs' tenant pickers |
| POST   | `/api/virtualization/sync-cloud` | Admin. `{account_id?}`: mirror the AWS, Azure and GCP compute instances as VMs now (one account, or all). `{ok, accounts, created, updated, unchanged, kept_manual, offline, skipped, failed}`; `404` for an unknown account |

### Locations and tenancy
Reads need the `organization` feature; region, tenant group and tenant writes are admin only. Writes are audited (`organization`) and tracked in the change log (`region`, `site`, `tenant_group`, `tenant`). A refused value is `422` with `detail = {message, fields}`; a duplicate name is `409`. See [locations-and-tenancy.md](locations-and-tenancy.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/organization/regions` | `{"regions": [Region]}` in tree order (siblings by name). A Region: `id`, `parent_id`, `name`, `description`, the stamps (`created_by`, `created_at`, `updated_by`, `updated_at`), `path` (names from the top joined with ` / `), `depth`, `child_count`, `site_count` (its own sites), `total_site_count` (with its descendants') |
| POST   | `/api/organization/regions` | `{name, parent_id?, description?}`. `201`; `409` when the parent has a region of the name ignoring case; `422` for an unknown parent |
| GET / PUT / DELETE | `/api/organization/regions/{id}` | PUT `{name?, parent_id?, description?}` (`parent_id` null: top level; itself or a descendant: `422`); DELETE `409` with `detail = {message, usage: {regions, sites}}` while it holds regions or sites |
| GET    | `/api/organization/locations` | `{regions, unassigned_sites}`: the top-level regions, each a Region plus `host_count` (hosts of its and its descendants' sites), `sites` and `children` (regions); a site `id`, `name`, `region_id`, `status`, `facility`, `time_zone`, `tenant_id`, `tenant_name`, `host_count`, `floors` (`id`, `name`, `floor_number`, `placed_device_count`) |
| GET    | `/api/organization/sites` | `{"sites": [...]}`: every site (the `/api/geo/sites` rows) with `region_name` and `tenant_name` |
| GET    | `/api/organization/tenant-groups` | `{"tenant_groups": [TenantGroup]}` in tree order: the Region fields with `tenant_count` and `total_tenant_count` instead of the site counts |
| POST   | `/api/organization/tenant-groups` | `{name, parent_id?, description?}`. `201`; `409` when the name is taken ignoring case |
| GET / PUT / DELETE | `/api/organization/tenant-groups/{id}` | PUT as regions; DELETE `409` while it has child groups, else `{"ok": true, "tenants": <left in no group>}` |
| GET    | `/api/organization/tenants` | `{"tenants": [Tenant]}` by name; `group_id=<id>` keeps the tenants of the group and its sub-groups. A Tenant: `id`, `name`, `group_id`, `group_name`, `description`, `comments`, the stamps |
| POST   | `/api/organization/tenants` | `{name, group_id?, description?, comments?}`. `201`; `409` when the name is taken ignoring case; `422` for an unknown group |
| GET    | `/api/organization/tenants/{id}` | The Tenant plus `counts`: rows it owns per kind (`hosts`, `prefixes`, `ip_addresses`, `vlans`, `vrfs`, `sites`, and every other table with a `tenant_id` column by table name) |
| PUT / DELETE | `/api/organization/tenants/{id}` | PUT `{name?, group_id?, description?, comments?}`; DELETE `{"ok": true, "released": counts}` (what it owned keeps existing with no tenant) |
| POST / PUT | `/api/geo/sites`, `/api/geo/sites/{id}` | `floor-plan` feature. Also take `region_id`, `status` (`active`, `planned`, `staging`, `decommissioning`, `retired`), `facility`, `time_zone` (IANA name or empty) and `tenant_id`; on PUT a key left out keeps its value and `null` clears a region or tenant. `422` naming each bad field |
| PATCH  | `/api/ipam/prefixes/{id}` | Admin. `{tenant_id}` (`null` clears); `{"ok": true, "prefix": ...}`; `400` naming `tenant_id` for an unknown tenant, `404` for an unknown prefix |
| PATCH  | `/api/ipam/allocations/{id}` | Admin. As prefixes, for an IP allocation |

Hosts: the create, update and bulk edit bodies take `tenant_id` (an unknown id is `400` naming it); host rows carry `tenant_id`, `tenant` (`{id, name}` or null) and `region_ids` (the site's region and the regions above it, nearest first). The inventory list and dynamic groups filter by `tenant_id=<id|none>` and `region_id=<id|none>` (a region includes the regions under it). `POST /api/ipam/prefixes` and `POST /api/ipam/subnets/{subnet}/allocations` take `tenant_id`; `GET /api/ipam/subnets/{subnet}[?vrf=]` lists the `prefixes` of that VRF (`id`, `vrf`, `description`, `source_name`, `provider`, `tenant_id`, `tenant_name`) and each allocation's `tenant_id` and `tenant_name`.

### Source device import
Admin only (and the `topology` and `inventory` features). See [After adding a source](meraki-topology.md#after-adding-a-source).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/sources/{org_ref}/importable-devices` | The devices of the source's latest collection that have a usable management address: `devices` (each `key` (node id), `name`, `ip`, `model`, `serial`, `kind`, `site`, `platform`, `device_type` it would get, `capabilities` `{snmp_polling, config_backup}`, `existing` (the inventory host it already is, by address or by the collection's match, or null)), `reason` (why the list is empty, else `""`), `provider`, `provider_note`, `snapshot_id`, `collected_at`, `suggested_group_name`, `max_devices`, `monitoring_enabled`. One device per address, sorted by name |
| POST   | `/api/sources/{org_ref}/import-devices` | `{device_keys, group_id \| new_group_name, snmp_profile_id?, backup_credential_id?}`. Everything is validated before anything is written (keys of the latest collection, an existing group or a new top-level name not taken (409), an existing SNMP profile, a credential the caller may use, and a backup only for devices Config Backups can read). Adds the devices not in the inventory (never changes an existing host; those are reported under `skipped`), assigns the SNMP profile to the group unless it already has another (`kept`), and creates a daily backup policy for the group unless it has one (`exists`). Returns `group {id, name, created}`, `added`, `skipped`, `errors`, `counts`, `snmp_profile {status, profile_id, profile_name}`, `backup_policy {status, policy_id, name, interval_seconds, retention_days}`, `monitoring_enabled`, `monitoring_mode {mode, set_on}` (`source` on the new group (`group`) or on the added hosts of an existing group (`hosts`); `none` when nothing was added) and `source_links {linked, backfilled}` (each added or found host is linked to its source device; hosts with no link are matched best effort for this source). Audited. 409 when the source has never been collected |
| POST   | `/api/sources/link-inventory-hosts` | Link the inventory hosts with no source link to a device of the stored collections of every source, best effort (the device the collection matched to the host, else the only one with its address, else the only one with its name). Never changes a mode or replaces a link. `{"ok": true, "checked", "linked"}`. Admin only. Audited |

### OPNsense firewall rules
Read-only views of an OPNsense firewall's filter rules, read from the `config.xml` its OPNsense collection stores as the config backup of its inventory host; the firewall is never contacted. Needs the `config-backups` feature and checks the caller's inventory group scope on the host (`404` outside it). Only parsed rules, aliases and NAT are returned, never the backup's text. See [opnsense-topology.md](opnsense-topology.md#firewall-rules-and-path-trace).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/opnsense/hosts/{host_id}/rules` | The rules of the host's newest successful backup in evaluation order: `host_id`, `host`, `available` (false, with an empty view and a `message`, when the host has no backup or it is no `config.xml`), `message`, `backup {id, captured_at, capture_method}`, `stats_collected_at` (when the rule counters were collected, null without), `stats_available`, `hostname`, `interfaces` (`key`, `device`, `description`, `enabled`, `addresses`, `dynamic`), `groups`, `tiers`, `rules`, `aliases` (`name`, `type`, `content`, `description`, `enabled`; credentials in a URL are masked), `nat {outbound_mode, port_forwards, outbound, one_to_one}`, `notes` (what the configuration uses that is not read), `summary` (rule count and the count of each flag). Each rule: `number` (the number a path trace names), `key` (its uuid, else a key of what it matches), `uuid`, `tier` (`automation`, `floating`, `group`, `interface`), `action`, `interfaces`, `zones` (interface keys, groups expanded; `["*"]` for every interface), `direction`, `family`, `protocol`, `quick`, `disabled`, `description`, `gateway`, `log`, `source` and `destination` (`text`, `port`, `any`, `negate`, `cidrs`, `ports`, `aliases`, `missing_aliases`, `unresolved`), `unresolved`, `flags` (`any_any`, `shadowed`, `disabled`, `missing_alias`, `unused`), `shadowed_by` (the number of the rule that takes its flows first), `shadow` (`redundant`: same action, `conflicting`: the opposite), `missing_aliases`, `stats` (`evaluations`, `packets`, `bytes`, `states`, `pf_rules`, or null; matched by the rule's pf `label`, else its uuid), `label` (the pf label the firewall's log lines and counters name the rule by: an MVC rule's uuid, a legacy rule's hash), `log_evidence` (null without firewall log lines in the window: `rule_key`, `passes`, `blocks` in the window, `passes_recent`, `blocks_recent` in the last hour, `last_seen`, `seen_on` (`igb1 in`), `flows` [`action`, `source`, `destination`, `protocol`, `destination_port`, `hits`, `last_seen`]). The view's `log_evidence`: `enabled` (the receiver switch), `received_at` (newest evidence of the host, null when none), `window_hours`, `recent_hours`, `bucket_seconds`, `unmatched` (the evidence of labels no rule of the backup has, each with `name`). `alias_tables`: the pf tables the collection read for the path trace, `read_at` (UTC, null when none) and `tables` by alias name (`entry_count`, `total`, `truncated`; never the entries), see [opnsense-topology.md](opnsense-topology.md#alias-tables). See [opnsense-topology.md](opnsense-topology.md#firewall-log-evidence) |
| GET    | `/api/opnsense/hosts/{host_id}/rules/diff` | `?from_backup=&to_backup=` (two successful backups of the host; both omitted: the newest against the one before it). `host_id`, `available` (false with a `message` when there are not two backups), `from_backup`, `to_backup`, `rules {added, removed, changed}` (a change: `key`, `number_before`, `number_after`, `moved`, `changes [{field, before, after}]`, `before`, `after`), `aliases {added, removed, changed}`, `nat {outbound_mode ({before, after} or null), port_forwards, outbound, one_to_one}` (each `{added, removed, changed}`), `summary {rules, aliases, nat}`. `404` for a backup of another host; `422` when a backup is no `config.xml` |

### Playbooks
| Method | Endpoint              | Description                                      |
|--------|-----------------------|--------------------------------------------------|
| GET    | `/api/playbooks`      | List all (with last run status). Each carries `input_schema` (the effective typed run inputs), `input_schema_source` (`stored`, `code`, `none`), `supports_dry_run`, `permissions` and, for the caller, `can_run` and `can_commit` |
| POST   | `/api/playbooks`      | Register `{name, filename, description, tags}`; optional `input_schema` and (admin only) `permissions`. A bad schema answers `422` with `detail.fields` keyed `<index>.<attr>` |
| PUT    | `/api/playbooks/{id}` | Update; same optional `input_schema` and (admin only) `permissions` |
| DELETE | `/api/playbooks/{id}` | Unregister                                       |
| GET    | `/api/playbooks/{id}/input-schema` | The run form: `schema`, `source`, `supports_dry_run`, `permissions`, `can_run`, `can_commit` |
| PUT    | `/api/playbooks/{id}/input-schema` | `{"schema": [...]}` replaces the stored schema (audited as `config` / `playbook.input_schema`); `[]` falls back to the code schema. Field types: `string`, `text`, `integer`, `boolean`, `choice`, `multichoice`, `list`, `ip`, `cidr`, `host`, `group`, `secret`; attributes `name`, `type`, `label`, `help`, `default`, `required`, `choices`, `min`, `max`, `regex`. See [jobs.md](jobs.md#run-inputs) |
| PUT    | `/api/playbooks/{id}/permissions` | Admin only (`403` otherwise), audited as `config` / `playbook.permissions`. `{"run": {"roles": [], "groups": []}, "commit": {...}}`: roles from `admin`, `user`; groups are access group ids (`422` for an unknown one). An empty rule allows everyone with `jobs`; an empty commit rule follows the run rule; admins always pass |

### Templates
| Method | Endpoint              | Description                             |
|--------|-----------------------|-----------------------------------------|
| GET    | `/api/templates`      | List all                                |
| POST   | `/api/templates`      | Create `{name, content, description}`   |
| GET    | `/api/templates/{id}` | Get one                                 |
| PUT    | `/api/templates/{id}` | Update `{name, content, description}`   |
| DELETE | `/api/templates/{id}` | Delete                                  |

### Git data sources
Admin only. Git repositories templates, Ansible playbooks and config contexts sync from (migration 0093). Writes and syncs are audited (category `config`, actions `git_source_create`, `git_source_update`, `git_source_delete`, `git_source_sync`). Templates, playbooks and intended configuration contexts now carry `git_source_id`, `git_source_name`, `git_path` and `git_commit`; one a source owns answers `409` to `PUT` and `DELETE` (a playbook's `input_schema` and `permissions` stay writable). See [git-data-sources.md](git-data-sources.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/git-sources` | `{"sources": [Source], "content_types": ["templates", "playbooks", "config_contexts"]}` by name. A Source: `id, name, remote_url, branch, credential_id, credential_name, provides, sync_interval_minutes, enabled, status` (`never`, `syncing`, `ok`, `warning`, `error`), `error, last_commit, last_attempt_at, last_synced_at, summary` (the newest successful sync's `{commit, counts, warnings}`), `object_counts, created_at, updated_at, updated_by` |
| POST   | `/api/git-sources` | `{name, remote_url, branch?, credential_id?, provides?, sync_interval_minutes?, enabled?}`. `remote_url` is `https://`, `ssh://` or `user@host:path` without credentials; `credential_id` a service credential; `sync_interval_minutes` `0` or 5 to 10080. `201` with the Source; `400` for a bad field, `409` for a taken name |
| GET    | `/api/git-sources/{id}` | The Source |
| PUT    | `/api/git-sources/{id}` | Full replace, same body and checks. A new `remote_url` discards the working copy |
| DELETE | `/api/git-sources/{id}` | Removes the records it owns, then the source: `{"ok": true, "removed": n, "detached": n}` (`detached`: kept because job history references them). `409` while it syncs |
| GET    | `/api/git-sources/{id}/objects` | `{"objects": {"templates": [...], "playbooks": [...], "config_contexts": [...]}}`: id, name, `git_path`, `git_commit` of each record it owns |
| POST   | `/api/git-sources/{id}/sync` | Sync now: `{ok, source, result}`. `result` is `{commit, counts: {<type>: {created, updated, unchanged, removed, detached}}, warnings: [{path, message}]}`, or `null` with `ok: false` when the fetch failed (the message is the Source's `error`; no record changed). `409` while a sync of it runs |

### Intended configuration
Everything needs the `config-drift` feature; the rows marked *Admin* need an administrator. Template and context writes and `generate` are audited (category `config`). Errors use the usual `{ok: false, error: {code, message}}` envelope: `400` for bad input, `404` for an unknown id, `409` when the name is taken ignoring case. See [intended-config.md](intended-config.md).

A Template: `id`, `name`, `kind` (`device` or `snippet`), `device_type` (`""`: any driver), `role_id`, `site_id`, `group_id` (null: any; always empty on a snippet), `template_text`, `description`, `enabled`, `created_at`, `updated_at`, `updated_by`, `host_count` (hosts whose stored intended configuration came from it). A Context: `id`, `name`, `weight` (0 to 100000), `data` (a JSON object), `description`, `enabled`, `device_type`, `role_id`, `site_id`, `group_id`, `host_id`, `created_at`, `updated_at`, `updated_by`. A Row: `host_id`, `hostname`, `ip_address`, `group_id`, `group_name`, `template_id`, `template_name`, `status` (`ok`, `error`), `error` (text or null), `compliance` (`compliant`, `non_compliant`, `unknown`), `missing_count`, `extra_count`, `backup_id`, `generated_at`, `changed_at`, `compared_at`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/intended-config/templates` | `{"templates": [Template]}` by name |
| POST   | `/api/intended-config/templates` | *Admin.* `{name, kind, device_type?, role_id?, site_id?, group_id?, template_text?, description?, enabled?}`. `201` with the Template. A Jinja syntax error gives `400` with `detail = {message, line}` |
| GET    | `/api/intended-config/templates/{id}` | The Template |
| PUT    | `/api/intended-config/templates/{id}` | *Admin.* Full replace, same body and checks |
| DELETE | `/api/intended-config/templates/{id}` | *Admin.* `{"ok": true}` |
| GET    | `/api/intended-config/contexts` | `{"contexts": [Context]}` by weight, then name |
| POST   | `/api/intended-config/contexts` | *Admin.* `{name, data, weight?, description?, enabled?, device_type?, role_id?, site_id?, group_id?, host_id?}`; `data` must be a JSON object of at most 65536 characters. `201` with the Context |
| GET    | `/api/intended-config/contexts/{id}` | The Context |
| PUT    | `/api/intended-config/contexts/{id}` | *Admin.* Full replace |
| DELETE | `/api/intended-config/contexts/{id}` | *Admin.* `{"ok": true}` |
| POST   | `/api/intended-config/preview` | *Admin.* `{host_id, template_id?, template_text?}`: renders `template_text` (under the named template's name when `template_id` is given too), else the named template, else the template the host selects. `{template_name, config_text, error}`; `error` is null or `{message, template, line}`. Stores nothing |
| GET    | `/api/intended-config/hosts/{host_id}/variables` | `{variables, contexts: [{id, name, weight}]}`: what the host's template sees and the contexts merged, in merge order |
| GET    | `/api/intended-config/hosts` | `?group_id=`, `?compliance=`, `?status=`. `{rows: [Row], counts: {hosts, generated, errors, compliant, non_compliant, unknown, no_template}}`; the counts cover every host whatever the filters |
| GET    | `/api/intended-config/hosts/{host_id}` | The Row plus `config_text`, `lines: [{text, missing}]`, `extra: [{path, text}]` and `backup: {id, captured_at}` (null when not compared). `404` when the host has no intended configuration |
| POST   | `/api/intended-config/generate` | `{host_ids?, group_id?}` (neither: every host). Renders and compares now: `{hosts, generated, changed, errors, no_template}` |
| GET    | `/api/intended-config/hosts/{host_id}/remediation` | A Remediation: `host_id`, `hostname`, `ip_address`, `device_type`, `group_id`, `template_name`, `backup` (`{id, captured_at}` or null), `state` (`ok`, `unsupported`, `unavailable`), `reason`, `platform`, `commands` (indented, removals first in each block), `added`, `removed`, `ignored`, `notes`. Stores and pushes nothing |
| POST   | `/api/intended-config/remediation` | Exactly one of `{host_ids}`, `{group_id}`, `{dynamic_group_id}` (at most 500 hosts): `{hosts: [Remediation], counts: {hosts, with_commands, unsupported, unavailable}}` |
| GET    | `/api/intended-config/remediation-ignores` | *Admin.* `{"rules": [{id, kind, pattern, device_type, description, enabled, created_at, updated_at, updated_by}]}` |
| POST   | `/api/intended-config/remediation-ignores` | *Admin.* `{kind, pattern, device_type?, description?, enabled?}`; `kind` is `exact`, `prefix` or `regex` (RE2: a lookaround or backreference is `400`). `201` with the rule |
| PUT    | `/api/intended-config/remediation-ignores/{id}` | *Admin.* Full replace |
| DELETE | `/api/intended-config/remediation-ignores/{id}` | *Admin.* `{"ok": true}` |
| POST   | `/api/deployments/intended-remediation` | Needs `deployments` too. The targets as above plus `credential_id`, `name?`, `description?`: one deployment per host with commands (change type `intended-remediation`), `{deployments: [{id, host_id, hostname, status, requires_approval, approval_status, commands}], skipped: [{host_id, hostname, reason}]}` |

### Export templates
Any signed-in user reads and renders the templates of the object types whose feature they hold (`host`: `inventory`; `prefix`, `ip_address`, `vlan`: `ipam`; `circuit`: `circuits`; `site`: `organization`); the rows marked *Admin* need an administrator. Writes and renders are audited (category `export_templates`). `400` for bad input or a template that fails, `404` for an unknown id or a type the caller does not read, `409` when the object type has a template of that name ignoring case. See [export-templates.md](export-templates.md).

An ExportTemplate: `id`, `name`, `object_type`, `description`, `template_text`, `mime_type`, `file_extension` (no dot; may be empty), `as_attachment`, `created_by`, `created_at`, `updated_by`, `updated_at`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/export-templates` | `?object_type=`. `{"templates": [ExportTemplate]}` by object type, then name |
| GET    | `/api/export-templates/object-types` | `{"object_types": [{key, label, feature, filters, fields, tags, readable}]}` |
| GET    | `/api/export-templates/{id}` | The ExportTemplate |
| GET    | `/api/export-templates/{id}/render` | The type's filters in the query string (see the guide). The rendered file with the template's `Content-Type` (plus `charset=utf-8`) and `Content-Disposition` (`attachment` or `inline`, `filename` from the name and extension). A template that fails gives `400` with `detail = {message, line}`; a scoped caller gets `403` for `prefix` and `ip_address` |
| POST   | `/api/export-templates` | *Admin.* `{name, object_type, template_text?, description?, mime_type?, file_extension?, as_attachment?}`. `201` with the ExportTemplate. A Jinja syntax error gives `400` with `detail = {message, line}` |
| PUT    | `/api/export-templates/{id}` | *Admin.* Full replace, same body and checks |
| DELETE | `/api/export-templates/{id}` | *Admin.* `{"ok": true}` |
| POST   | `/api/export-templates/preview` | *Admin.* `{object_type, template_text, limit?}` (default 20, at most 1000) and the type's filters in the query string: `{output, error, count, total}`; `error` is null or `{message, template, line}`. Stores nothing |

### Credentials
| Method | Endpoint                | Description                                   |
|--------|-------------------------|-----------------------------------------------|
| GET    | `/api/credentials`      | List all (passwords masked); an external reference shows as `ext_provider_id`, `ext_provider_name`, `ext_path`, `ext_key`, `ext_secret_key` |
| POST   | `/api/credentials`      | Create `{name, username, password, secret}`, or `{name, username, external: {provider_id, path, key?, secret_key?}}` to read the password from a secrets provider |
| PUT    | `/api/credentials/{id}` | Update; `external` replaces a stored password, a new `password` replaces a reference |
| GET    | `/api/credentials/{id}/usage` | Where the caller's credential is used: one entry per kind with at least one record, `{kind, label, count, effect, items: [{id, name}], hidden}`. `effect`: `blocks` (a job awaiting approval, queued or running: the delete is refused), `deleted` (removed with it: backup policies, compliance assignments, deployments), `cleared` (kept without it: finished jobs, counted only, git sources, sync connections, inventory group discovery), `breaks` (kept pointing at it: FDM hosts, lab devices, upgrade campaigns that are not finished, the default and service credential settings). `items` names at most 10 records; `count` is exact. Records outside a scoped caller's inventory groups are counted in `hidden`, not named. Owner only: `404` unknown, `403` another user's or a service credential |
| DELETE | `/api/credentials/{id}` | Delete. Finished jobs keep their rows with `credential_id` null; what the usage marks `deleted` goes with it. `409` while a job that uses it is not finished: `{ok: false, error: {code, message}, detail: {message, affected, usage}}`, `message` naming the jobs (`Credential "lab-admin" is used by 2 queued or running jobs (#41, #42). Cancel the jobs or wait for them to finish, then delete it.`), `affected` their count, `usage` the report above |
| GET    | `/api/credentials/secrets-providers` | The enabled providers the caller may reference (`id`, `name`, `provider_type`): admins all, others those allowing personal credentials |

Service credentials (`/api/credentials/service`) and secret variables
(`/api/secret-variables`, `external: {provider_id, path, key?}` instead of
`value`) take the same reference. See
[secrets-providers.md](secrets-providers.md).

`GET /api/credentials/service/{id}/usage` (admin) answers the same report
for a service credential (`404` unless it is one), and
`DELETE /api/credentials/service/{id}` refuses with the same `409` body.

A secret variable also takes and returns `usable_by: {roles, groups}`: the
user roles (`user`, `admin`) and access group ids whose jobs may have it
resolved. Empty or left out on create is open (every user who may run the
job); left out on update keeps the rule, and `{}` opens it.
`{"roles": ["admin"]}` keeps the secret to admins. A bad role or
an access group id that does not exist answers `422` with
`{message, fields}`. Admins and the API token are always allowed. See
[jobs.md](jobs.md#who-may-use-a-secret-variable).

### Secrets providers
Reads need the `secrets-providers` feature. Create, update, delete and test
are admin only (an admin session or the server API token; others get
`403`). A provider's own secrets are
write-only (`secrets_set` lists which are stored); no route returns a
resolved value. Audited as `secrets_providers`. See
[secrets-providers.md](secrets-providers.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/secrets-providers` | `{providers: [{id, name, provider_type, description, enabled, allow_user_credentials, cache_ttl, config, secrets_set, credential_count, secret_variable_count, sdk: {status, missing}}], types: [...]}` |
| GET    | `/api/secrets-providers/{id}` | One provider |
| POST   | `/api/secrets-providers` | `{name, provider_type (vault, aws, azure), description?, enabled?, allow_user_credentials?, cache_ttl? (0-3600, 300), config, secrets}`; `201 {id}`, `409` taken name, `400` bad settings |
| PUT    | `/api/secrets-providers/{id}` | Any field but `provider_type`; a blank or missing secret keeps the stored one, unless the address or TLS settings change: then `400` until the secrets are sent again |
| DELETE | `/api/secrets-providers/{id}` | `409` while a credential or secret variable references it |
| POST   | `/api/secrets-providers/{id}/test` | `{path, key?}`: resolves without the cache; `{ok: true}` or `{ok: false, code, message}`, never the value |

### Jobs
| Method | Endpoint                | Description                |
|--------|-------------------------|----------------------------|
| GET    | `/api/jobs`             | List job history           |
| GET    | `/api/jobs/{id}`        | Job detail. `status` is `pending_approval`, `queued`, `running`, `success`, `partial` (some devices finished, some failed), `failed`, `cancelled` or `denied`; `hosts_ok` and `hosts_failed` count devices |
| GET    | `/api/jobs/{id}/events` | All log events for a job, for its launcher or an admin. Configuration secrets in the messages are masked (`********`) unless the caller is an admin, the API token, or holds `config-backups.write` with write access to every target of the job (`docs/jobs.md#device-secrets-in-job-output`) |
| POST   | `/api/jobs/launch`      | Launch a job (see below)   |
| POST   | `/api/jobs/{id}/retry`  | Same job again, on all its targets, for a `failed`, `partial`, `cancelled` or `denied` job (`400` otherwise); a live job needs the task's commit permission |
| POST   | `/api/jobs/{id}/rerun`  | Same job, live; needs the task's commit permission |
| POST   | `/api/jobs/{id}/cancel` | Cancel a job awaiting approval, queued or running |
| GET    | `/api/jobs/approvals`   | Needs `jobs.approve`. Jobs in `pending_approval` the caller may decide, oldest first: within the caller's object scope (every target writable) and not launched by the caller. `limit` 1 to 500 (200). Same fields as `GET /api/jobs/{id}` |
| POST   | `/api/jobs/{id}/approve` | Needs `jobs.approve`. `{comment?}` (at most 2000 characters). A job in `pending_approval` moves to `queued` and runs as usual: `{ok, job_id, status: "queued", approval_status: "approved"}`. `400` when the job is not awaiting approval, `403` for the job's own requester (admins included), `409` when another decision or a cancel won |
| POST   | `/api/jobs/{id}/deny`   | Needs `jobs.approve`. `{comment?}`. The job ends in `denied` (terminal, never runs): `{ok, job_id, status: "denied", approval_status: "denied"}`; errors as for approve |
| WS     | `/ws/jobs/{id}`         | Real-time event stream. Like every `/ws/*` socket, a handshake whose `Origin` header names another host than the request's `Host` is closed unless the origin is listed in `APP_CORS_ORIGINS` or the browser sends `Sec-Fetch-Site: same-origin`; a client that sends no `Origin` (a script, not a browser) is not affected. Messages are masked as on `GET /api/jobs/{id}/events` |

**Launch payload:**
```json
{
  "playbook_id": 3,
  "inventory_group_id": 1,
  "credential_id": 1,
  "template_id": 1,
  "commit": false,
  "inputs": { "vlan_id": 120, "peer": "192.0.2.10" }
}
```

`commit` defaults to `false` (dry run: Python `dry_run=True`, Ansible
`--check --diff`); the legacy `dry_run` flag is still accepted and `commit`
wins. `inputs` (legacy name `parameters`) is checked against the task's
input schema: `422` with `detail.fields` (one message per field) for a bad
value or a host, group or secret that does not exist. A dry run of a task
with `supports_dry_run` false answers `422` (`fields.commit`). A caller the
task's run, or for a live run commit, permission refuses gets `403`. The job
record keeps the inputs in `parameters`, secret inputs as `{{secret.NAME}}`
references only, and the mode in `dry_run`.

A task with `approval_required` (`GET`/`POST`/`PUT /api/playbooks`, admin
only to change) launches, retries and re-runs jobs in status
`pending_approval` (`{"job_id": 7, "status": "pending_approval"}`), which the
queue never starts. A job row carries `approval_status` (`not_required`,
`pending`, `approved`, `denied`), `approved_by` (who decided, for an approval
or a denial), `approved_at` (UTC ISO 8601) and `approval_comment`. See
[jobs.md](jobs.md#approvals).

### Integration availability mutes
Mutes of the entities the integrations collect (Meraki, Cato, FMC, Panorama, Appgate, OPNsense, AWS, Azure, GCP). A muted entity is left off the Dashboard and raises no alert. See [meraki-topology.md](meraki-topology.md#muting).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/availability/topology/mutes` | `monitoring` feature. `mutes`: each with `id`, `provider`, `org_ref`, `scope` (`entity`, `site`), `entity_type`, `entity_id`, `site`, `reason`, `created_by`, `created_at` (UTC) |
| POST   | `/api/availability/topology/mutes` | `monitoring` feature, audited. `provider`, `org_ref`, `scope`, `reason` (1 to 500 characters) and, for `entity`, `entity_type` and `entity_id`, or for `site`, `site`. `404` when no tracked entity matches. Muting the same target again updates the reason. Returns `201` with `mute` and `acknowledged` (open host alerts acknowledged as `muted`) |
| DELETE | `/api/availability/topology/mutes/{id}` | `monitoring` feature, audited. `404` when absent |

### Integration entity metrics and SLA
Latency, jitter and loss reported by an integration for an entity (OPNsense gateways: dpinger RTT, RTT deviation as jitter, loss), and SLA targets of integration entities. See [sla-monitoring.md](sla-monitoring.md#targets-of-integration-entities).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/availability/topology/metrics` | `monitoring` feature. `provider`, `org_ref`, `entity_type`, `entity_id` (all required), `days` (1 to 365, default 7), `limit` (raw samples, 1 to 50000, default 5000). Returns `window_start`, `window_end` (UTC), `summary` (`avg_latency_ms`, `jitter_ms`, `avg_packet_loss_pct`, `avg_in_bps`, `avg_out_bps` and their `*_samples` counts, `traffic_in_samples` / `traffic_out_samples` for the traffic, over the window), `samples` (the raw samples still retained: `sampled_at`, `latency_ms`, `jitter_ms`, `loss_pct`, `in_bps`, `out_bps`, each `null` when not measured, oldest first) and `daily` (one row per UTC `day` with `latency`, `jitter`, `packet_loss`, `traffic_in`, `traffic_out` each `{avg, min, max, samples}` when measured that day; kept for `sla_retention_days`). `in_bps` / `out_bps` are the traffic received / sent through the entity in bits per second, averaged between two collections (OPNsense tunnels and OpenVPN servers) |
| GET    | `/api/sla/compliance?scope=topology` | Latest status of every (target, entity) of the targets that have a `provider`, worst first: `target_id`, `target_name`, `provider`, `org_ref`, `entity_type`, `entity_id`, `name`, `site`, `metric`, `value`, `target_value`, `warning_value`, `status`, `sample_count`, `window_days`, `window_start`, `window_end`, `evaluated_at`, `status_since`. Filters `provider`, `org_ref`, `entity_type`, `entity_id`, `target_id`. Without `scope` (or `scope=hosts`) the host rows as before |
| GET    | `/api/sla/compliance/history?scope=topology` | Status changes of those targets, newest first; filters `target_id`, `provider`, `org_ref`, `entity_id`, `limit` |

`POST /api/sla/targets` and `PUT /api/sla/targets/{id}` accept `provider` (a source type such as `opnsense`), `org_ref`, `entity_type` and `entity_id`: a target with a `provider` applies to the tracked entities of that provider (narrowed by the others when set) instead of hosts, and must not have `host_id` or `group_id` (400). `GET /api/sla/targets` returns these fields. `GET /api/availability/topology/summary` gives each entity `avg_latency_ms`, `jitter_ms`, `avg_packet_loss_pct`, `avg_in_bps`, `avg_out_bps` (window means, `null` without samples) and `sla_status` (the worst latest status of its targets, `null` without one). `POST /api/sla/evaluate` also returns `topology_evaluation` (counts as `evaluation`, plus `muted`).

Source status reads ([monitoring.md](monitoring.md#source-status-reads)):

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET / PUT | `/api/admin/monitoring` | Also `source_status_interval_seconds` (default 300; 0 turns status reads off; otherwise saved between `min_interval_seconds` and 86400) |
| POST / PUT | `/api/sources`, `/api/sources/{org_ref}` | Also `status_interval_seconds`: the source's own seconds between status reads (Meraki and Cato; `null` uses the global interval, `0` none, otherwise saved between `min_interval_seconds` and 86400; negative is `422`). On PUT it is left alone when absent and `null` clears it. Source rows carry it (`null` when global) |
| GET | `/api/availability/topology/summary` | Each `orgs` row also carries `last_collection_at` (its last full collection; for a cloud, the newest discovery of its enabled accounts), `last_status_read_at`, `last_status_ok_at` (`null` when none) and `status_read_error` (`""` when the last read worked) |

`GET /api/availability/topology/summary` marks each entity with `muted` and `mute` (`id`, `scope`, `site`, `reason`, `created_by`, `created_at`, or null) and returns a `muted` total; its `up`, `degraded`, `down`, `unknown`, `avg_uptime_pct` and `total_outages` leave muted entities out. In `GET /api/dashboard`, `topology.entity_counts`, `by_provider` and `by_source` count a muted down or degraded entity under `muted`, and `problems` and `problem_count` leave it out.

`GET /api/monitoring/hosts/{host_id}/vendor-status` (`monitoring` feature, follows the host's object scope) returns the newest vendor-specific state the poll read from the host: `kind` (`apc_ups` for an APC Smart-UPS, `synology_dsm` for a Synology NAS), `status` and `polled_at` (UTC), or `kind` `""` and an empty `status` when there is none. For a UPS, `status` has `model`, `firmware` (as the UPS reports it), `firmware_version`, `serial`, `output_status` / `output_status_label`, `battery_status` / `battery_status_label`, `battery_capacity_pct`, `runtime_minutes`, `output_load_pct`, `battery_needs_replacing`, `input_voltage_v`, `input_frequency_hz`, `output_voltage_v`, `last_transfer_cause` / `last_transfer_cause_label`, `battery_temperature_c`, `probe_temperature_c` (each `null` when the UPS does not report it) and the card's `nmc_model`, `nmc_firmware`, `nmc_application`, `nmc_application_firmware`, `nmc_serial`, `nmc_hardware`. See [apc-ups.md](apc-ups.md). For a Synology NAS, `status` has `model`, `serial`, `version` (as the NAS reports it), `dsm_version` (normalized), `upgrade_available` / `upgrade_available_label`, `temperature_c`, and a code with `_label` and `_class` (`ok`, `degraded`, `failed`, `action`, `unused`, `unknown`) for `system_status`, `power_status`, `system_fan_status`, `cpu_fan_status`, `thermal_status`, `ha_cluster_status` and `ha_heartbeat_status`; `disks`, `volumes` and `expansion_units` are lists (`null` when the table was not read). See [synology.md](synology.md).

Manual dependencies (host down root cause; `inventory` feature, write on `PUT`, object scope): `GET /api/hosts/{host_id}/dependencies` gives `{host_id, parents, hidden_parents, group_parents, hidden_group_parents, effective, dependants, hidden_dependants, dependant_groups, hidden_dependant_groups}`; each parent / dependant is `{id, hostname, ip_address, group_id}`, `effective` says which parents the root cause uses (`host`, `group` or `""`), and the `hidden_*` counts are those outside the caller's groups. `PUT /api/hosts/{host_id}/dependencies` with `{"parent_ids": [...]}` (at most 20; `[]` clears: the host then uses its group's) answers the same body; `400` for the host itself or a cycle (`detail` names its hosts; one outside the caller's groups as "a host outside your groups"), `404` for a parent that does not exist or is outside the caller's scope (the same answer for both); a parent the caller cannot see stays. `GET` / `PUT /api/inventory/{group_id}/dependencies` (`{group_id, parents, hidden_parents}`) do the same for every host of a group that names none of its own. Audited (`inventory` / `host.dependencies`, `group.dependencies`). `GET /api/monitoring/alerts/{alert_id}/correlation` also gives `down_host_alerts` (for a routing neighbor or interface alert: the open `host_down` / `host_unreachable` alerts of the hosts it names) and `neighbor_alerts` (for a host down alert: the open neighbor alerts that name its host), each `{id, host_id, metric, message, dedup_key}`, only of hosts the caller may read. See [monitoring.md](monitoring.md#host-down-and-unreachable-hosts).

`GET /api/monitoring/polls` gives each row `reachability` (`down`: the host is reported down and is a root cause, alert `host_down`; `unreachable`: it is reported down behind another down host, alert `host_unreachable`; `""` otherwise), `down_since` (UTC, the down transition, `null` when not reported down) and `unreachable_behind` (for `unreachable`, the names of the root causes; a caller limited to selected inventory groups gets only those of hosts in its groups, so the list may be empty). `GET` / `PUT /api/admin/monitoring` carry `host_down_after_polls` (default 2, 1 to 10): how many failed polls in a row report a host down, and `icmp_down_detection` (default `true`): a ping with no reply fails the poll of a host that gave no SNMP, SSH or API answer. `enabled` is `true` on a new install. See [monitoring.md](monitoring.md#host-down-and-unreachable-hosts). They also carry `stp_health_enabled` and `lacp_health_enabled` (default `true`) and `stp_max_vlans` (default 16, 0 to 256), the layer 2 health reads ([monitoring.md](monitoring.md#spanning-tree-and-lacp-port-channels)); a poll's `if_details` rows of port-channels carry `lacp_active_members` and `lacp_members`.

### Remote pollers
Agents at remote sites that run the SNMP and ping poll of the hosts assigned to them and send the results to central (see [remote-pollers.md](remote-pollers.md)). Managing pollers is admin only; reading an assignment needs the `inventory` feature and follows the group / host object scope, changing one is admin only. Audited (`monitoring` / `remote_poller.created`, `.updated`, `.enabled`, `.disabled`, `.token_rotated`, `.deleted`, `.assignment`).

| Method | Path | Description |
|--------|------|-------------|
| GET    | `/api/admin/remote-pollers` | `{"pollers": [...], "offline_after_seconds", "allow_http"}`. Each poller: `id`, `name`, `description`, `enabled`, `state` (`online`, `offline`, `disabled`, `never`: not checked in yet), `token_prefix`, `created_by`, `created_at`, `token_rotated_at`, `last_seen_at`, `agent_version`, `last_address`, `last_counts` (the agent's counts and central's `central_accepted`, `central_rejected`, `central_invalid`, `central_superseded`, `central_stale`, ...), `last_error`, `host_count`, `failover_policy` (`central`, `poller`, `none`), `backup_poller_id`, `failover` (while the poller is failed: `{to: "central" or "poller", poller_id, poller_name}` where its hosts are polled, else `null`). Never the token or its hash |
| POST   | `/api/admin/remote-pollers` | `{name (1 to 100, unique ignoring case), description (up to 500), failover_policy ("central" (default), "poller", "none"), backup_poller_id}`. `201` with `{"poller", "token"}`; the token is in this answer only. `409` for a name in use; `400` for `poller` without a backup or with an unknown one |
| PUT    | `/api/admin/remote-pollers/{id}` | Any of `name`, `description`, `enabled`, `failover_policy` with `backup_poller_id` (a backup id alone means `poller`). A disabled poller is refused at once and its hosts are polled centrally. `400` for a backup that is the poller itself or unknown. `{"poller"}` |
| POST   | `/api/admin/remote-pollers/{id}/token` | A new token; the old one stops working at once. `{"poller", "token"}` |
| DELETE | `/api/admin/remote-pollers/{id}` | Deletes the poller and its assignments. `{"deleted": id}` |
| GET    | `/api/remote-pollers` | `inventory`. `[{id, name, enabled}]`: the pollers a group or host can be assigned to |
| GET    | `/api/inventory/{group_id}/poller` | `{group_id, poller_id}` (`null`: central) |
| PUT    | `/api/inventory/{group_id}/poller` | Admin. `{"poller_id": id or null}`; `400` for an unknown poller |
| GET    | `/api/hosts/{host_id}/poller` | `{host_id, mode, poller_id, group_poller_id, effective_poller_id, failover_from_poller_id}`: `mode` is `inherit` (the group's), `central` or `poller`; `effective_poller_id` the enabled poller that polls it now, after failover (`null`: central); `failover_from_poller_id` its failed poller while it is failed over |
| PUT    | `/api/hosts/{host_id}/poller` | Admin. `{"mode": "inherit" or "central" or "poller", "poller_id"}`; `400` for `poller` without an id or an unknown poller |

`GET /api/monitoring/polls` rows carry `poller` (`{id, name, state, last_seen_at, failover}` of the assigned poller, `null` when polled centrally; `failover` as in the admin list while it is failed over). A manual poll (`POST /api/monitoring/poll-now`, `/api/admin/monitoring/run-now`) answers `remote` (hosts left to remote pollers) and `remote_message`; the stream sends a `{"type": "remote", "hosts", "message"}` event.

**Poller API, version 1** (`/api/poller/v1`, `Authorization: Bearer plx_poller_...`, a poller token only: no session, no server API token; HTTPS only, `403 https_required` over plain HTTP unless `PLEXUS_POLLER_ALLOW_HTTP` is set on central; `401 invalid_token` with `WWW-Authenticate: Bearer` for a wrong, rotated, disabled or deleted poller's token; rate limited per address with the webhook receivers; the agent sends its version in `X-Plexus-Poller-Version`). Every request is a check-in and resolves the poller's `poller_offline` alert.

| Method | Path | Description |
|--------|------|-------------|
| GET    | `/api/poller/v1/work` | `{"protocol": 1, "poller": {id, name}, "settings": {...}, "oid_maps": {device_type: {...}}, "hosts": [...], "poll_now": [host ids], "server_time"}`. `settings`: `enabled`, `interval_seconds`, `min_interval_seconds`, `poll_concurrency`, `per_host_timeout_seconds`, `icmp_enabled`, `icmp_count`, `icmp_timeout_seconds`, `icmp_privileged`, `icmp_down_detection`, `collect_vpn`, `stp_health_enabled`, `lacp_health_enabled`, `stp_max_vlans`. Each host: `id`, `hostname`, `ip_address`, `device_type`, `fdm_api_enabled`, `poll_interval_seconds` (its effective interval), `snmp` (`enabled`, `version`, `community`, `port`, `timeout_seconds`, `retries`, `v3`; secret references resolved). Only the poller's own hosts, none while monitoring is off; never an SSH credential. `poll_now` is handed out once. `Cache-Control: no-store` |
| POST   | `/api/poller/v1/results` | `application/json`, at most 8 MB and 200 results: `{"agent": {"counts": {...}, "errors": [...]}, "results": [{"host_id", "polled_at" (epoch seconds), "result": {...}}]}`; `result` is the poll result shape (`cpu_percent`, `memory_*`, `uptime_seconds`, `if_*`, `if_details`, `vpn_*`, `poll_status`, `poll_error`, `response_time_ms`, `packet_loss_pct`, `icmp_alive`, `icmp_rtt_ms` and the health check states). Answers `{accepted, rejected (not the poller's host), invalid, superseded (an older result of a host in the same request), stale, dropped_keys, alerts_created}`. `413` over the limits, `415` for another type, `400` for a body that is not an object with a `results` list. An empty `results` is the heartbeat |

### Linux package CVE feeds
The vendor security feeds behind the CVE check of Linux server agents and the Ubuntu host collector: Plexus downloads them and matches each host's reported package inventory (see [os-cve-feeds.md](os-cve-feeds.md)). Admin only; writes are audited (`monitoring` / `os_cve_feeds.settings`, `os_cve_feeds.sync`).

| Method | Path | Description |
|--------|------|-------------|
| GET    | `/api/admin/os-cve-feeds` | `{"enabled", "running", "refresh_hours", "max_age_hours", "sandbox", "feeds": [...]}`. `sandbox`: what the feed parser's confinement enforces on this host, `level` (`network`: files and network confined, `files`: files confined, `limits`: resource limits only, `none`: Windows), `abi` (the kernel's Landlock ABI version, 0 without Landlock), `label`. Each feed: `feed` (`ubuntu:jammy`, `ubuntu:noble`, `ubuntu:resolute`, `debian:bookworm`, `debian:trixie`, `arch`), `label`, `url`, `wanted` (a host of it reported in the last 14 days), `wanted_at`, `fetched_at` (when the stored data was downloaded), `attempted_at`, `state` (`pending`, `ok`, `error`), `error` (a short message of Plexus's own, never the remote's text), `stale` (stored data older than `max_age_hours`: hosts get `error`), `definitions`, `tests`, `rejected` (feed records dropped or made undecided by the checks). `Cache-Control: no-store` |
| PUT    | `/api/admin/os-cve-feeds/settings` | `{"enabled": bool}` turns every feed download on or off (off: the CVE check answers `disabled`). Returns the status as `GET` |
| POST   | `/api/admin/os-cve-feeds/sync` | Downloads every wanted feed now, in the background. `202 {"started": true}`; `409` while downloads are off or a sync is running |

### Path tests
A traceroute from the Plexus server to a target, on a schedule, every run stored with its hops. Reads need the `monitoring` feature; changes and runs are admin only and audited (`monitoring` / `path_test.*`). A test with an inventory host follows that host's object scope; one with no host is for unrestricted callers only (`404` otherwise). See [path-tests.md](path-tests.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/path-tests` | `{"path_tests": [...], "supported", "unsupported_reason"}`, sorted by name. Each test has `id`, `name`, `target`, `host_id`, `hostname`, `protocol` (`icmp`, `udp`), `port`, `max_hops`, `interval_seconds`, `enabled`, `alert_on_change`, `latency_warn_ms`, `failures_to_alert`, `status` (`reached`, `unreached`, `error`, `unknown`), `status_since`, `last_run_at`, `last_rtt_ms`, `last_hop_count`, `last_error`, `last_changed_at`, `hops` (of the newest run: `ttl`, `address`, `host_id`, `hostname`, `rtt_ms`, `loss_pct`), `created_by`, `created_at`, `updated_at` (UTC). `supported` is false when the server cannot run a traceroute (not Linux) |
| POST   | `/api/monitoring/path-tests` | Admin. Create from `name` (1 to 120, unique ignoring case), `target` (host name or IP address, 1 to 255; must pass the outbound address check), `host_id`, `protocol`, `port` (`udp` only, 1 to 65535, default 33434), `max_hops` (1 to 64, default 30), `interval_seconds` (300 to 86400, default 900), `enabled`, `alert_on_change`, `latency_warn_ms` (null or above 0), `failures_to_alert` (1 to 10, default 2). `201` with the test; `400` for an invalid field, a refused target or an unknown host; `409` for a name in use; at most 200 tests |
| PUT    | `/api/monitoring/path-tests/{id}` | Admin. Any of the writable fields; a new target, protocol, port or host starts the stored path again and resolves the test's alerts. Returns the test |
| DELETE | `/api/monitoring/path-tests/{id}` | Admin. Deletes the test and its runs, resolves its alerts |
| POST   | `/api/monitoring/path-tests/{id}/run` | Admin. Runs the test now (stored, alerts evaluated) and returns the test; `409` for a disabled test |
| GET    | `/api/monitoring/path-tests/{id}/runs` | `hours` (1 to 720, default 24), `changes_only` (default false). `{"path_test_id", "hours", "runs"}`: newest first, at most 500, each `id`, `started_at`, `status`, `hop_count`, `rtt_ms`, `changed` (the run confirmed a new path), `path_hash`, `hops` |

### DHCP pools
The utilization of the DHCP pools of Cisco IOS / IOS XE hosts (read by the poll), Meraki appliances and IPAM DHCP servers (Kea, Windows, Infoblox, OPNsense ranges). Reads only, with the `monitoring` feature. A pool on an inventory host follows that host's object scope; one with no host is for unrestricted callers only (`404` otherwise). See [monitoring.md](monitoring.md#dhcp-pool-utilization). `GET` / `PUT /api/admin/monitoring` carry the settings: `collect_dhcp_pools` (default `true`), `dhcp_pool_warning_pct` (80, 1 to the critical level), `dhcp_pool_critical_pct` (95, 2 to 100), `dhcp_pool_min_free` (5, 0 to 1000; 0 off), `dhcp_pool_min_size` (8, 1 to 1024) and `dhcp_pool_hysteresis_pct` (5, 0 to 20).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/dhcp-pools` | `host_id` (one host's pools), `level` (`ok`, `warning`, `critical`; `400` otherwise). `{"pools": [...], "thresholds": {...}}`, most used first. Each pool has `id`, `source` (`cisco_ios`, `meraki`, `opnsense`, `kea`, `windows`, `infoblox`), `source_label`, `host_id`, `hostname`, `dhcp_server_id`, `device_name`, `site`, `pool_name`, `subnet`, `address_range`, `vlan`, `size`, `used`, `free`, `utilization_pct`, `level`, `level_since`, `first_seen_at`, `last_seen_at` (UTC). `thresholds`: `enabled`, `warning_pct`, `critical_pct`, `min_free`, `min_size`, `hysteresis_pct` |
| GET    | `/api/monitoring/dhcp-pools/{id}/history` | `hours` (1 to 8760, default 168; `400` outside). `{"pool", "hours", "samples"}`: oldest first, at most 5000, each `at`, `size`, `used`, `utilization_pct` |

### Wireless access points
The access points of Cisco and Aruba wireless controllers read by the poll over SNMP and of Meraki organizations. Reads need the `monitoring` feature; forgetting an AP needs `monitoring.write` and is audited (`monitoring` / `wireless_ap.forgotten`). A controller's APs follow the controller host's object scope; the APs of a Meraki organization are for unrestricted callers only (`404` otherwise). See [monitoring.md](monitoring.md#wireless-access-points). `GET` / `PUT /api/admin/monitoring` carry the settings: `wireless_health_enabled` (default `true`), `wireless_interval_seconds` (900, 60 to 86400), `wireless_util_threshold` (80, 1 to 100), `wireless_util_consecutive` (3, 1 to 20), `wireless_clients_threshold` (0 off, to 1000) and `wireless_down_summary_min` (5, 2 to 1000).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/wireless` | `{"controllers": [...], "access_points": [...], "settings": {...}}`. A controller has `key` (`host:<id>` or `meraki:<source id>`), `source` (`snmp`, `meraki`), `host_id`, `org_ref`, `name`, `vendor` (`cisco`, `aruba`, `meraki`), `result`, `message`, `read_at`, `aps_total`, `aps_joined`, `aps_down`, `clients`, `max_utilization`. An AP has `id`, `source`, `vendor`, `host_id`, `org_ref`, `controller`, `name`, `mac`, `model`, `serial`, `location`, `network`, `state` (`up`, `down`, `disabled`, `joining`, `unknown`), `raw_status`, `missing`, `clients`, `radios` (each `slot`, `band`, `channel`, `utilization`, `clients`), `max_utilization`, `joined_seconds`, `alerting` (`down`, `util`, `clients`), `first_seen`, `last_seen`, `state_since` (UTC). `settings`: `enabled`, `interval_seconds`, `util_threshold`, `util_consecutive`, `clients_threshold`, `down_summary_min` |
| GET    | `/api/monitoring/wireless/hosts/{host_id}/access-points` | The APs of one controller host: `{"host_id", "controller", "access_points", "util_threshold"}` |
| GET    | `/api/monitoring/wireless/access-points/{id}/history` | `hours` (1 to 2160, default 24), `days` (1 to 365, default 30). `{"access_point", "hours", "days", "samples", "uptime_pct", "down_seconds", "outages"}`: samples oldest first, at most 5000, each `sampled_at`, `clients`, `radios`; uptime and outages (`started_at`, `ended_at`) over `days` from the AP's state changes |
| DELETE | `/api/monitoring/wireless/access-points/{id}` | `monitoring.write`. Forgets the AP (its samples and state changes go with it) and resolves its alerts; a controller that lists it again brings it back |

### Synthetic probes
Scheduled HTTP, TCP, DNS and ICMP checks from the Plexus server. Reads need the `monitoring` feature; changes, tests and runs are admin only and audited (`monitoring` / `probe.*`). A probe with an inventory host follows that host's object scope; one with no host is for unrestricted callers only (`404` otherwise). Every target (and DNS server) must pass the outbound address check. See [service-monitoring.md](service-monitoring.md#synthetic-probes).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/probes` | `{"probes": [...]}`, sorted by name. Each probe has `id`, `name`, `probe_type` (`http`, `tcp`, `dns`, `icmp`, `app`), `target`, `port`, `host_id`, `hostname`, `enabled`, `interval_seconds`, `timeout_seconds`, `failures_to_alert`, `severity`, `latency_warn_ms`, `options`, `status` (`up`, `down`, `unknown`), `status_since`, `last_checked_at`, `last_latency_ms`, `last_packet_loss_pct` (ICMP only), `last_detail`, `consecutive_failures`, `cert_expires_at`, `has_credential` (an `app` probe's token or API key is stored; never the value), `app` (an `app` probe: what the application reported at the last check that read it, `version`, `update_available`, `components` with `installed` / `latest`, `facts`, `warnings`, `checked_at`; else null), `created_by`, `created_at`, `updated_at` (UTC) |
| POST   | `/api/monitoring/probes` | Admin. Create from `name` (1 to 120, unique ignoring case), `probe_type`, `target`, `port` (`tcp` only), `host_id`, `enabled`, `interval_seconds` (30 to 86400, default 60), `timeout_seconds` (1 to 30, default 5), `failures_to_alert` (1 to 10, default 2), `severity` (`critical`, `warning`), `latency_warn_ms` (null or above 0), `options` (per type; an unknown key is `400`), `credential` (`app` only, write-only: the application's token or API key, stored encrypted; required for Home Assistant). `201` with the probe; `400` for an invalid field, a refused target or an unknown host; `409` for a name in use; at most 500 probes |
| PUT    | `/api/monitoring/probes/{id}` | Admin. Any of the writable fields; a new type, target, port, options, host or credential, or disabling it, starts its state over and resolves its alerts. `credential` left out keeps the stored one, `""` clears it; a new address, application or TLS verification turned off needs it sent again (`400`). Returns the probe |
| DELETE | `/api/monitoring/probes/{id}` | Admin. Deletes the probe and its checks, resolves its alerts |
| POST   | `/api/monitoring/probes/{id}/run` | Admin. Checks now (stored, alerts evaluated) and returns the probe; `409` for a disabled probe |
| POST   | `/api/monitoring/probes/test` | Admin. Checks the probe in the body once (the writable fields; `name` optional) and returns `status`, `latency_ms`, `packet_loss_pct`, `detail`, `cert_expires_at` (and `app` for an `app` probe); `probe_id` (optional) lets an `app` probe use that probe's stored credential under the same reuse rule; nothing is stored |
| GET    | `/api/monitoring/probes/{id}/results` | `hours` (1 to 720, default 24). `{"probe_id", "hours", "results", "summary"}`: the checks oldest first (at most the newest 2000; `checked_at`, `status`, `latency_ms`, `packet_loss_pct`, `detail`) and the summary of the whole period (`checks`, `up_checks`, `uptime_pct`, `latency_avg_ms`, `latency_max_ms`, `packet_loss_avg_pct`) |

### Services
A named set of inventory hosts, interfaces and probes with a status, an availability history and an SLA. Reads need the `monitoring` feature; create, change and delete need `monitoring.write` and are audited (`monitoring` / `service.*`); evaluating every service now is admin only. A caller limited to selected inventory groups reads a service only when every member is readable to it and changes it only when every member, old and new, is writable (`404` outside the read scope, `403` read only). See [service-monitoring.md](service-monitoring.md#services).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/services` | `days` (1 to 365, default 30). `{"services": [...]}`, sorted by name. Each has `id`, `name`, `description`, `enabled`, `status` (`up`, `degraded`, `down`, `unknown`), `status_since`, `members` (`id`, `member_type` `host` / `interface` / `probe`, `host_id`, `hostname`, `if_name`, `probe_id`, `probe_name`, `group_name`, `state` `up` / `down` / `unknown`, `detail`), `sla` (`uptime_target_pct`, `uptime_warning_pct`, `latency_target_ms`, `latency_warning_ms`, `window_days`), `sla_status` (`uptime` and `latency`, each `status` `met` / `warn` / `breach` / `no_data` and `value`), `availability` (`days`, `uptime_pct`, `latency_avg_ms`, `packet_loss_avg_pct`, `down_seconds`, `degraded_seconds`, `unknown_seconds`), `created_by`, `created_at`, `updated_at` |
| GET    | `/api/monitoring/services/{id}` | `days` as above. One service plus `history` (status periods newest first, at most 200: `status`, `started_at`, `ended_at`, null for the open one) and `daily` (one `{"day", "uptime_pct"}` per UTC day of the window, oldest first) |
| POST   | `/api/monitoring/services` | `monitoring.write`. Create from `name` (1 to 120, unique ignoring case), `description` (up to 500), `enabled`, `sla`, `members` (at most 200 of `member_type`, `host_id`, `if_name`, `probe_id`, `group_name` up to 60). `201` with the service; `400` for an invalid field or an unknown host or probe; `409` for a name in use; at most 200 services |
| PUT    | `/api/monitoring/services/{id}` | `monitoring.write`. Any of the writable fields; `members` replaces every member. Returns the service |
| DELETE | `/api/monitoring/services/{id}` | `monitoring.write`. Deletes the service and its history |
| POST   | `/api/monitoring/services/evaluate` | Admin. Evaluates the status and SLA of every service now: `{"services": n, "evaluated_at"}` |

### Certificate inventory
The TLS certificates of inventory hosts (read by a scheduled TLS handshake on the configured ports), manual entries, and the OPNsense certificates the topology availability tracker follows (read only). Reads need the `monitoring` feature; check now and manual entries need `monitoring.write` and are audited (`monitoring` / `certificate.*`); settings and overrides are admin only. A certificate follows its inventory host's object scope; one with no host is for unrestricted callers only (`404` otherwise). See [certificate-monitoring.md](certificate-monitoring.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/certificates` | `host_id` (optional: one host's). `{"certificates": [...], "warning_days", "critical_days", "enabled"}`, fewest days left first (no end date last). Each has `key` (`scan:<id>`, `manual:<id>`, `opnsense:<source>:<entity>`), `id` (null for OPNsense), `source` (`scan`, `manual`, `opnsense`), `host_id`, `hostname`, `ip_address`, `port`, `name`, `location`, `notes`, `status` (`ok`, `missing`: no longer served, `manual`, `tracked`), `detail`, `subject`, `common_name`, `issuer`, `issuer_common_name`, `sans` (`DNS:` / `IP:` entries), `serial` (hex), `signature_algorithm`, `signature_hash`, `key_type`, `key_bits`, `not_before`, `not_after`, `days_left`, `tier` (`valid`, `expiring`, `critical`, `expired`, `unknown`), `fingerprint_sha256`, `trusted` (null when not checked), `self_signed`, `name_matches`, `weak` (findings), `covered_by` (`probe '<name>'` or `OPNsense` when that already alerts on the expiry), `first_seen_at`, `last_seen_at`, `last_checked_at`, `changed_at`, `created_by`, `read_only` |
| GET    | `/api/monitoring/certificates/{id}` | One certificate plus `chain` (the certificates the device sent, leaf first: `subject`, `issuer`, `not_after`, `fingerprint_sha256`, `key_type`, `key_bits`, `signature_algorithm`, `self_signed`, `is_ca`), `changes` (replacements newest first, at most 10: `changed_at`, `old_fingerprint`, `new_fingerprint`, `old_not_after`, `new_not_after`, `old_issuer`, `new_issuer`) and `schedule` (`next_scan_at`, `last_scan_at`, `last_result`; null without a host) |
| POST   | `/api/monitoring/certificates/hosts/{host_id}/check` | `monitoring.write`, the host readable. Checks the host now: `{"host_id", "skipped", "ports": [{"port", "status" (`ok`, `missing`, `none`), "detail"}]}`; `skipped` says why a host was not contacted (opted out, address awaiting confirmation, refused by the outbound address check) |
| POST   | `/api/monitoring/certificates` | `monitoring.write`. A manual entry from `name` (1 to 120), `not_after` (ISO date or time), `host_id` (optional, must be writable), `location`, `common_name`, `issuer` (up to 500), `notes` (up to 2000). Every field but `notes` is one line (no line break or other control character). `201` with the entry; `400` for an invalid or unknown field or host |
| PUT    | `/api/monitoring/certificates/{id}` | `monitoring.write`. Replaces a manual entry's fields; `409` for a checked certificate |
| DELETE | `/api/monitoring/certificates/{id}` | `monitoring.write`. Deletes an entry and resolves its alerts (a checked certificate comes back at its host's next check) |
| GET    | `/api/admin/monitoring/certificates/settings` | Admin. `enabled`, `interval_hours`, `concurrency`, `timeout_seconds`, `ports`, `warning_days`, `critical_days`, `weak_alerts`, `change_alerts` |
| PUT    | `/api/admin/monitoring/certificates/settings` | Admin. Any of those (unknown keys `400`; `ports` 1 to 65535, at most 16; `interval_hours` 1 to 168; `concurrency` 1 to 32; `timeout_seconds` 1 to 30; `warning_days` 1 to 365; `critical_days` 0 to 364 and below `warning_days`). Returns the settings |
| GET    | `/api/admin/monitoring/certificates/overrides` | Admin. `{"overrides": [{"scope" (`host`, `group`), "host_id", "group_id", "name", "enabled" (true, false: opted out, null: inherited), "ports", "updated_by", "updated_at"}]}` |
| PUT    | `/api/admin/monitoring/certificates/overrides/{scope}/{id}` | Admin. `scope` `host` or `group`; body `enabled`, `ports` (extra ports, at most 16). `enabled` null with no ports removes the override. Returns the overrides; `404` for an unknown scope, host or group |

### Meraki alerts
Near-real-time Meraki alerts from the assurance-alert poll and the webhook receiver. See [meraki-alerts.md](meraki-alerts.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/meraki-alerts` | `monitoring` feature. The alerts, open first then worst and newest; `include_resolved` (default false), `org_ref` (one source), `q` (up to 200 characters: case-insensitive text in the title, message, device name or serial, network, organization name, alert type or category), `severity` (`critical`, `warning`, `info`; anything else is `422`), `limit` (1 to 5000, default 500). Returns `{"alerts": [...], "total": n, "sources": [...]}`: `total` counts the alerts matching every filter past `limit`; `sources` lists every organization with alerts under the same status and object scope, whatever `org_ref`, `q` and `severity` say (`org_ref`, `org_name`, `count`), by name. Each row has `alert_key`, organization, network and device, `alert_type`, `condition`, `title`, `message`, `severity` (`critical`, `warning`, `info`), `status` (`open`, `resolved`), `started_at`, `resolved_at`, `last_seen` (UTC), `seen_via` (`poll`, `webhook`) and `alert_via` (how Plexus alerted: `monitoring`, `notification`, `topology`, `muted`, or empty) and `muted` (its device or network is muted) |
| GET    | `/api/monitoring/meraki-alerts/settings` | Admin. `config` (`poll_enabled`, `interval_seconds`, `webhook_enabled`, `webhook_secret_configured`, `excluded_sources`, `webhook_open_ttl_hours`), `webhook_active`, `webhook_path`, the interval bounds, `status` (last poll, last webhook, last test webhook, accepted / rejected / unknown-organization counts) and `sources` (each Meraki source with its last poll, last success and last error). The secret is never returned |
| PUT    | `/api/monitoring/meraki-alerts/settings` | Admin, audited. Any of `poll_enabled`, `interval_seconds` (30 to 3600), `webhook_enabled`, `webhook_secret` (16 to 256 printable characters; sets or rotates the secret and turns the receiver on unless `webhook_enabled` is false), `clear_webhook_secret`, `excluded_sources` (source ids not polled; their webhooks are still accepted), `webhook_open_ttl_hours`. Returns the same body as GET |
| POST   | `/api/monitoring/meraki-alerts/poll` | Admin, audited. Poll every enabled Meraki source now, ignoring back-off and the poll switch; returns per-source results |
| POST   | `/api/webhooks/meraki` | Meraki's webhook receiver (no session, no CSRF). JSON only, at most 256 KiB; `sharedSecret` in the body must match. `200 {"ok": true}` when accepted (the alert work runs after the response), `401` on a wrong or missing secret, `404` while the receiver is off, `400` / `413` / `415` on a malformed, oversized or non-JSON body, `429` when the source IP passes its rate limit |

### Vendor alert feeds
Near-real-time alerts read from a vendor's API feed, in one vendor-neutral store; the Cato events feed (`{provider}` `cato`) is the first. See [cato-alerts.md](cato-alerts.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/vendor-alerts` | `monitoring` feature. The alerts, open first then worst and newest; `provider` (`cato`, `aws`, `azure`), `include_resolved` (default false), `org_ref` (one source), `q` (up to 200 characters: case-insensitive text in the title, message, entity name or id, site, source name, event type or sub-type), `severity` (`critical`, `warning`, `info`; anything else is `422`), `limit` (1 to 5000, default 500). Returns `{"alerts": [...], "total": n, "sources": [...]}`: `total` counts the alerts matching every filter past `limit`; `sources` lists every source with alerts under the same provider, status and object scope, whatever `org_ref`, `q` and `severity` say (`provider`, `org_ref`, `org_name`, `count`), by name. Each row has `provider`, `alert_key`, `org_ref`, `org_name`, the entity (`entity_type`, `entity_id`, `entity_name`, `site`, `serial`), `condition`, `event_type`, `event_sub_type`, `title`, `message`, `severity` (`critical`, `warning`, `info`), `status` (`open`, `resolved`), `auto_expire`, `started_at`, `resolved_at`, `last_seen` (UTC), `occurrences`, `alert_via` (`monitoring`, `notification`, `topology`, `muted`, or empty), `host_id` and `muted` (its entity or site is muted). Object scope: a scoped caller sees only the alerts raised on hosts it may read |
| GET    | `/api/monitoring/vendor-alerts/{provider}/settings` | Admin. `provider`, `label`, `description`, `current_state` (`true` for AWS and Azure: an alert closes when a complete read no longer reports it), `parts` (`key`, `label`, `enabled`: the parts that can be switched off, AWS `cloudwatch`, `health`, `ec2_status` and Azure `monitor_alerts`, `resource_health`; empty for Cato), `config` (`poll_enabled`, `interval_seconds`, `excluded_sources`, `open_ttl_hours`, `security_events`, and `disabled_parts` for a feed with parts), the interval bounds, `status` (last poll, whether it succeeded, how many sources failed) and `sources` (each source with `last_poll_at`, `last_ok_at`, `last_error`, `feed_status`: `ok`, `positioned`, `partial` (read, with a part refused or a region failed: `last_error` says which; not backed off), `refused`, `no_access`, `rate_limited`, `unreachable`, `error` or empty; `cursor_set`, `last_event_at`, `events_read`, `next_poll_at`). `404` for an unknown provider |
| PUT    | `/api/monitoring/vendor-alerts/{provider}/settings` | Admin, audited. Any of `poll_enabled`, `interval_seconds` (30 to 3600), `excluded_sources` (source ids not read), `open_ttl_hours` (1 to 720: a one-shot alert closes after this long), `security_events` (store the feed's IPS events as security events), `disabled_parts` (the part keys switched off; unknown keys are dropped; a part switched off resolves its open alerts at the next poll). Returns the same body as GET |
| POST   | `/api/monitoring/vendor-alerts/{provider}/poll` | Admin, audited. Read every source of the feed now, ignoring back-off and the poll switch (a source another app worker is reading is skipped); returns per-source results |

### Public base URL
The address people open Plexus at, which alert messages build their links on (today the AP planner's `ap_needs_location` alert); never taken from a request's headers. See [alert-notification-channels.md](alert-notification-channels.md#public-base-url).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/admin/public-url` | Admin. `{"base_url"}`: `scheme://host[:port]`, `""` when unset |
| PUT    | `/api/admin/public-url` | Admin, audited (`system` / `public_url.update`). `{"base_url"}`: an `http` or `https` address with a host name or IP address and an optional port; no user name or password, path, query, fragment, spaces or control characters; at most 255 characters. A trailing `/` is dropped and the scheme and host are lower-cased; `""` clears it. Returns the stored `{"base_url"}`; `400` with the reason when refused |

### Security events
The security events integrations read from a device, today the intrusion detection (Suricata) alerts of OPNsense firewalls. Stored and alerted on the server; see [opnsense-topology.md](opnsense-topology.md#ids-alerts) and [monitoring.md](monitoring.md#security).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/security-events` | `monitoring` feature, read only. The events of the last `hours` (1 to 8760, default 24), newest first: `severity` (`critical`, `warning`, `info`, `unknown`), `action` (`blocked`, `allowed`), `q` (up to 200 characters: signature, signature id, category, source or destination address), `host_id` (one inventory host; `404` when unknown or outside the caller's scope), `org_ref` (one source), `provider` and `kind` (`ids_alert`), `limit` (1 to 500, default 100), `offset` (0 to 100000). Answers `events` (each with `id`, `provider`, `org_ref`, `source_name`, `host_id`, `hostname`, `kind`, `occurred_at` and `received_at` (UTC), `severity`, `priority`, `signature_id`, `signature`, `category`, `action`, `protocol`, `src_ip`, `src_port`, `dest_ip`, `dest_port`, `interface`, `flow_id`, `app_proto`), `total` (all matching), `counts` (per severity and `blocked`), `since`, `hours`, `limit`, `offset`. A scoped caller sees the events of the hosts it may read only; an event of a device that is no inventory host is left out for it. Invalid parameters answer `422` |

### SNMP trap rules
The built-in and custom SNMP trap alert rules. Reads need the `monitoring` feature, every POST, PUT, PATCH and DELETE `monitoring.write`; writes are audited (`trap_rule.*`). A caller limited to selected inventory groups reads the rules and cannot change them. See [snmp-traps.md](snmp-traps.md#custom-rules).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/trap-rules` | The built-in rules, then the custom ones: `id` (null for a built-in), `key`, `source` (`trap`), `metric` (`trap_<key>`, `trap_custom_<id>`), `name`, `description`, `builtin`, `enabled`, `severity`, `match_type` (`builtin`, `trap`), `pattern` / `clear_pattern` (a custom rule's raising and clearing traps), `tags` / `clear_tags` (a built-in rule's trap names), `families`, `threshold_count`, `threshold_window_seconds`, `auto_resolve_minutes`, `created_by`, `created_at`, `updated_at`; a custom rule also `trap_match` (`conditions`, `clear_conditions`: each `object`, `op` (`equals`, `contains`, `regex`), `value`; `instance`: `object`, `part` (`value`, `index`)) |
| POST   | `/api/monitoring/trap-rules` | Create a custom rule: `name`, `pattern` (comma separated trap OIDs, `<OID>.*` prefixes or registry names), optional `clear_pattern`, `severity` (`info`, `warning`, `critical`), `enabled`, `threshold_count` (1 to 1000), `threshold_window_seconds` (1 to 86400), `auto_resolve_minutes` (0 to 10080), `trap_match` (at most 10 conditions per side; clearing conditions need a clearing trap). `201` with the rule; `400` with the reason when invalid |
| PUT    | `/api/monitoring/trap-rules/{id}` | Update a custom rule (fields left out keep their value). Disabling it resolves its open alerts. `404` for an unknown id or a syslog rule's id |
| DELETE | `/api/monitoring/trap-rules/{id}` | Delete a custom rule and resolve its open alerts: `{ok, alerts_resolved}` |
| PATCH  | `/api/monitoring/trap-rules/builtin/{key}` | `enabled`, `severity` of a built-in rule |
| POST   | `/api/monitoring/trap-rules/test` | `event_id` (a stored SNMPv1 / v2c trap of a host the caller can read; `400` when it cannot be decoded again, `404` when absent) or `trap_oid` with `varbinds` (`[[oid, value], ...]`, at most 64), and optionally `rule` (an unsaved custom rule). Answers `name`, `trap_oid`, `message`, `varbinds` (each `oid`, `name`, `index`, `value`, `label`), `matches` (each rule that raises or clears: `key`, `name`, `builtin`, `enabled`, `action`, `instance`), `draft`, `config_change`, `repoll`, and for a `clogMessageGenerated` trap `syslog_line` and `syslog` (what the syslog rules do with it, as `/api/monitoring/syslog-rules/test` answers) |

### Custom OID profiles
Extra SNMP objects the monitoring poll reads from the hosts a profile applies to, stored as the metrics `custom_<metric_name>` (also usable as an alert rule `metric`). Reads need the `monitoring` feature; creating, changing and deleting a profile is admin only and audited (`monitoring` / `oid_profile.*`). See [monitoring.md](monitoring.md#custom-oid-profiles).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/oid-profiles` | `{profiles: [...]}`, optionally only one `vendor`: each `id`, `name`, `vendor`, `device_type`, `description`, `oids_json`, `created_by`, `created_at`, `updated_at` (and the unused `is_default`) |
| GET    | `/api/oid-profiles/{id}` | One profile; `404` when absent |
| POST   | `/api/oid-profiles` | Admin. `name`, optional `vendor`, `device_type`, `description`, `oids_json` (a JSON list of at most 50 `{oid, metric_name, label, type}`: `oid` dotted numeric, `metric_name` matching `^[a-z][a-z0-9_]{0,47}$` and unique in the profile, `label` up to 100 characters, `type` `gauge` or `counter`). `201` with the profile, `oids_json` stored as validated; `400` with the reason when invalid |
| PUT    | `/api/oid-profiles/{id}` | Admin. The same fields, each optional (left out keeps its value); `400` as for POST, `404` when absent |
| DELETE | `/api/oid-profiles/{id}` | Admin. `{status: "deleted"}`; `404` when absent |

### Critical interfaces and per-interface rules
Interfaces an operator flags as critical, and alert rules on per-interface metrics. See [monitoring.md](monitoring.md#critical-interfaces-and-per-interface-rules).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/hosts/{host_id}/critical-interfaces` | `monitoring` feature and read access to the host. `{"host_id": 7, "auto_links": false, "interfaces": [{"if_name": "Te1/1/1", "source": "manual"}, {"if_name": "Gi1/0/48", "source": "link"}]}`: `source` `manual` for a flagged interface, `link` for one critical only through a neighbor link (`critical_links_auto` on); sorted by name. `auto_links` is that setting. `404` for an unknown host or one outside the caller's scope |
| PUT    | `/api/monitoring/hosts/{host_id}/critical-interfaces` | `monitoring.write` and write access to the host. Body `{"if_names": ["Te1/1/1", "Po1"]}` replaces the flagged set: names of 1 to 128 characters after trimming, at most 500, duplicates dropped; anything else is `400`. Answers as the `GET`. Audited (`monitoring` / `critical_interfaces.updated`, the host id and the count) |

### Topology status overlay
The per-host and per-link state behind the topology map's **Status Overlay**, in one request. See [meraki-topology.md](meraki-topology.md#status-overlay).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/topology/overlay/status` | `topology` feature, object scope (a scoped caller gets its hosts and the links between them, no `entities`). `latest_audit_run_id` and `hosts`: every host with a finding or monitoring state to show, each `{host_id, drift_open, audit_worst, audit_counts, errors_open, errors_worst, monitoring}`. `monitoring`: `reachability` (`up`: not reported down; `down`: a root cause; `unreachable`: behind a down host), `down_since`, `unreachable_behind` (names of the root causes in the caller's groups), `alerts_open` / `alerts_open_worst` (unacknowledged alerts and their worst severity), `alerts_acked` / `alerts_acked_worst` (acknowledged, condition not cleared yet), `suppressed` (a suppression covers every metric), `suppressed_metrics` (the metrics one covers otherwise), `maintenance` (names of the maintenance windows in effect for the host's group; they gate changes and do not mute alerts). `links`: each discovered link (`link_id`, the edge id on the map) with an end down, critical or alerting: `{link_id, down, down_interfaces, critical, critical_interfaces, alerts_open, alerts_open_worst, alerts_acked, alerts_acked_worst}`, read from the newest poll's interface table, the critical interfaces and the open `interface_critical_down` / per-interface rule alerts of its inventory ends. `entities`: the integration devices down or degraded, `{provider, org_ref, entity_id, name, state, alerts_open, muted}` (`alerts_open` 1 while the state alert is open) |

`GET /api/monitoring/alerts` takes `host_id` (the alerts of one host); the Alerts tab reads it from `?host=<id>`. `source` (`meraki`, `cato`, `aws`, `azure`, `topology`) keeps the alerts that integration raised: their metric starts with it and a space.

### Monitoring alerts
One alert in full, and acknowledging every alert a filter matches. See [monitoring.md](monitoring.md#alerts).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/alerts/{alert_id}` | `monitoring` feature and read access to the alert's host. `{"alert": {...}, "host": {...}, "rule": {...}}`. `alert`: the stored row as the alert list gives it (`alert_type`, `metric`, `severity`, `original_severity`, `message`, `value`, `threshold`, `dedup_key`, `acknowledged`, `acknowledged_by`, `acknowledged_at`, `occurrence_count`, `created_at`, `last_seen_at`, `cleared_at`, `still_active`, `escalated`, `escalated_at`, `escalation_count`, `rule_id`, `hostname`, `ip_address`, ...). `host`: `{host_id, hostname, ip_address, device_type, group_id, group_name, monitoring_mode, effective_monitoring_mode, monitoring_mode_source, source_linked, monitored_by, poller, source}`; `poller` (`{id, name, ...}`) for a host a remote poller polls, else null; `source` the stored state of the linked integration device whatever the host's mode (`{provider, org_ref, org_name, device_id, name, state, raw_status, state_since, last_collected_at, missing}`), null when the host is not linked or its state could not be read. `rule`: `{id, name, metric, operator, value, severity}`, null when the alert has no rule, the rule was deleted or it is on a group the caller cannot read. `404` for an unknown alert and for one of a host outside the caller's scope (the same answer); `422` for an id that is not a number |
| POST   | `/api/monitoring/alerts/acknowledge-matching` | `monitoring.write`. Body (each optional): `host_id`, `severity` (up to 32 characters), `q` (up to 200, hostname, message or metric), `metric` (up to 200, exact), `source` (`[a-z0-9_-]`, up to 32), read as `GET /api/monitoring/alerts` reads them. Acknowledges every unacknowledged alert matching all of them, on any page and past the 1000 of `bulk-acknowledge`, on hosts the caller may change; `{}` acknowledges every open alert the caller may change. `{"ok": true, "acknowledged": 1205}`; `422` for a value out of bounds. Audited (`monitoring` / `alerts.matching_acknowledged`, the count and the filters used) |

### IPsec peers
The peers the Cisco IPsec tunnel read tracks on a host. See [monitoring.md](monitoring.md#cisco-ipsec-tunnels).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/hosts/{host_id}/ipsec-peers` | `monitoring` feature and read access to the host. `{"host_id": 7, "applies": true, "peers": [{"peer": "203.0.113.9", "seen_up_seconds_ago": 60, "configured": "interface Tunnel10", "always_on": true, "tracked": true, "status": "up", "detail": "up", "tunnels": 1, "in_bps": 8000.0, "out_bps": 4000.0}]}`: each peer seen up in the last 7 days, configured in the newest backup, or no longer tracked; `seen_up_seconds_ago` is null for a peer never seen up, `configured` "" for one not in the backup. `status` (`up`, `down`, `pending`: down at one poll, `idle`), `detail`, `tunnels` and the rates are the last read's, null before the first read since the server started and for a peer not tracked. `applies` false (and no peers) for a device type the read does not cover. `404` for an unknown host or one outside the caller's scope |
| DELETE | `/api/monitoring/hosts/{host_id}/ipsec-peers/{peer}` | `monitoring.write` and write access to the host. Stops tracking the peer (an IPv4 or IPv6 address, else `400`) until it is seen up again, and resolves its open `vpn_down` alert: `{"host_id": 7, "peer": "203.0.113.9", "alerts_resolved": 1}`. Audited (`monitoring` / `ipsec_peer.forgotten`, the host id and the peer) |

### Route table monitoring
A host's route table, its per-prefix history and the watched prefixes. See [monitoring.md](monitoring.md#route-table-monitoring).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/hosts/{host_id}/routes?q=&limit=` | `monitoring` feature and read access to the host. `{"host_id": 7, "applies": true, "enabled": true, "captured_at": "2026-12-01 10:00:00", "route_count": 5, "parsed": true, "complete": true, "total": 5, "truncated": false, "routes": [{"vrf": "", "prefix": "198.51.100.0/24", "protocol": "BGP", "next_hops": ["192.0.2.10"], "distance": 20, "metric": 0, "watched": true}]}`: the host's newest route capture, one row per VRF and prefix (sorted), `q` (up to 128 characters) keeping the rows whose prefix, VRF, protocol or a next hop contains it, at most `limit` (1 to 5000, default 5000; `truncated` when more matched). A next hop is the address, else the egress interface. `applies` false for a platform whose captures are not parsed (PAN-OS); `parsed` false with no capture or one not recognised; `complete` false for a capture cut at the size limit. `404` for an unknown host or one outside the caller's scope |
| GET    | `/api/monitoring/hosts/{host_id}/routes/history?prefix=&since=&until=&limit=` | `monitoring` feature and read access to the host. `{"host_id": 7, "limit": 500, "changes": [{"id": 1, "changed_at": "2026-12-01T10:00:00Z", "vrf": "", "prefix": "198.51.100.0/24", "change": "changed", "before": {"protocol": "BGP", "next_hops": ["192.0.2.10"], "distance": 20, "metric": 0}, "after": {...}}]}`: newest first; `change` is `added` (`before` null), `withdrawn` (`after` null) or `changed`. `prefix` (any VRF; `default` is `0.0.0.0/0`) and `since` / `until` (ISO 8601, naive is UTC) filter; `limit` 1 to 2000, default 500. A bad prefix or time is `400` |
| GET    | `/api/monitoring/hosts/{host_id}/routes/diff?since=&until=` | `monitoring` feature and read access to the host. `until` defaults to now and `since` to a day before it; `since` must be before `until` and the window at most 366 days (`400`). `{"host_id": 7, "since": "...Z", "until": "...Z", "changes_read": 3, "diff": [{"vrf": "", "prefix": "...", "change": "changed", "before": {...}, "after": {...}}]}`: per prefix, the route before its first change in the window against the route after its last; a prefix back where it started is left out |
| GET    | `/api/monitoring/hosts/{host_id}/route-watches` | `monitoring` feature and read access to the host. `{"host_id": 7, "group_id": 2, "watches": [...], "group_watches": [...], "default_route_alert": true}`; a watch is `{"id", "scope": "host"/"group", "prefix", "vrf", "expected_next_hop", "note", "created_by", "created_at"}` |
| PUT    | `/api/monitoring/hosts/{host_id}/route-watches` | `monitoring.write` and write access to the host. Body `{"watches": [{"prefix": "198.51.100.0/24", "vrf": "", "expected_next_hop": "192.0.2.10", "note": "uplink"}]}` (at most 200; `prefix` an IPv4 / IPv6 prefix, `default` or `default6`; `vrf` up to 64 characters without spaces, `""` the global table; `expected_next_hop` an address or `""`; `note` cut at 200; a repeated VRF and prefix keeps the first; anything else `400`) replaces the host's watches and runs the rules on its newest table at once. Returns the `GET` answer. Audited (`monitoring` / `route_watches.updated`, the host id and the count) |
| GET / PUT | `/api/monitoring/groups/{group_id}/route-watches` | The same for every host of an inventory group: read access to the group, `monitoring.write` and write access to the group for the `PUT` (the rules run on each of its hosts). `{"group_id": 2, "watches": [...]}`. `404` for a group outside the caller's scope, `403` for a `PUT` on one it may only read |

`GET` / `PUT /api/admin/monitoring` carry the route settings: `route_monitoring_enabled` (default true), `route_alert_default_lost` (default true), `route_mass_withdraw_count` (0 to 1000000, default 100; 0 off), `route_mass_withdraw_pct` (0 to 100, default 20; 0 off), `route_mass_withdraw_min_routes` (1 to 1000000, default 10) and `route_churn_threshold` (0 to 1000000, default 50; 0 off). Values out of range are clamped.

### QoS class statistics
The class-based QoS statistics of Cisco IOS / IOS XE hosts read by the monitoring poll. See [monitoring.md](monitoring.md#qos-policy-monitoring). Reads only.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/monitoring/hosts/{host_id}/qos` | `monitoring` feature and read access to the host. `{"host_id": 7, "applies": true, "enabled": true, "interval_seconds": 300, "read_at": "2026-11-30 10:00:00", "class_count": 6, "truncated": 0, "classes": [...]}`: the host's newest QoS read. Each class: `interface` (the name keys and labels use), `if_index`, `if_name`, `if_type`, `direction` (`input` / `output`), `policy`, `class`, `parent` (`<parent policy>/<parent class>` of a nested policy, else `""`), `parent_policy`, `parent_class`, `path`, `priority`, `priority_queue`, `policed`, the rates since the read before (`offered_bps`, `post_bps`, `drop_bps`, `drop_pps`, `drop_pct`, `nobuf_drop_pps`, `queue_discard_pps`, `police_conformed_bps`, `police_exceeded_bps`, `police_violated_bps`; null when not known), `queue_depth_bytes`, `streak` (reads in a row with drops past the threshold), `alerting`, `watched` (false for `class-default` when its drops do not alert) and `labels` (the JSON labels of its samples). `truncated`: classes past `qos_max_classes`, not read. `applies` false (and no class) for a platform not read; `read_at` null before the first read. `404` for an unknown host or one outside the caller's scope |
| GET    | `/api/monitoring/hosts/{host_id}/qos/history?if_name=&direction=&policy=&class=&parent=&range=` | `monitoring` feature and read access to the host. One class's series (the class row's `interface`, `direction`, `policy`, `class` and `parent`; a `direction` other than `input` / `output` is `400`; a class not named, or with no samples, has empty series) over `range` (`1h`, `6h`, `24h`, `7d`, `30d`, `90d`, `365d`, default `24h`, else `400`): `{"host_id": 7, "range": "24h", "source": "raw", "labels": "...", "series": {"qos_class_offered_bps": [["2026-11-30 10:00:00", 80000.0]], "qos_class_post_bps": [...], "qos_class_drop_bps": [...], "qos_class_drop_pct": [...], "qos_class_queue_depth_bytes": [...]}}`, oldest first, UTC. `source`: the raw samples up to 48 hours, the hourly rollups (their mean) up to 30 days, the daily ones beyond |
| GET    | `/api/monitoring/qos/top-drops?limit=&group_id=` | `monitoring` feature. `{"classes": [...]}`: the classes with drops at their host's newest read, most bits per second first, at most `limit` (1 to 100, default 20), each a class row as above plus `host_id`, `hostname` and `read_at`. Only the hosts the caller may read; `group_id` keeps that group's |

`GET` / `PUT /api/admin/monitoring` carry the QoS settings: `qos_monitoring_enabled` (default true), `qos_poll_interval_seconds` (60 to 86400, default 300), `qos_max_classes` (10 to 2000, default 200), `qos_drop_pct_threshold` (0.01 to 100, default 1.0), `qos_drop_min_bps` (default 8000), `qos_drop_consecutive` (1 to 20, default 2), `qos_priority_classes` (comma-separated globs, lower-cased, at most 32 and 512 characters) and `qos_alert_class_default` (default false). Values out of range are clamped. Alert rules take the whole-host metrics `qos_drop_pct_max` and `qos_priority_drop_bps`.

`GET/POST /api/monitoring/rules` and `GET/PUT /api/monitoring/rules/{id}` carry `interface_scope` and `interface_match`. For a rule whose `metric` is one of `if_down`, `if_utilization_pct`, `if_in_rate_bps`, `if_out_rate_bps`, `if_in_errors_rate`, `if_out_errors_rate`, `if_in_discards_rate`, `if_out_discards_rate`: `interface_scope` `all` (default when absent) or `critical`, `interface_match` an optional case-insensitive pattern (`*`, `?`) of at most 128 characters. For any other metric both are `""`, and a non-empty value is `400`. A `PUT` that changes the metric to a whole-host one clears both. `GET` / `PUT /api/admin/monitoring` carry `interface_down_alert_scope` (`all` or `critical`, default `all`; any other value is stored as `all`) and `critical_links_auto` (default false).

### Event webhooks
Outbound requests sent when a tracked object is created, updated or deleted. Admin only; every write is audited. Payload, headers and signature: see [webhooks.md](webhooks.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/admin/webhooks` | `webhooks` (each with `id`, `name`, `enabled`, `url`, `http_method`, `content_type`, `object_types`, `actions`, `filters`, `headers` (values masked), `has_secret`, `secret` (masked or empty), `body_template`, `verify_tls`, `ca_bundle`, `timeout_seconds`, `max_retries`, `concurrency`, `created_by`, `created_at`, `updated_at`), `stats` (per webhook: `queue_depth`, `delivered`, `failed`, `dropped_queue_full`, `last_error`, ...), `object_types` and `actions` (the accepted values) |
| GET    | `/api/admin/webhooks/{id}` | One webhook, as in the list; `404` when it does not exist |
| POST   | `/api/admin/webhooks` | `name` (unique), `url` (http/https, passes the SSRF guard), `object_types` (non-empty subset of `host`, `group`, `prefix`, `ip_address`, `vlan`, `vrf`, `credential`, `config_backup`, `job`), `actions` (non-empty subset of `create`, `update`, `delete`) and optional `enabled`, `http_method` (`POST`, `PUT`, `PATCH`), `content_type`, `filters` (field -> allowed values), `headers` (name -> value; `X-Plexus-*` and transport headers refused), `body_template` (Jinja2), `secret`, `verify_tls`, `ca_bundle` (PEM), `timeout_seconds` (1 to 60), `max_retries` (0 to 10), `concurrency` (1 to 10). `201` with the webhook; `400` with the reason on invalid input |
| PUT    | `/api/admin/webhooks/{id}` | Same body as POST, replacing the webhook. A `secret` of `null` or the mask keeps the stored secret, `""` clears it; a header value equal to the mask keeps that header's stored value |
| DELETE | `/api/admin/webhooks/{id}` | Deletes the webhook and its delivery log: `{"ok": true}` |
| POST   | `/api/admin/webhooks/{id}/test` | Sends one `webhook.test` event now, without retries: `ok`, `status` (`success`, `failed`, `blocked`), `status_code`, `latency_ms`, `error`, `delivery_id` |
| GET    | `/api/admin/webhooks/{id}/deliveries` | `deliveries`, newest attempt first; `limit` (1 to 1000, default 100). Each has `id`, `delivery_id`, `event`, `object_type`, `object_id`, `action`, `attempt`, `status` (`success`, `retrying`, `failed`, `blocked`), `status_code`, `latency_ms`, `response_body` (first 2000 characters), `error`, `created_at` |
| POST   | `/api/admin/webhooks/{id}/deliveries/{delivery_row_id}/redeliver` | Sends the logged body again once with the same `X-Plexus-Delivery` id; same result as test. `404` for a delivery of another webhook, `400` when the body was too large to keep |

### Change log
The recorded creates, updates and deletes of tracked objects, field by field; see [change-log.md](change-log.md). Any signed-in user; each object type needs the feature of its REST routes (hosts and groups `inventory`, prefixes, addresses, VLANs and VRFs `ipam`, config backups `config-backups`, jobs `jobs`, credentials admin), and accounts limited to selected inventory groups see only their groups' hosts, groups and config backups.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/changes` | `changes` (newest first; each with `id`, `object_type`, `object_id`, `object_label`, `action`, `user`, `correlation_id`, `changed_at`, `changes`, `before`, `after`), `total`, `limit`, `offset`, `object_types` (the readable types). Filters: `object_type`, `object_id`, `object_label`, `user`, `action`, `since`, `until` (ISO 8601, inclusive); `limit` (1 to 500, default 50), `offset`. `403` for a type the caller may not read, `400` for an unknown type, action or date |
| GET    | `/api/changes/{object_type}/{object_id}` | The history of one object, as above; takes `user`, `action`, `since`, `until`, `limit`, `offset` |

### GraphQL API

Read-only queries across inventory, IPAM, locations and tenancy, the device model, circuits, DCIM, virtualization, routing and hardware lifecycle with nested relations; see [GraphQL API](graphql-api.md) for the schema, the per-field features and the limits.

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST   | `/api/graphql` | `graphql` feature. `{"query", "variables", "operationName"}`; answers `{"data", "errors"}`. Queries only. Each field also needs the feature of its REST counterpart (`inventory`, `reports`, `ipam`, `config-backups`, `organization`, `circuits`, `dcim`, `virtualization`, `routing`, `lifecycle`) and hosts and groups outside the caller's object scope are left out. `400` when the query cannot run (syntax, unknown field, mutation, depth, aliases, estimated cost, introspection while it is off, more than 20,000 characters); field errors answer `200` with the other fields. Session callers send `X-CSRF-Token` |
| GET    | `/api/graphql` | `graphql` feature. The GraphiQL page when the `graphiql` setting is on (own Content-Security-Policy, assets from unpkg.com with SRI), else `404`. Never runs a query |
| GET    | `/api/admin/graphql/settings` | Admin. `graphiql`, `introspection`, `max_depth`, `max_aliases`, `max_complexity`, `max_limit` |
| PUT    | `/api/admin/graphql/settings` | Admin, audited (`graphql` / `settings_update`). Any of `graphiql`, `introspection` (booleans), `max_depth` (2 to 20), `max_aliases` (0 to 200), `max_complexity` (100 to 1000000), `max_limit` (10 to 10000). Returns the merged settings; `422` on an unknown key or a value out of bounds |

### AI access (MCP)
A read-only Model Context Protocol endpoint for AI clients, and the admin routes that manage it. See [ai-access.md](ai-access.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST   | `/mcp` | The MCP endpoint (Streamable HTTP, JSON responses, stateless; `/mcp/` is the same). Authenticated only by `Authorization: Bearer <MCP token>`: no session cookie, no CSRF token, and `APP_API_TOKEN` is refused. `404` while AI access is off, `403 {"error": "web_page_refused"}` when the request carries an `Origin` header that is not one of `APP_CORS_ORIGINS` (a browser adds it to what a web page sends; the token is not looked at), `401 {"error": "unauthorized"}` with `WWW-Authenticate: Bearer` on a missing, unknown, revoked or expired token, `429` after 20 failed attempts from one address in a minute, `405` for any method but POST. Serves `initialize`, `ping`, `tools/list` (only the tools the token may use) and `tools/call`; tool failures are returned as MCP tool errors, never as HTTP 500 |
| GET    | `/api/admin/mcp/settings` | Admin. `enabled`, `max_result_bytes`, `max_rows`, `calls_per_minute` |
| PUT    | `/api/admin/mcp/settings` | Admin, audited. Any of `enabled` (boolean), `max_result_bytes` (10000 to 1000000), `max_rows` (10 to 1000), `calls_per_minute` (1 to 600). Returns the merged settings; `422` on an unknown key or a value out of bounds |
| GET    | `/api/admin/mcp/tokens` | Admin. `tokens` (each with `id`, `name`, `token_prefix`, `owner_user_id`, `owner_username`, `owner_role`, `categories`, `expires_at`, `created_at`, `created_by`, `last_used_at`, `call_count`, `revoked_at`; never the token or its hash), `categories` (every category a token can be given), `expiry_default_days` (`90`) and `expiry_max_days` (`365`). `expires_at` is `""` only on a token created before an expiry date was required; it never expires |
| POST   | `/api/admin/mcp/tokens` | Admin, audited. `name` (1 to 80 characters, unique), `owner_user_id`, `categories` (non-empty subset of the known categories), `expires_at` (`YYYY-MM-DD`, from today to `expiry_max_days` from today, UTC; `""` or left out stores `expiry_default_days` from today). Returns `{"token", "record"}`; `token` is the only time the plaintext is returned. `422` on invalid input (including the `audit` category with a non-admin owner, and an expiry date in the past or past the maximum), `409` when the name is taken |
| PUT    | `/api/admin/mcp/tokens/{id}` | Admin, audited (`token_expiry_change`, with the old and new date). Changes the expiry of an active token: `expires_at` (`YYYY-MM-DD`, from today to `expiry_max_days` from today, UTC; `""` or left out stores `expiry_default_days` from today). Returns `{"record"}` as the list shows it. `422` for a date in the past or past the maximum, `404` when the token does not exist or is revoked, `409` when it has already expired (create a new token instead) |
| DELETE | `/api/admin/mcp/tokens/{id}` | Admin, audited. Revokes the token: `{"revoked": true}`; `404` when it does not exist or is already revoked |

### ChatOps
Slack, Webex and Microsoft Teams bots, plus read-only Matrix and Session relays. The inbound endpoints take no session or CSRF token and check the platform or relay signature; the admin routes are admin only and every write is audited (`chatops`). See [chatops.md](chatops.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST   | `/api/chatops/slack/commands` | Slack slash command (form body). `X-Slack-Signature` / `X-Slack-Request-Timestamp` checked (five-minute window, a repeated signature refused). Answers the Block Kit reply, or `Working on it...` and the reply later through `response_url` |
| POST   | `/api/chatops/slack/interactivity` | Slack button presses (`payload` form field, `block_actions`); same signature check. `200` at once, the result posted to `response_url` |
| POST   | `/api/chatops/webex` | Webex webhook for `messages` / `attachmentActions` `created`. `X-Spark-Signature` checked; `{"ok": true}` at once, the message fetched and answered in its room with the bot token. Messages from bots and repeated ids are ignored |
| POST   | `/api/chatops/teams` | Teams outgoing webhook. `Authorization: HMAC` checked; answers a message with an Adaptive Card |
| POST   | `/api/chatops/matrix`, `/api/chatops/session` | [Relay commands](chatops.md#relay-command-protocol): platform-bound `X-Plexus-Signature` HMAC-SHA256, fresh timestamp and event ID; only encrypted private messages. Returns `ok` and plain `text`, `ignored`, or `duplicate` |
| GET    | `/api/admin/chatops` | `platforms` (each with `label`, `secret_label`, `has_bot_token`, `read_only`, `paths` and `bot`: `name`, `enabled`, `allowed_commands`, `signing_secret_configured`, `bot_token_configured`, or `null`), `commands` (name, usage, summary, features, write) and `default_commands` |
| PUT    | `/api/admin/chatops/bots/{platform}` | `slack`, `webex`, `teams`, `matrix` or `session`. `name`, `enabled`, `allowed_commands`, `signing_secret` and `bot_token` (write-only; omitted or `null` keeps the stored value), `clear_bot_token`. The signing secret is required on first save: Teams needs base64; Matrix and Session need 64 lowercase hex characters and accept only read commands and no bot token. Returns the bot as in GET |
| DELETE | `/api/admin/chatops/bots/{platform}` | Removes the bot and its secrets; `404` when none |
| GET    | `/api/admin/chatops/mappings` | Mappings: `id`, `platform`, `chat_user_id`, `chat_label`, `user_id`, `username`, `role`, `created_by`, `created_at` |
| POST   | `/api/admin/chatops/mappings` | `platform`, `chat_user_id` (no spaces, compared ignoring case except for Matrix, which compares exactly), `chat_label`, `user_id`. `201`; `409` when the chat identity is mapped; `422` for an unknown user |
| DELETE | `/api/admin/chatops/mappings/{id}` | Removes a mapping |
| GET    | `/api/admin/chatops/presets` | Job presets: `id`, `name`, `description`, `playbook_name`, `source_job_id`, `targets`, `commit`, `enabled`, `updated_at`, `updated_by` |
| POST   | `/api/admin/chatops/presets` | `name` (1 to 80 letters, digits, spaces, `.`, `-`, `_`, unique ignoring case), `job_id` (the job whose playbook, targets, credential, template and inputs are copied), `description`, `commit`, `enabled`. `201`; `409` on a taken name |
| PUT    | `/api/admin/chatops/presets/{id}` | `description`, `commit`, `enabled` |
| DELETE | `/api/admin/chatops/presets/{id}` | Deletes a preset |
| GET    | `/api/admin/chatops/log` | Newest commands first: `created_at`, `platform`, `chat_user_id`, `chat_user_name`, `username`, `command`, `arguments`, `outcome` (`ok`, `denied`, `unmapped`, `error`, `unknown`, `rate_limited`), `detail`, `duration_ms`. `limit` (1 to 1000, default 200), `platform`, `outcome` |

### Plugins
The plugin manifest and the routes of enabled plugins. See [plugin-development.md](plugin-development.md).

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET    | `/api/plugins` | Any signed-in user. `{"admin", "plugins"}`; each plugin has `name`, `label`, `version`, `description`, `status` (`disabled`, `failed`, `loaded`, `active`), `feature` (`plugin:<name>`), `navigation` and `pages` (the declarative page definitions). Users get only active plugins whose feature they hold; admins and the API token get every plugin plus `source`, `min_plexus_version`, `max_plexus_version`, `errors`, `has_router`, `migrations`, `migrations_applied`, `background_tasks` |
| any    | `/api/plugins/<name>/...` | The plugin's own routes. Needs `plugin:<name>` (`plugin:<name>.write` for POST, PUT, PATCH, DELETE); `401` without a session, `403` without the feature or the CSRF token, `503` while the plugin is not active, `404` when it is not installed |
