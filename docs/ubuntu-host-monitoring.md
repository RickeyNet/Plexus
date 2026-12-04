# Ubuntu host monitoring

**Settings → System → Ubuntu host monitoring** shows the latest security and
container readings for the server that runs Plexus. It is opt-in and admin-only.
The collector runs on Ubuntu **22.04, 24.04 or 26.04 LTS**, not inside the Plexus
container (which would see its own packages rather than the host's).
To monitor a Plexus server on Debian or another distribution, other Linux
servers, storage (md, ZFS, SMART) or receive operational alerts, see
[Linux server monitoring](linux-server-monitoring.md).

| Check | Reading |
|---|---|
| Ubuntu package CVEs | OpenSCAP evaluates Canonical's release-specific [CVE OVAL feed](https://ubuntu.com/security/oval) against the installed dpkg package versions, including Ubuntu's backported fixes. Findings are ranked by Canonical priority. Unresolved evaluations are shown separately. This covers packages in the feed, not snaps, custom builds, application dependencies or livepatch state. |
| APT updates | A read-only upgrade simulation using the local APT indexes: installed and candidate versions for packages eligible for upgrade, and Ubuntu's reboot-required flag. Packages held back (including by phasing) or needing removals are not counted. The collector shows APT's last periodic refresh when its success stamp exists. It does not refresh the indexes; keep the normal APT refresh timer or your own patch tooling in place. |
| Host configuration | UFW active/inactive and default incoming policy; whether APT is configured for unattended upgrades. This does not verify individual firewall rules, prove timers run successfully, or attest that Docker-published ports are filtered by UFW. |
| Docker containers | Running and stopped containers on the rootful local Docker daemon, including lifecycle state, configured health-check result and restart count. No health check is not the same as healthy. Rootless and remote daemons are not queried. |
| Docker image CVEs | Optional [Trivy](https://trivy.dev/) scan of locally present images referenced by the listed containers. Uses their immutable image IDs, not potentially changed tags. Only CVEs are displayed. It does not scan writable container layers, mounted volumes or runtime configuration. |

Plexus distinguishes missing, stale (older than two hours), and failed reads
from zero findings. The report shows up to 200 packages or containers and the
first 100 CVEs per host or image, with the full counts. Image scanning checks at
most 12 distinct images per report. This is a latest-status view: no device
version history, alert routing, container uptime history or SLA evaluation.
Use [service monitoring](service-monitoring.md) to track Plexus HTTP/TCP uptime
and send alerts independently of these local readings.

## Enable on the Plexus server

Use the files from the same trusted Plexus release as your deployment. Run from
that source tree on the Ubuntu **host**:

```sh
# Ubuntu 24.04 and 26.04 (on 22.04 replace openscap-scanner with libopenscap8)
sudo apt-get install curl openscap-scanner python3-defusedxml
sudo install -D -m 0644 netcontrol/ubuntu_host_monitor.py /usr/local/lib/plexus/ubuntu_host_monitor.py
sudo install -m 0644 deploy/systemd/plexus-host-monitor.service deploy/systemd/plexus-host-monitor.timer /etc/systemd/system/
sudo install -d -o root -g root -m 0700 /var/lib/plexus-host-monitor
sudo install -d -o root -g root -m 0755 /var/lib/plexus-host-monitor/report
sudo systemctl daemon-reload
sudo systemctl enable --now plexus-host-monitor.timer
sudo systemctl start plexus-host-monitor.service
```

Install `ufw` if it is the firewall you use. Installation of the collector
never enables UFW or changes firewall rules; if UFW is absent that check is
unavailable. The first scan can take several minutes. The timer runs about
every 30 minutes, and the collector refreshes the Canonical feed over HTTPS from
`security-metadata.canonical.com` at least every 12 hours while running normally.
A blocked download is surfaced as a CVE collection error after the cache expires.

Copy `deploy/ubuntu-host-monitor.compose.yml` to `docker-compose.override.yml`
next to the Plexus `docker-compose.yml` (or merge its Plexus service settings into
your existing override). If your deployment pins `COMPOSE_FILE`, append the
monitor override to that list instead. Recreate just the Plexus app:

```sh
docker compose up -d --no-deps plexus
sudo journalctl -u plexus-host-monitor.service -n 30
```

The collector needs host privileges to query UFW and Docker. Its report is
published atomically in a root-owned directory. Keep the private parent at
mode `0700`; only the `report` child directory is mounted, read-only. Do not
mount `/var/run/docker.sock` or the host root into Plexus. The web app only
reads `report.json`; neither the UI nor API can start a scan or make changes to
the host. For a non-Compose install, expose only that report directory read-only
to the app user and set `APP_HOST_MONITOR_DIR` to its path.

### Enable image CVEs (optional)

Install a current supported Trivy binary from a trusted source in
`/usr/local/bin` or `/usr/bin`. Enable it with `sudo systemctl edit
plexus-host-monitor.service` and add:

```ini
[Service]
Environment=PLEXUS_HOST_SCAN_IMAGES=1
```

Start the service again to collect the new section. Trivy reads images from
local Docker without pulling newer application images; it needs access to its
configured vulnerability database registries to refresh the scanner database.
On an isolated host without those feeds, failures are reported as missing or
failed scans, not clean results. Remove the service override to turn image
scanning off.

### API and disabling

`GET /api/admin/host-monitor` returns `ok`, `stale`, `not_configured`, `missing`
or `invalid` and includes the last report when readable. Each check has a
separate status. No report is sent to another service or stored in PostgreSQL.

To disable collection, run `sudo systemctl disable --now plexus-host-monitor.timer`,
stop any in-flight `plexus-host-monitor.service`, and remove the Compose override
(or its mount and environment entry). Recreate the Plexus app to detach the
mount. You can then remove the collector files and `/var/lib/plexus-host-monitor`.
