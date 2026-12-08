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

## CI gaps

| Issue | Where |
|-------|-------|
| A change to only `netcontrol/static/css/style.css` does not run the frontend job (the file sits outside the frontend folder). | `changes` job in `.github/workflows/ci.yml` |
| The CI Postgres image digest differs from the one pinned in `docker-compose.yml`. | `ci.yml` services vs `docker-compose.yml` |

## Stale docs and comments

| Issue | Where |
|-------|-------|
| Behind the changelog. | `RELEASE_NOTES.md` |
