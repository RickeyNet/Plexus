# Known issues

Bugs, gaps and stale docs that are known and not yet fixed. Check here before
reporting a "new" finding, and before "fixing" something that is tracked.
When you fix one, delete its entry in the same change; when you find one you
will not fix, add it. Security findings are not listed here: they are tracked
privately.

`TODO.md` is the feature roadmap and `DONE.md` its history; neither lists bugs.

## Bugs and parity gaps

| Area | Issue | Where |
|------|-------|-------|
| SLA | Topology availability transitions (API-collected vendors: Cisco APIs, Cato, AWS, Azure and the rest) are pruned after `retention_days` (default 30), while host transitions keep `sla_retention_days` (400). A 365-day SLA for those entities covers about 30 days, which breaks the parity standard. | `purge_topology_availability(retention_days)` call in `netcontrol/routes/monitoring.py` |
| Software/CVE | `AGENTS.md` names native cloud findings feeds (AWS Inspector, Security Hub, Azure Defender for Cloud) as advisory sources; none is implemented. The coverage matrix lists the gap. | `docs/vendor-monitoring-coverage.md` |
| IPAM | Cato's account-wide default remote-user range (outside the dynamic IP allocation rules) is not read, so IPAM does not list it as a VPN pool. | `netcontrol/integrations/cato/normalize.py` `_vpn_pool_rows` |
| Remote pollers | A new poll result key is dropped by the central server unless it is added to `extra_result_keys()` (or `_CORE_KEYS`). Not a bug today; a trap for new metrics. | `netcontrol/remote_poller_protocol.py` |
| Logging | A 500 logs only `Unhandled error on <path>: <message>`; the traceback is a DEBUG line of `plexus.app`, which `configure_logging` sets to INFO with no setting to raise it, so a deployed install never shows the stack. | `unhandled_exception_handler` in `netcontrol/app.py`, `netcontrol/telemetry.py` |
| Cloud | Cloud account credentials that cannot be decrypted (database moved without its key file) are logged and treated as empty, so discovery fails with no reason shown; sources name this case (`missing_source_api_key_reason`). | `_cloud_auth_decrypt` in `routes/db/cloud.py` |
| DHCP | `DHCP_SYNC_CONFIG` has no API and is never saved or loaded: DHCP servers always sync every 30 minutes, and `_sanitize_dhcp_sync_config` is never called. The IPAM schedule (`ipam_sync`) shows the pattern to follow. | `_dhcp_sync_loop` in `netcontrol/app.py`, `netcontrol/routes/state.py` |
| IPAM | A cloud VPC or VNet has no reach (Cloud Visibility reports no VPN participation), so a site range it overlaps is always an **Overlap** finding. A reach rule could settle it (the API takes a cloud owner key, `cloud:<provider>:<resource>`), but the **Reach rules** tab's site picker (`GET /api/ipam/reach-rules/sites`) offers only topology sites. | `netcontrol/routes/ipam_model.py` `reach_rule_sites`, `routes/db/ipam.py` `get_ipam_overview` |
| IPAM | Two lists of topology subnet kinds disagree: IPAM lists `IPAM_SUBNET_KINDS`, overlap detection pairs `_TOPOLOGY_OWNED_KINDS` (no `connected`, adds `subnet`). A new kind must go in both. | `netcontrol/routes/meraki_topology.py`, `routes/db/ipam.py` |
| Sync | The sync framework keys IP addresses on the address alone, though Plexus allocates an address once per VRF (prefixes key on prefix and VRF): Plexus's side of an address in two VRFs is a duplicate key ("the first is used"), and a remote VRF change is planned as an update, which the address import applies as a new allocation in the new VRF, leaving the old one. | `OBJECT_SPECS["ip_addresses"]` in `netcontrol/sync/models.py` |
| Path trace | A trace from a user (`Tracer.trace` `source_user`) decides every firewall's user criteria (rule field `src_users`, Cato's `src_names`), but group members that are not collected leave a rule *unknown* for users it does not list: Panorama User-ID groups, FortiOS remote-server (LDAP, RADIUS, TACACS+, SAML) and FSSO members, ASA `user-group`, Junos roles, FMC realm groups. ASA, Junos and FMC users, and FortiOS users without `email-to`, have no e-mail, so a trace from an e-mail is *unknown* there. FMC special identity type names are inferred, not checked against an API sample. Remote access pools other than GlobalProtect enter on no interface (no zone; replies take the default route): FortiOS SSL-VPN tunnel-ip-pools and ASA `ip local pool` are not read, FTD AnyConnect pools via FMC get no route on the access interface. | `netcontrol/integrations/pathtrace/apps.py`, `netcontrol/integrations/pathtrace/fortios_config.py`, `netcontrol/integrations/pathtrace/asa_config.py`, `netcontrol/integrations/fmc/forwarding.py` |
| Charts | `TimeSeriesChart` with one series cuts off the y axis name (`grid.top` is 16; "clients" and "%" in the history of an access point), and draws nothing for a series of a single sample (`showSymbol` is off). | `netcontrol/static/frontend/src/lib/echart.tsx` |

## CI gaps

| Issue | Where |
|-------|-------|
| A change to only `netcontrol/static/css/style.css` does not run the frontend job (the file sits outside the frontend folder). | `changes` job in `.github/workflows/ci.yml` |
| The CI Postgres image digest differs from the one pinned in `docker-compose.yml`. | `ci.yml` services vs `docker-compose.yml` |

## Stale docs and comments

| Issue | Where |
|-------|-------|
| Behind the changelog. | `RELEASE_NOTES.md` |