# Linux server monitoring

Plexus can receive health and security reports from inventory servers running
Ubuntu LTS, RHEL, Rocky Linux, Fedora, or Arch Linux (including Omarchy).
Unlike a [remote poller](remote-pollers.md), which polls other devices over
SNMP, each Linux agent reads only its own server and pushes to Plexus over
HTTPS. The agent has no listener and receives no commands or credentials from
Plexus. The separate [local Ubuntu collector](ubuntu-host-monitoring.md) still
works and does not require enrollment.

## What is monitored

| Reading | Coverage |
|---|---|
| Health, once per minute | CPU utilization, memory in use, configured mount usage, required systemd service state, and container state, health check and restart count from the rootful local Docker daemon. No Docker health check means unknown health, not healthy. |
| Ubuntu LTS 22.04, 24.04, 26.04 | APT pending updates and reboot flag, unattended-upgrade configuration, Canonical package CVEs evaluated with OpenSCAP, UFW state and inbound default policy. |
| RHEL and Rocky Linux | DNF pending updates and applicable security advisories (and their CVEs) from the enabled repositories' cached updateinfo. Rocky uses the Rocky repository data, not RHEL version matching. RHEL needs its normal subscription/repository access. |
| Fedora | DNF/DNF5 pending updates and applicable Fedora repository security advisories and CVEs, using the same cached metadata rule. |
| Omarchy / Arch | Pending official repository updates using `checkupdates`; CVEs matched with `vercmp` from the [Arch Linux Security Tracker](https://security.archlinux.org/) against native repository packages. Tests only groups with a known affected version, at or above that version and below the published fix, if any. AUR and third-party package coverage is not guaranteed. |
| RPM systems and Arch firewall | firewalld state, active zones and default zone when available; Arch also supports UFW. On systems without those tools, the agent reports nftables input-chain policies when possible. This is not a firewall rules audit and does not determine Docker-published port exposure. |
| Docker image CVEs, optional | Trivy scans up to 12 immutable image IDs referenced by the listed containers. No container volumes, secrets, logs or writable layers are submitted. The Docker socket stays on the monitored host. |

Posture runs about every 30 minutes; a report older than two hours is marked
stale. DNF and APT use their existing metadata and do not refresh it; keep
normal package manager refresh jobs enabled. With no recognized DNF security
metadata the CVE check is unavailable, not clean. DNF advisory CVEs cover
security updates reported by the enabled repositories, not all known flaws
without a patch. Archive/third-party packages, Snap, livepatch state, and
manually installed software are not assessed. Package/container lists show up
to 200 rows; CVE lists show up to 100 findings per host or image.

### History and alerts

**Settings → Monitoring → Linux server agents → Readings** shows the latest
report, CPU and memory charts, filesystem usage, services, and security
posture. The existing metrics API and rollups also retain `server_cpu_percent`,
`server_memory_percent`, and `server_disk_percent` (label `mount`) by inventory
host. These are separate from the network/SNMP poll series.

Plexus evaluates check-ins every minute on the server. Four built-in warnings
use existing Monitoring alerts, suppression and configured notification
channels, and resolve when the condition recovers:

- No health check-in for five minutes, including for an enrolled agent that never checked in.
- Any configured filesystem reaches 90% used.
- A required systemd service is inactive, failed, or missing.
- A Docker container is unhealthy, dead, or restarting. Intentionally exited containers do not alert.

Failed or absent reads do not clear an existing warning for the same condition.
The heartbeat warns about missing agent telemetry; it does not replace ICMP
host availability or contribute to SLA uptime. Use an inventory ping poll or a
[synthetic probe](service-monitoring.md) for uptime and SLA measurement. The
agent does not evaluate package CVEs into the network firmware tracker or
notify on them; they remain latest posture findings.

## Enroll a server

1. Add the server to **Inventory**. It can use ICMP-only monitoring or have no
   Plexus-initiated polls if it should only push reports.
2. Open **Settings → Monitoring → Linux server agents**, select the host,
   and choose **Enroll**. Copy the credential shown once. It can submit for
   that host only, cannot read Plexus data, and cannot authenticate to other
   APIs. Rotate it if lost or revoke it when decommissioning a host.
3. Install the agent from the same trusted Plexus source release on the monitored host.
   It requires Python **3.10+**, systemd and the platform package manager. On RHEL/Rocky
   8/9, install `python3.11` if `/usr/bin/python3` is older than 3.10 and use the
   systemd override below. For Ubuntu CVEs install `curl`, `python3-defusedxml`,
   and `openscap-scanner` (`libopenscap8` on 22.04). For Omarchy install `curl`
   and `pacman-contrib` (provides `checkupdates`). Docker and Trivy are optional.

   ```sh
   sudo install -d -o root -g root -m 0755 /usr/local/lib/plexus
   sudo install -m 0644 netcontrol/server_health_agent.py netcontrol/server_agent_protocol.py netcontrol/ubuntu_host_monitor.py /usr/local/lib/plexus/
   sudo install -m 0644 deploy/systemd/plexus-server-agent@.service deploy/systemd/plexus-server-health.timer deploy/systemd/plexus-server-posture.timer /etc/systemd/system/
   sudo install -o root -g root -m 0600 /dev/null /etc/plexus-server-agent.json
   sudoedit /etc/plexus-server-agent.json
   ```

   Run the `install ... /dev/null` command only on first setup. Enter this JSON
   in the file, replacing the server and token. Only list `.service` units that
   should remain active. `mounts` expects actual mountpoints, not arbitrary
   directories. A private CA can be specified as an absolute `ca_file` path.

   ```json
   {
     "server": "https://plexus.example.net",
     "token": "paste-the-server-agent-token-here",
     "services": ["sshd.service"],
     "mounts": ["/"],
     "scan_images": false
   }
   ```

   If needed, run `sudo systemctl edit plexus-server-agent@.service` to use a
   different supported interpreter:

   ```ini
   [Service]
   ExecStart=
   ExecStart=/usr/bin/python3.11 -E -s /usr/local/lib/plexus/server_health_agent.py %i
   ```

4. Start reporting:

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now plexus-server-health.timer plexus-server-posture.timer
   sudo systemctl start plexus-server-agent@health.service
   sudo systemctl start --no-block plexus-server-agent@posture.service
   sudo journalctl -u 'plexus-server-agent@*.service' -n 30
   ```

The agent validates the server certificate and does not follow redirects or use
an environment HTTP proxy. UFW and Docker reads need local privilege, so the
shipped systemd service runs as root with read-only system paths, apart from
its private state directory and the DNF4 metadata cache (needed for its cache
lock). It never
installs a package, opens a port, changes firewall rules, or restarts a service
or container. Enable `scan_images` only after installing a trusted Trivy binary;
its vulnerability database may require outbound HTTPS. Data stays between the
host and Plexus; the scanners download vendor feed/database data separately.

To turn off reporting, disable both timers, stop any running agent services,
and revoke the agent in Plexus. Revoking removes the latest report and clears
agent alerts; previously stored metric samples follow normal monitoring retention.
