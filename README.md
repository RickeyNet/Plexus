# Plexus - Network Automation Hub

Plexus is a self-hosted web app for running a network. It keeps an inventory of
your devices, draws how they connect, watches their health, backs up and changes
their configuration, and records your racks, cables, circuits and addresses.
Everything is in the browser, with a REST API behind it.

**Scope (current):** inventory devices over SNMP and SSH (Cisco, Juniper, Arista, Fortinet, Palo Alto, HPE Aruba, Netgear, APC and Synology), and accounts and controllers over their own APIs (Meraki, Cato, Cisco FMC, Cisco ACI, Cisco Catalyst SD-WAN, Palo Alto Panorama, Appgate SDP, OPNsense, VMware vSphere, F5 BIG-IP, AWS, Azure and GCP). What works differs by vendor: see the [vendor monitoring coverage](docs/vendor-monitoring-coverage.md) and the notes below. Plexus is a FastAPI backend with a React interface on PostgreSQL.

![The Plexus Dashboard in the Sandstone theme, with the top bar: a headline says 3 critical alerts are open beside a Show alerts button, above a Needs attention row and the Active Alerts list, which shows six open alerts, three critical and three warnings, each with its device, message, age and an Acknowledge button.](docs/images/dashboard-sandstone.png)

*The Dashboard in the new interface, Sandstone theme, with sample data: one sentence on what needs attention, then the open alerts, critical first, each linking to its device.*

## What you can do with Plexus

[See your network](#see-your-network) ·
[Watch it](#watch-it) ·
[Change it safely](#change-it-safely) ·
[Keep software current](#keep-software-current) ·
[Keep records](#keep-records) ·
[Check security and control access](#check-security-and-control-access)

The pictures show invented devices, in the Sandstone theme and the new interface, which is turned on in Settings > Appearance.

### See your network

Find what is on the network, see how it connects, and ask whether one address can reach another.

![The Plexus Topology page in the Sandstone theme, with the top bar and the Observe pages under it: above the legend, a map of a sample campus of 32 devices drawn as a tree, from an edge firewall to a WAN router and two core switches, then four distribution switches and twelve access switches, each with its own access point, with the links between them including the one that joins the core pair.](docs/images/topology-sandstone.png)

*The Topology map in the new interface, Sandstone theme, with an invented campus of 32 devices and 34 discovered links, laid out as a tree from the edge to the access points.*

![The Plexus Path Trace in the Sandstone theme, with the top bar: a trace of tcp/443 from 192.0.2.10 to 198.51.100.20 passes through the hops ACC-A1, DIST-SW1, CORE-SW1 and CORE-SW2 and is allowed at every hop, with the reverse direction also allowed. The result panel shows the first hop with its route (a static default route via 203.0.113.2), its link to DIST-SW1 and its in and out interfaces, and the map below highlights the four devices of the path.](docs/images/path-trace-sandstone.png)

*A completed Path Trace in the new interface, Sandstone theme, between two invented endpoints: four hops, each one allowing the traffic, with the reverse direction traced too.*

- **[Discovery](docs/discovery.md)** - scan address ranges with SNMP, TCP and ping, and add what answers to the inventory.
- **Topology map** - links that inventory devices report over CDP and LLDP, on one map with [Meraki](docs/meraki-topology.md), [Cato](docs/cato-topology.md), [Cisco FMC](docs/fmc-topology.md), [Cisco ACI](docs/cisco-aci.md), [Cisco Catalyst SD-WAN](docs/cisco-sdwan.md), [Palo Alto Panorama](docs/panorama-topology.md), [Appgate SDP](docs/appgate-topology.md), [OPNsense](docs/opnsense-topology.md), [VMware vSphere](docs/virtualization.md), [F5 BIG-IP](docs/f5-big-ip.md), [AWS](docs/aws-topology.md), [Azure](docs/azure-topology.md) and [GCP](docs/gcp-topology.md).
- **[Path trace](docs/path-trace.md)** - follow a flow hop by hop through routes, firewall rules and NAT, in both directions. It works from collected data: the sources above, and the routes and configuration backups of Cisco, Arista, Juniper, Fortinet and HPE Aruba devices. What it could not read is shown as unknown, never as allowed.
- **[Cloud Visibility](docs/cloud-visibility.md)** (AWS, Azure and GCP only) - discover cloud accounts and their networks, gateways and security rules. Experimental, and hidden until an admin shows it.

### Watch it

See what is down or slow now, get told about it, and look back at how it has been.

![The Plexus Monitoring page in the Sandstone theme, with the top bar and the Observe pages under it: on the Devices tab, tiles count 16 devices, 543 interfaces up, 2 interfaces down and 9 open alerts, above the device list. ACC-A1 is OK, and ACC-A2 has a warning because interface Gi1/0/24 is down, with a link to its open alert. Both show CPU, memory, interfaces and uptime.](docs/images/monitoring-devices-sandstone.png)

*The Monitoring page in the new interface, Sandstone theme, with sample data: every polled device with its latest readings, and the reason when one needs attention.*

- **[Monitoring](docs/monitoring.md)** - poll devices for CPU, memory, interfaces, response time and packet loss, and chart them over time.
- **[Alerting](docs/alert-notification-channels.md)** - send alerts to email, PagerDuty, a webhook, Microsoft Teams, Slack or Webex.
- **[SLA targets](docs/sla-monitoring.md)** - compare uptime, latency, jitter and packet loss with the targets you set.
- **[Flow collector](docs/flow-collector.md)** - receive NetFlow, sFlow and IPFIX from devices that export them, and see who uses the bandwidth. Off until you turn it on.

### Change it safely

Know what a device runs, rehearse a change, and keep a way back.

![The Plexus Config Drift tab in the Sandstone theme, with the top bar and the Change pages under it: four devices have a baseline and all four have drifted. The open comparison for CORE-SW1 shows one NTP server line removed, and another NTP server line and an SNMP community line added, with an Accept button.](docs/images/config-drift-sandstone.png)

*Config Drift in the new interface, Sandstone theme, with sample data: what changed on a device since its approved baseline, line by line.*

- **[Config backups and drift](docs/config-backups-and-drift.md)** - back up running configurations on a schedule, compare and restore them, and see changes nobody planned.
- **[Intended configuration](docs/intended-config.md)** - describe each device's configuration with Jinja2 templates and JSON config contexts, rendered in a sandbox, and see which lines its newest backup lacks. Commands to fix the difference are worked out only for Cisco IOS, IOS-XE, NX-OS and ASA, Arista EOS and Aruba AOS-CX.
- **[Playbooks and config templates](docs/jobs.md)** - run Python playbooks and saved commands on many devices, as a dry run first, and watch the [output live over WebSocket](docs/websocket-usage.md).
- **[Change management](docs/change-management.md)** - [score a change's risk](docs/risk-analysis.md), then [deploy it](docs/deployments.md) with an optional approval, checks afterwards and rollback, inside [maintenance windows](docs/maintenance-windows.md).
- **[Digital-twin lab mode](docs/lab-mode.md)** - try a change on a copy of a device's configuration. Running the copy as a live virtual device needs containerlab and an image for that platform.

### Keep software current

Know which versions you run, which have known vulnerabilities, and upgrade in controlled steps.

![A Plexus upgrade campaign in the Sandstone theme, open as a dialog over the Software page with the top bar dimmed behind it, taking five Cisco C9300-48P switches to 17.12.4 in four steps: Prestage, Transfer, Activate and Verify. All five have finished Prestage and Transfer and three have also finished Activate and Verify, with the live output and the history of the four operations below the device table.](docs/images/upgrades-campaign-sandstone.png)

*An upgrade campaign in the new interface, Sandstone theme, for five invented Cisco switches: three are upgraded, two have the image and wait for their reload.*

- **[Software versions and vulnerability alerts](docs/software-versions.md)** - list the software version of every device Plexus can read one from, and get an alert when a security advisory names one. Cisco advisories can sync from Cisco PSIRT; for most other vendors you enter or import them.
- **[Upgrade campaigns](docs/upgrade-tool-guide.md)** - made for Cisco Catalyst IOS-XE switches. Campaigns also cover Cisco IOS, NX-OS and IOS-XR, Juniper Junos, Arista EOS, Aruba AOS-CX, Netgear M4250, M4300 and M4350, and APC Smart-UPS, within the models and limits the guide lists. The guide marks the platforms whose steps have not yet been run on real hardware: try those on a lab device first.

### Keep records

Keep one place that says what you own, where it is and which addresses it uses.

![The Plexus DCIM page in the Sandstone theme, with the top bar and the Assets pages under it: beside the list of racks and rack roles, the front of the 24-unit rack MDF-R01 at site HQ, 11 units used and 13 free, with two WAN routers, four core switches and three distribution switches in their units, and units 3 and 4 reserved for a new firewall pair.](docs/images/rack-elevation-sandstone.png)

*A rack in DCIM in the new interface, Sandstone theme, with invented devices: which one sits in which unit, what is reserved and what is free.*

- **[Inventory](docs/core-concepts.md)** - devices in groups and sub-groups, used by every other part of Plexus.
- **[Device model](docs/device-model.md)** - manufacturer, device type, role, lifecycle status and site for each device, to filter, bulk edit and export by. Discovery fills in the manufacturer and type, and the role when it can tell.
- **[Custom fields and tags](docs/custom-fields-and-tags.md)** - add your own fields and tags to hosts, groups, IPAM prefixes and other records, with filtering, CSV export of the inventory and an API.
- **[IPAM](docs/ipam.md)** - subnets with their used, reserved and free addresses, duplicates and overlaps, with sync from NetBox, phpIPAM and Infoblox.
- **[VRFs and VLANs](docs/vrfs-and-vlans.md)** - records with their devices, ports and subnets, and every address a device's interfaces carry. The addresses come from stored running configurations, so not from PAN-OS or from API sources such as Meraki.
- **[Racks, cables and power](docs/dcim.md)** and **[circuits](docs/circuits.md)** - where each device sits, what it is plugged into, and the carrier lines you buy.

### Check security and control access

Test devices against your rules, and decide who can see and change what.

![The Plexus Compliance page in the Sandstone theme, with the top bar and the Change pages under it, on the Scan Results tab: 12 hosts scanned against the CIS IOS Hardening - Management Plane profile. Nine passed all 18 rules, and ACC-A2, ACC-B1 and CORE-SW1 are non-compliant, each with a button to view its violations.](docs/images/compliance-results-sandstone.png)

*Compliance scan results in the new interface, Sandstone theme, with sample data: which devices pass a set of rules, and how many rules the others break.*

- **[Compliance audits](docs/compliance.md)** - check running configurations against your own rules. The built-in profiles are for Cisco IOS and [Meraki](docs/meraki-compliance.md) only.
- **Single sign-on** - sign in with [OpenID Connect](docs/sso-oidc.md) or [SAML](docs/sso-saml.md) through Entra ID, Okta, Keycloak and others, with admin rights and access groups taken from the provider's groups. Local, [RADIUS](RADIUS_CONFIGURATION_GUIDE.md), [TACACS+](TACACS_CONFIGURATION_GUIDE.md) and LDAP passwords work next to it.
- **[Object-level permissions](docs/object-permissions.md)** - limit an access group to chosen inventory groups and their sub-groups, read only or read and write. Pages that do not enforce the limit yet are closed to those accounts.
- **[AI access](docs/ai-access.md)** - let an AI client such as Claude read Plexus data over MCP to help diagnose a problem or write a report. It is read-only and off until an admin turns it on, with scoped tokens, secret masking and an audit trail.

## Quick Start

Plexus runs as a Docker compose stack. You need Docker Engine with the compose
plugin; for production hosts see `deploy/DEPLOYMENT.md` (Docker deployment
guide) and `deploy/FIREWALL.md` (host firewall rules).

`docker-compose.yml` runs three services: `plexus` (the app, built from the
`Dockerfile` with the cloud SDKs included), `postgres` (PostgreSQL 16, data in
the `plexus-postgres` volume) and `nginx` (TLS on 443, redirect on 80).
`deploy/setup.sh` generates `.env` (random API token and Postgres password) and
a self-signed certificate in `certs/`.

1) Generate `.env` and certs:
```bash
bash deploy/setup.sh
```
2) Edit `.env`. For local use set `APP_CORS_ORIGINS=https://localhost`.
3) Build and start, then watch the app log:
```bash
docker compose up --build -d
docker compose logs -f plexus
```
4) Open `https://localhost` (accept the self-signed certificate warning), log in
as `admin` / `netcontrol` (or `PLEXUS_INITIAL_ADMIN_PASSWORD` if you set one
in `.env`) and change it when prompted.

Rebuild the app after code changes, or reset everything (deletes the database):

```bash
docker compose up --build -d plexus
docker compose down -v
```

`.env` sets `APP_COOKIE_SECURE=true`, so logging in over plain
`http://127.0.0.1:8080` (bypassing nginx) silently fails: the browser drops
the Secure session cookie. Use `https://localhost`, or set
`APP_COOKIE_SECURE=false` in `.env` for direct access.

Compose always runs on PostgreSQL, the only supported database backend.

To update, use **Settings → System**: *Check now* polls the configured
channel (GitHub releases, the CI-built `edge` image of `main`, or a git
branch) and *Install* hands the upgrade to the host updater that
`deploy/bootstrap.sh` installs, which snapshots the database, runs
`deploy/upgrade.sh`, waits for the health check and keeps a rollback
target. On the host, `bash deploy/upgrade.sh` does the same by hand. See
`deploy/DEPLOYMENT.md`, *Update from the web UI*.

## Other ways to run

### Run from source (Postgres in Docker, Windows or WSL2)

For development, run Postgres in Docker and the app from a Python 3.14 venv.
[DEVSETUP.md](DEVSETUP.md) has the full setup for Windows (Docker Desktop) and
WSL2. After `bash deploy/setup.sh` and installing the venv:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
source scripts/dev-env.sh            # PowerShell: . .\scripts\dev-env.ps1
python templates/run.py
```

`python templates/run.py --help` lists the run options (`--https`, `--reload`,
`--expose`, ...). On first launch the database is seeded with demo inventory
groups, playbooks, templates and a default credential.

## Guides

The same guides are published as the [GitHub wiki](https://github.com/RickeyNet/Plexus/wiki)
and shown inside Plexus under **Help** in the sidebar.
The wiki is generated from this repository by `tools/build_wiki.py`
(`wiki/Home.md` is its front page), so edit the files here, not the wiki.
A new file under `docs/` must be added to `PAGES` in
`netcontrol/docs_catalog.py`, the page list both use.

**Operators**

- [deploy/DEPLOYMENT.md](deploy/DEPLOYMENT.md) - Docker deployment guide (install, .env reference, operations, backups, troubleshooting)
- [deploy/FIREWALL.md](deploy/FIREWALL.md) - host firewall rules (UFW, DOCKER-USER) for the Docker stack
- [deploy/airgap/README.md](deploy/airgap/README.md) - air-gapped deployment on an offline VM
- [DATA_RETENTION.md](DATA_RETENTION.md) - how long each class of data is kept
- [RADIUS_CONFIGURATION_GUIDE.md](RADIUS_CONFIGURATION_GUIDE.md) - RADIUS login setup
- [TACACS_CONFIGURATION_GUIDE.md](TACACS_CONFIGURATION_GUIDE.md) - TACACS+ / Cisco ISE Device Admin login
- [docs/database-backends.md](docs/database-backends.md) - PostgreSQL backend settings and migrating legacy SQLite installs
- [docs/versioning-and-release.md](docs/versioning-and-release.md) - versioning and release process

**Developers**

- [DEVSETUP.md](DEVSETUP.md) - Windows (Docker Desktop) and WSL2 dev loops on Docker and Postgres
- [AGENTS.md](AGENTS.md) - architecture and conventions for coding agents
- [docs/core-concepts.md](docs/core-concepts.md) - inventory, playbooks, templates, credentials, jobs
- [docs/writing-playbooks.md](docs/writing-playbooks.md) - writing a playbook, simulation mode
- [docs/api-reference.md](docs/api-reference.md) - REST API endpoints
- [docs/websocket-usage.md](docs/websocket-usage.md) - streaming job output over WebSocket
- [docs/FRONTEND_MIGRATION.md](docs/FRONTEND_MIGRATION.md) - archived React frontend migration plan

**Features and integrations**

- [docs/aws-topology.md](docs/aws-topology.md) - AWS in the topology map
- [docs/azure-topology.md](docs/azure-topology.md) - Azure in the topology map
- [docs/gcp-topology.md](docs/gcp-topology.md) - GCP in the topology map
- [docs/cato-topology.md](docs/cato-topology.md) - Cato Networks in the topology map
- [docs/fmc-topology.md](docs/fmc-topology.md) - Cisco FMC in the topology map
- [docs/cisco-aci.md](docs/cisco-aci.md) - Cisco ACI setup, APIC faults, health scores, configuration history, path trace and limits
- [docs/panorama-topology.md](docs/panorama-topology.md) - Palo Alto Panorama in the topology map
- [docs/appgate-topology.md](docs/appgate-topology.md) - Appgate SDP in the topology map
- [docs/opnsense-topology.md](docs/opnsense-topology.md) - OPNsense firewalls in the topology map
- [docs/cisco-sdwan.md](docs/cisco-sdwan.md) - Cisco Catalyst SD-WAN Manager setup, device import, tunnel quality, alarms, path trace, software coverage and limits
- [docs/f5-big-ip.md](docs/f5-big-ip.md) - F5 BIG-IP account setup, monitoring, backups and paths through virtual servers
- [docs/meraki-topology.md](docs/meraki-topology.md) - Meraki in the topology map
- [docs/aruba-switches.md](docs/aruba-switches.md) - HPE Aruba AOS-CX, AOS-Switch / HP ProCurve and Instant On switches
- [docs/netgear.md](docs/netgear.md) - Netgear managed switches, smart switches and access points
- [docs/apc-ups.md](docs/apc-ups.md) - APC Smart-UPS through its Network Management Card (SNMP monitoring, UPS alerts)
- [docs/meraki-alerts.md](docs/meraki-alerts.md) - near-real-time Meraki alerts (polling and webhook receiver, per deployment scenario)
- [docs/cato-alerts.md](docs/cato-alerts.md) - near-real-time Cato alerts and IPS events from each account's events feed
- [docs/meraki-compliance.md](docs/meraki-compliance.md) - Meraki security compliance audits
- [docs/path-trace.md](docs/path-trace.md) - Path Mode on the topology map
- [docs/software-versions.md](docs/software-versions.md) - software versions and vulnerability alerts
- [docs/sla-monitoring.md](docs/sla-monitoring.md) - SLA rollups, targets, evaluation and alerts
- [docs/vendor-monitoring-coverage.md](docs/vendor-monitoring-coverage.md) - per-vendor availability, SLA and CVE coverage matrix
- [docs/upgrade-tool-guide.md](docs/upgrade-tool-guide.md) - Cisco Catalyst IOS-XE upgrade procedure
- [docs/network-documentation-usage.md](docs/network-documentation-usage.md) - automated network documentation reports
- [docs/flow-collector.md](docs/flow-collector.md) - NetFlow / sFlow / IPFIX collector
- [docs/alert-notification-channels.md](docs/alert-notification-channels.md) - email, PagerDuty, webhook and Teams alerts
- [docs/custom-fields-and-tags.md](docs/custom-fields-and-tags.md) - admin-defined fields and tags on hosts, groups and IPAM prefixes: types, rules, permissions, API
- [docs/device-model.md](docs/device-model.md) - manufacturers, device types, roles, lifecycle statuses and sites on hosts: discovery, locks, filters, API
- [docs/vrfs-and-vlans.md](docs/vrfs-and-vlans.md) - VRF and VLAN records, how a device's VLAN finds its record, interface addresses and their limits, API
- [docs/intended-config.md](docs/intended-config.md) - intended configuration: templates, config contexts, template variables, the comparison with backups, limits, API
- [docs/discovery.md](docs/discovery.md) - scanning address ranges, SNMP profiles, sync and onboarding
- [docs/ipam.md](docs/ipam.md) - subnets, reservations, external IPAM sources, reconciliation and DHCP
- [docs/floor-plan.md](docs/floor-plan.md) - sites, floors and placing hosts on a plan
- [docs/network-tools.md](docs/network-tools.md) - MAC tracking and traffic analysis
- [docs/jobs.md](docs/jobs.md) - launching and watching jobs; tasks, instruction sets, credentials and secrets
- [docs/command-runner.md](docs/command-runner.md) - read-only show commands on many devices, two runs compared
- [docs/config-backups-and-drift.md](docs/config-backups-and-drift.md) - backup policies, search, restore and drift detection
- [docs/compliance.md](docs/compliance.md) - compliance profiles, rules, scans and findings
- [docs/change-management.md](docs/change-management.md) - how risk analysis, deployments and maintenance windows fit together
- [docs/risk-analysis.md](docs/risk-analysis.md) - scoring a proposed change before it is made
- [docs/deployments.md](docs/deployments.md) - pushing changes with approval, checks, verification and rollback
- [docs/maintenance-windows.md](docs/maintenance-windows.md) - time windows that allow or block deployments
- [docs/lab-mode.md](docs/lab-mode.md) - rehearsing changes on lab copies of devices
- [docs/dashboard.md](docs/dashboard.md) - the overview panels and custom dashboards
- [docs/monitoring.md](docs/monitoring.md) - polling, alerts, rules, suppressions and the device detail page
- [docs/graph-templates.md](docs/graph-templates.md) - graph templates, host templates and graph trees
- [docs/cloud-visibility.md](docs/cloud-visibility.md) - cloud accounts, sync schedules and what is discovered
- [docs/reports.md](docs/reports.md) - report types, history, scheduling and bandwidth billing
- [docs/audit-log.md](docs/audit-log.md) - audit events, the hash chain, verification and SIEM forwarding
- [docs/federation.md](docs/federation.md) - linking Plexus servers: peers, trust model and known gaps
- [docs/administration.md](docs/administration.md) - the Settings tabs, users, roles, access groups and API tokens
- [docs/ai-access.md](docs/ai-access.md) - connecting an AI client over MCP: tokens, tools, secret masking, limits

## Repository layout

```
netcontrol/
├── app.py                  # FastAPI application entry (routers, lifespan)
├── routes/                 # API route modules and background engines
├── drivers/                # Per-vendor device drivers (IOS, NX-OS, Junos, ...)
├── integrations/           # Meraki, Cato, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense, vSphere, F5 BIG-IP, AWS, Azure, GCP, path trace, software
└── static/frontend/        # React + TypeScript SPA (Vite; build output in dist/)
routes/
├── database.py             # Data layer (PostgreSQL, with the SQL dialect translator)
├── db/                     # Per-domain database queries
├── migrations/             # Numbered schema migrations
├── crypto.py               # AES-256-GCM encryption for stored credentials
├── runner.py               # Playbook base class, executor and registry
└── seed.py                 # Demo inventory/playbooks/templates on first launch
templates/
├── run.py                  # Server entry point (uvicorn)
└── playbooks/              # Built-in playbooks (VLAN 1, NTP audit, NetFlow, SNMPv3)
tests/                      # pytest suite
deploy/                     # setup.sh, nginx.conf, backup/upgrade scripts, airgap/
docs/                       # Reference and feature guides
scripts/, tools/            # Admin scripts and release/migration tooling
docker-compose.yml          # App + PostgreSQL + nginx stack
Dockerfile                  # App image
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, tests, and pull requests, and read the [Code of Conduct](CODE_OF_CONDUCT.md). Use the [issue templates](https://github.com/RickeyNet/Plexus/issues/new/choose) for public bug reports and feature requests.

## Security Notes

Report suspected vulnerabilities privately using the [security policy](SECURITY.md).

- **netcontrol.key** - AES-256-GCM encryption key for stored credentials and
  secrets (`routes/crypto.py`). Back it up. Losing it means stored passwords
  are unrecoverable.
- Credentials are encrypted at rest but decrypted in memory during job execution.
- The static server API token `APP_API_TOKEN` is off (empty) on a new install; it is admin-equivalent and skips CSRF, the API rate limit and the session limits. Enable it with `deploy/setup.sh --with-api-token` (or `PLEXUS_ENABLE_API_TOKEN=true`) only for automation or federation peers ([deploy/DEPLOYMENT.md](deploy/DEPLOYMENT.md#server-api-token)); `APP_REQUIRE_API_TOKEN=true` enforces it for API routes.
- The seed script (`routes/seed.py`) creates a `netadmin` credential with a random password, printed once when it runs - change or remove it after setup.
- License: MIT (`LICENSE`).
