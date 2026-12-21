# Plexus - Network Automation Hub

A Python-first network automation control center inspired by Ansible Tower / AWX, SolarWinds, and Catalyst Center.
Manage device inventories, run automation playbooks, store config templates, and
stream live job output - all through a REST API with WebSocket support.

**Scope (current):** FastAPI backend with playbook runner, WebSocket streaming, SNMP discovery, IPAM, topology, compliance, and digital-twin lab mode.

![The Plexus Dashboard in the Coral theme: a Needs attention banner with three critical alerts above the Active Alerts list, which shows six open alerts, each with its device, message, age and an Acknowledge button.](docs/images/dashboard-coral.png)

*The Dashboard in the Coral theme with sample data: open alerts, critical first, each linking to its device.*

![The Plexus Topology map in the Coral theme: a sample campus of 32 devices drawn as a tree, from an edge firewall and WAN router through two core switches and four distribution switches to twelve access switches, each with its own access point, with the links between them and the extra uplinks that join the core pair to the distribution layer.](docs/images/topology-coral.png)

*The Topology map in the Coral theme with an invented campus of 32 devices and 34 discovered links, laid out as a tree from the edge to the access points.*

![The Plexus Path Trace in the Coral theme: a trace of tcp/443 from 192.0.2.10 to 198.51.100.20 passes through the hops ACC-A1, DIST-SW1, CORE-SW1 and CORE-SW2 and is allowed at every hop, with the reverse trace also allowed, and the whole first hop shown at the bottom of the result panel with its route (a static default route via 10.200.1.2), its link to DIST-SW1 and its in and out interfaces, above a zoomed-out map that does not highlight the path.](docs/images/path-trace-coral.png)

*A completed Path Trace in the Coral theme between two invented endpoints: four hops, each one allowing the traffic, with the reverse direction traced too.*

## Features

- **Inventory and playbooks** - device groups and hosts, Python playbooks, live job output over WebSocket.
- **Configuration management** - config templates, config backups, drift detection and compliance audits.
- **SNMP discovery and IPAM** - find devices on the network and track address space.
- **Topology** - CDP/LLDP map plus Meraki, Cato, Cisco FMC, Palo Alto Panorama, Appgate SDP, OPNsense, AWS, Azure and GCP sources, with path trace across them.
- **Flow collector** - built-in NetFlow / sFlow / IPFIX receiver with traffic summaries.
- **Cloud Visibility** - discovery of AWS accounts, Azure subscriptions and GCP projects and their networks.
- **Software upgrades** - software version inventory, vulnerability alerts and an IOS-XE upgrade tool.
- **Digital-twin lab mode** - rehearse changes against lab copies of devices.
- **Alerting** - alert rules routed to email, PagerDuty, webhook and Microsoft Teams channels.
- **Custom fields and tags** - admin-defined fields and tags on hosts, groups and IPAM prefixes, with filtering, CSV export and an API.
- **Device model** - managed manufacturers, device types, roles and lifecycle statuses on hosts, plus a site, filled in by discovery and used for filtering, bulk edit and export.
- **VRFs and VLANs** - VRF and VLAN records with their devices, ports and subnets, filled from collected data, and every address a device's interfaces carry with its network and VRF, read from the stored running configuration.
- **Intended configuration** - Jinja2 templates and JSON config contexts render each device's intended configuration in a sandbox, compared with its newest backup to show which intended lines the device lacks.
- **Single sign-on** - OpenID Connect sign-in through Entra ID, Okta, Keycloak and other providers, with admin and access-group mapping from the groups claim, next to local, RADIUS, TACACS+ and LDAP passwords. See [docs/sso-oidc.md](docs/sso-oidc.md).
- **Object-level permissions** - access groups can limit their members to selected inventory groups (and their sub-groups), read only or read and write; pages that do not enforce the limit yet are closed to those accounts. See [docs/object-permissions.md](docs/object-permissions.md).
- **AI access** - a read-only MCP endpoint so an AI client such as Claude can query Plexus data for diagnosis and reports, with scoped tokens, secret masking and an audit trail.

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
- [docs/panorama-topology.md](docs/panorama-topology.md) - Palo Alto Panorama in the topology map
- [docs/appgate-topology.md](docs/appgate-topology.md) - Appgate SDP in the topology map
- [docs/opnsense-topology.md](docs/opnsense-topology.md) - OPNsense firewalls in the topology map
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
├── integrations/           # Meraki, Cato, FMC, Panorama, Appgate, OPNsense, AWS, Azure, GCP, path trace, software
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
