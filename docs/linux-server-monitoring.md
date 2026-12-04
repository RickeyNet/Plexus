# Linux server monitoring

Plexus can receive health and security reports from inventory servers running
Ubuntu LTS, Debian and Debian-based systems, RHEL, Rocky Linux, Fedora, Arch
Linux (including Omarchy), and health and storage reports from any other
systemd-based Linux.
Unlike a [remote poller](remote-pollers.md), which polls other devices over
SNMP, each Linux agent reads only its own server and pushes to Plexus over
HTTPS. The agent has no listener and receives no commands or credentials from
Plexus. The separate [local Ubuntu collector](ubuntu-host-monitoring.md) still
works and does not require enrollment.

## What is monitored

| Reading | Coverage |
|---|---|
| Health, once per minute | CPU utilization, memory in use, configured mount usage, required systemd service state, and container state, health check and restart count from the rootful local Docker daemon. No Docker health check means unknown health, not healthy. Works on any systemd Linux, including one whose distribution Plexus does not recognise. |
| Storage, once per minute | Linux software RAID (md) arrays from `/proc/mdstat`: state (active, broken, inactive), read-only, level, devices working of total, failed and spare members, and a running resync, recovery, reshape or check with its progress. ZFS pool health (`ONLINE`, `DEGRADED`, `FAULTED`, `OFFLINE`, `REMOVED`, `UNAVAIL`) from `zpool list` when OpenZFS is installed and loaded. Up to 32 arrays and 32 pools. No md driver or no ZFS module shows as not available, never as healthy. |
| SMART, with posture | Overall SMART health (`smartctl --health`) of up to 16 disks found by `smartctl --scan`, when smartmontools is installed. A disk in standby or sleep is skipped rather than spun up (`--nocheck=standby`) and shows as unknown, as does a disk without SMART support or one that could not be read. Failing means smartctl reported the disk failing. Attributes, error logs and self-tests are not read. |
| Ubuntu LTS 22.04, 24.04, 26.04 | APT pending updates and reboot flag, unattended-upgrade configuration, Canonical package CVEs evaluated with OpenSCAP, UFW state and inbound default policy. |
| RHEL and Rocky Linux | DNF pending updates and applicable security advisories (and their CVEs) from the enabled repositories' cached updateinfo. Rocky uses the Rocky repository data, not RHEL version matching. RHEL needs its normal subscription/repository access. |
| Fedora | DNF/DNF5 pending updates and applicable Fedora repository security advisories and CVEs, using the same cached metadata rule. |
| Debian 12 (bookworm) and 13 (trixie) | APT pending updates and reboot flag, unattended-upgrade configuration, and package CVEs from the [Debian Security Tracker](https://security-tracker.debian.org/tracker/) JSON export for the release, matched against installed source package versions with `dpkg --compare-versions`. Includes open issues without a fix in the release (Debian's unimportant issues are shown as negligible) and fixed issues where the installed version is older than the fix. Issues Debian has not yet triaged for the release are counted as not evaluated. Debian's tracker does not rate issues it has not assigned an urgency, so most findings show unknown severity. |
| Debian-based systems | Systems whose `/etc/os-release` has `ID=debian` with a supported `VERSION_ID` and `VERSION_CODENAME` get the Debian row above; Proxmox VE keeps Debian's os-release. What OpenMediaVault and Raspberry Pi OS put in `ID` is not confirmed; whichever it is, the matching rule here applies. Other systems that list `debian` in `ID_LIKE` but not `ubuntu` (for example `ID=raspbian`) get APT pending updates and unattended-upgrade state only; their CVEs show as not assessed, because 32-bit Raspberry Pi OS packages come from the separate Raspbian archive rather than Debian's. Packages a derivative ships from its own repository (Proxmox `pve-*` and `proxmox-*` packages and kernels, Raspberry Pi kernel and firmware packages) are not in Debian's data and are not assessed. Ubuntu derivatives such as Linux Mint are not treated as Debian. |
| Any other systemd Linux | Health, storage, SMART and the heartbeat work as above. Pending updates and package CVEs show **Not assessed on this distribution**, which is neither a failure nor a clean result. The firewall reading still tries firewalld and nftables. |
| Omarchy / Arch | Pending official repository updates using `checkupdates`; CVEs matched with `vercmp` from the [Arch Linux Security Tracker](https://security.archlinux.org/) against native repository packages. Tests only groups with a known affected version, at or above that version and below the published fix, if any. AUR and third-party package coverage is not guaranteed. |
| Firewall | Ubuntu reports UFW. Debian-based systems and Arch report UFW when it is installed. Otherwise firewalld state, active zones and default zone when available. On systems without those tools, the agent reports nftables input-chain policies when possible. This is not a firewall rules audit and does not determine Docker-published port exposure. |
| Docker image CVEs, optional | Trivy scans up to 12 immutable image IDs referenced by the listed containers. No container volumes, secrets, logs or writable layers are submitted. The Docker socket stays on the monitored host. |

Posture runs about every 30 minutes; a report older than two hours is marked
stale. DNF and APT use their existing metadata and do not refresh it; keep
normal package manager refresh jobs enabled. With no recognized DNF security
metadata the CVE check is unavailable, not clean. DNF advisory CVEs cover
security updates reported by the enabled repositories, not all known flaws
without a patch. The Debian tracker export is about 100 MB; the agent downloads it
at most every 12 hours into its state directory and, while matching, holds it in
memory (about 250 MB peak on a test system). The reboot flag is the
presence of `/run/reboot-required`; which Debian packages create it is not
confirmed, so on Debian a false flag is not proof that no reboot is pending. Archive/third-party packages, Snap, livepatch state, and
manually installed software are not assessed. Package/container lists show up
to 200 rows; CVE lists show up to 100 findings per host or image.

### History and alerts

**Settings → Monitoring → Linux server agents → Readings** shows the latest
report, CPU and memory charts, filesystem usage, services, and security
posture. The existing metrics API and rollups also retain `server_cpu_percent`,
`server_memory_percent`, and `server_disk_percent` (label `mount`) by inventory
host. These are separate from the network/SNMP poll series.

Plexus evaluates check-ins every minute on the server. Five built-in warnings
use existing Monitoring alerts, suppression and configured notification
channels, and resolve when the condition recovers:

- No health check-in for five minutes, including for an enrolled agent that never checked in.
- Any configured filesystem reaches 90% used.
- A required systemd service is inactive, failed, or missing.
- A Docker container is unhealthy, dead, or restarting. Intentionally exited containers do not alert.
- Storage: an md array is degraded, has a failed member, or is broken or inactive; a ZFS pool is not
  `ONLINE`; or a disk reports failing SMART health (from a posture report no older than two hours).
  It clears only when the md, ZFS and SMART reads all completed with no problem. A missing tool
  (no md driver, no ZFS, no smartmontools) counts as nothing to watch; a failed read, a stale
  posture report or an agent too old to send storage readings keeps the warning open.

Failed or absent reads do not clear an existing warning for the same condition.
Revoking an agent resolves all five.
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
   The agent and the Plexus server must come from the same release: copy the three
   agent files below from the release your Plexus server runs, and update them
   when you upgrade Plexus. A newer server accepts reports from older agents.
   It requires Python **3.10+**, systemd and the platform package manager. On RHEL/Rocky
   8/9, install `python3.11` if `/usr/bin/python3` is older than 3.10 and use the
   systemd override below. For Ubuntu CVEs install `curl`, `python3-defusedxml`,
   and `openscap-scanner` (`libopenscap8` on 22.04). For Debian CVEs install
   `curl` (Debian 12 and 13 ship Python 3.11 and 3.13). For Omarchy install `curl`
   and `pacman-contrib` (provides `checkupdates`). For SMART disk health install
   `smartmontools`. ZFS pools are read when OpenZFS is already installed. Docker and Trivy
   are optional.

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
or container. Storage reads are read-only: `/proc/mdstat`, `zpool list` and
`smartctl --health`, which needs the raw disk devices, so the unit leaves `/dev`
visible (no `PrivateDevices=`). Enable `scan_images` only after installing a trusted Trivy binary;
its vulnerability database may require outbound HTTPS. Data stays between the
host and Plexus; the scanners download vendor feed/database data separately.

### The Plexus server and home servers

The server that runs Plexus can be enrolled like any other server: add it to
Inventory (by its own address) and install the agent on the host, not inside the
Plexus container. On Ubuntu, the agent and the
[local Ubuntu collector](ubuntu-host-monitoring.md) can run side by side.

An application such as a media server is watched through what it runs as: list
its systemd unit (for example `jellyfin.service`) in `services`, or run it in
Docker, where its container state, health check and restarts are read. A NAS
needs only the agent plus `smartmontools`; its md arrays and ZFS pools are read
without configuration.

To turn off reporting, disable both timers, stop any running agent services,
and revoke the agent in Plexus. Revoking removes the latest report and clears
agent alerts; previously stored metric samples follow normal monitoring retention.
