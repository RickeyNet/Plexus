# Ubuntu host monitoring

**Settings → System → Ubuntu host monitoring** shows the latest security and
container readings for the server that runs Plexus. It is opt-in and admin-only.
The collector runs on Ubuntu **22.04, 24.04 or 26.04 LTS**, not inside the Plexus
container (which would see its own packages rather than the host's).
To monitor a Plexus server on Debian or another distribution, other Linux
servers, or storage (md, ZFS, SMART), see
[Linux server monitoring](linux-server-monitoring.md).

The collector reports only the host's own state. It downloads nothing: Plexus
downloads the distributions' CVE feeds and assesses the package list the
collector reports ([OS CVE feeds](os-cve-feeds.md)). The one exception is the
optional Docker image scan, where Trivy refreshes its own vulnerability
database.

| Check | Reading |
|---|---|
| Installed packages | The installed dpkg packages with their version, source package and source version (`dpkg-query`), at most 10,000 rows with the real count. The panel shows the count; the list itself is never sent to the browser. |
| Ubuntu package CVEs | Plexus matches the reported packages against Canonical's release-specific CVE data, including Ubuntu's backported fixes ([OS CVE feeds](os-cve-feeds.md)). The panel shows when that feed was downloaded, and distinguishes a feed that is still being downloaded, feed downloads turned off, and an assessment that failed (feed too old, package list cut or unreadable) from a clean result. This covers packages in the feed, not snaps, custom builds, application dependencies or livepatch state. |
| APT updates | A read-only upgrade simulation using the local APT indexes: installed and candidate versions for packages eligible for upgrade, and Ubuntu's reboot-required flag. Packages held back (including by phasing) or needing removals are not counted. The collector shows APT's last periodic refresh when its success stamp exists. It does not refresh the indexes; keep the normal APT refresh timer or your own patch tooling in place. |
| Host configuration | UFW active/inactive and default incoming policy; whether APT is configured for unattended upgrades. This does not verify individual firewall rules, prove timers run successfully, or attest that Docker-published ports are filtered by UFW. |
| Docker containers | Running and stopped containers on the rootful local Docker daemon, including lifecycle state, configured health-check result and restart count. No health check is not the same as healthy. Rootless and remote daemons are not queried. |
| Docker image CVEs | Optional [Trivy](https://trivy.dev/) scan of locally present images referenced by the listed containers. Uses their immutable image IDs, not potentially changed tags. Only CVEs are displayed. It does not scan writable container layers, mounted volumes or runtime configuration. |

Plexus distinguishes missing, stale (older than two hours), and failed reads
from zero findings. The report shows up to 200 package updates or containers and
the first 100 CVEs per host or image, with the full counts. Image scanning checks
at most 12 distinct images per report. Use
[service monitoring](service-monitoring.md) to track Plexus HTTP/TCP uptime and
SLA independently of these readings.

## Alerts and history

Plexus evaluates the report every minute on the server once
**Inventory host of this Plexus server** is set in the panel (add the server to
Inventory first, by its own address). Alerts are raised on that host into
Monitoring alerts and the configured notification channels, and are resolved
when the condition clears; they follow the host's alert suppressions and stay
held while acknowledged. Without that host Plexus keeps no alerts or history for
the report: an alert needs an inventory host.

| Alert | Raised when | Severity |
|---|---|---|
| `host_monitor_report` | Collection is configured and the report is missing, cannot be read or validated, or is older than two hours | Warning |
| `server_cves_critical` | Plexus's assessment finds critical package CVEs | Critical |
| `server_cves_high` | It finds high package CVEs | Warning |
| `server_firewall` | UFW is inactive or allows incoming traffic by default | Warning |
| `server_container` | A Docker container is unhealthy, dead or restarting | Warning |

Only a current report raises or clears the posture alerts; a stale one keeps them
as they were and raises its own warning. A CVE assessment that failed or has not
been made yet never clears an open CVE alert; feed downloads turned off, or no
feed for the release, has nothing to watch. A failed UFW or Docker read never
clears; no UFW installed has nothing to watch. Clearing the host setting, or
turning collection off, resolves every open alert of the report.

Each new report is also kept as metric samples on that host, timed at the
report and labelled `source=host_monitor`: `server_cves_critical`,
`server_cves_high`, `server_cves_medium`, `server_cves_low`,
`server_updates_pending`, `server_reboot_required`, `server_firewall_active`,
`server_containers_running`, `server_containers_stopped` and
`server_containers_unhealthy`. They follow the normal metric retention and
rollups; the panel charts the CVE and update counts over 7 or 30 days, and the
metrics API returns all of them. A failed read leaves a gap, not a zero.

## Enable on the Plexus server

Use the files from the same trusted Plexus release as your deployment. Run from
that source tree on the Ubuntu **host**:

```sh
sudo install -d -o root -g root -m 0755 /usr/local/lib/plexus
sudo install -m 0644 netcontrol/ubuntu_host_monitor.py netcontrol/server_agent_protocol.py /usr/local/lib/plexus/
sudo install -m 0644 deploy/systemd/plexus-host-monitor.service deploy/systemd/plexus-host-monitor.timer /etc/systemd/system/
sudo install -d -o root -g root -m 0700 /var/lib/plexus-host-monitor
sudo install -d -o root -g root -m 0755 /var/lib/plexus-host-monitor/report
sudo systemctl daemon-reload
sudo systemctl enable --now plexus-host-monitor.timer
sudo systemctl start plexus-host-monitor.service
```

The collector needs only Python 3.10 or later (Ubuntu ships it) and the
standard tools of the release; it needs no other package and no network access.
Install `ufw` if it is the firewall you use. Installing the collector never
enables UFW or changes firewall rules; if UFW is absent that check is
unavailable. The timer runs about every 30 minutes. Plexus itself needs
outbound HTTPS to the feed hosts listed in [OS CVE feeds](os-cve-feeds.md).

Copy `deploy/ubuntu-host-monitor.compose.yml` to `docker-compose.override.yml`
next to the Plexus `docker-compose.yml` (or merge its Plexus service settings into
your existing override). If your deployment pins `COMPOSE_FILE`, append the
monitor override to that list instead. Recreate just the Plexus app:

```sh
docker compose up -d --no-deps plexus
sudo journalctl -u plexus-host-monitor.service -n 30
```

The report is published atomically in a root-owned directory. Keep the private
parent at mode `0700`; only the `report` child directory is mounted, read-only.
Do not mount `/var/run/docker.sock` or the host root into Plexus. The web app
only reads `report.json`; neither the UI nor API can start a scan or make
changes to the host. For a non-Compose install, expose only that report
directory read-only to the app user and set `APP_HOST_MONITOR_DIR` to its path.

### Upgrading from an earlier release

Collectors before this release downloaded and evaluated Canonical's feed on the
host. Update Plexus first, then install the new collector files and unit from
the same release (the commands above; the collector now also needs
`server_agent_protocol.py` next to it), run `sudo systemctl daemon-reload` and
start the service once. Until the new collector reports, Plexus shows the CVE
check the old collector made. The old feed cache in
`/var/lib/plexus-host-monitor/cache` can be removed (keep `cache/trivy` if image
scanning is on), and so can OpenSCAP, `python3-defusedxml` and `curl` if nothing
else uses them.

## Least privilege

The unit runs as root because two reads need it: `ufw status` reads the netfilter
rules over netlink (`CAP_NET_ADMIN`, and UFW refuses to run as another user), and
the Docker CLI uses the root-owned `/var/run/docker.sock`. The package readers
(`dpkg-query`, `apt-get -s`, `apt-config`) drop to `nobody` before they run. Root
parses no downloaded data: the collector downloads nothing, and the only parsing
is of local command output with fixed patterns.

The shipped unit keeps everything else out of reach:

- `CapabilityBoundingSet=CAP_NET_ADMIN CAP_SETUID CAP_SETGID` and
  `NoNewPrivileges=true`: no other root capability, not even to read files it
  does not own.
- `IPAddressDeny=any` and `RestrictAddressFamilies=AF_UNIX AF_NETLINK`: no
  network at all, only the Docker socket and netlink.
- `ProtectSystem=strict` (writable: its own state directory only),
  `ProtectHome=true`, `PrivateTmp=true`, `PrivateDevices=true`,
  `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectKernelLogs`,
  `ProtectControlGroups`, `ProtectClock`, `ProtectHostname`,
  `ProtectProc=invisible`, `RestrictNamespaces`, `RestrictRealtime`,
  `RestrictSUIDSGID`, `LockPersonality`, `MemoryDenyWriteExecute`, `RemoveIPC`,
  `KeyringMode=private`, `SystemCallArchitectures=native` and a
  `@system-service` system call filter without `@privileged` and `@resources`
  (setuid calls are allowed for the privilege drop).

UFW is read through the nftables backend of iptables (`iptables-nft`, the
default since Ubuntu 22.04). A host switched to `iptables-legacy` needs raw
sockets, which the unit denies: there the UFW check reads as failed until an
override adds `AF_INET AF_INET6` to `RestrictAddressFamilies` and `CAP_NET_RAW`
to `CapabilityBoundingSet` (`IPAddressDeny=any` still blocks all traffic).

`systemd-analyze security plexus-host-monitor.service` rates it 1.8 (OK); the
unit of earlier releases rated 8.7. Splitting the collector into an
unprivileged service and a root helper was considered and not done: with the
downloads gone, the root process handles only local command output, and a second
unit, user and socket would add install steps without removing a privilege the
two root reads need.

### Enable image CVEs (optional)

Install a current supported Trivy binary from a trusted source in
`/usr/local/bin` or `/usr/bin`. Trivy downloads its vulnerability database, so
image scanning is the one case where the collector's unit needs network access.
Enable it with `sudo systemctl edit plexus-host-monitor.service` and add:

```ini
[Service]
Environment=PLEXUS_HOST_SCAN_IMAGES=1
IPAddressDeny=
RestrictAddressFamilies=
RestrictAddressFamilies=AF_UNIX AF_NETLINK AF_INET AF_INET6
```

The empty assignments reset the shipped lists; the last line allows the address
families Trivy needs to reach its database registries. Start the service again
to collect the new section. Trivy reads images from local Docker without
pulling newer application images. On an isolated host without those registries,
failures are reported as missing or failed scans, not clean results. Remove the
override to turn image scanning off and the network back off.

### API and disabling

`GET /api/admin/host-monitor` returns `ok`, `stale`, `not_configured`, `missing`
or `invalid` and includes the last report when readable, with the package count
(never the package list) and Plexus's CVE assessment in `ubuntu_cves`. Each check
has a separate status. `GET` and `PUT /api/admin/host-monitor/settings` read and
set `host_id`, the inventory host that keeps the report's alerts and history
(`null`: none). The report file itself is not sent to another service or stored
in PostgreSQL; the alerts and samples are.

To disable collection, run `sudo systemctl disable --now plexus-host-monitor.timer`,
stop any in-flight `plexus-host-monitor.service`, and remove the Compose override
(or its mount and environment entry). Recreate the Plexus app to detach the
mount; its open alerts are resolved at the next evaluation. You can then remove
the collector files and `/var/lib/plexus-host-monitor`.
