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

The agent reports only its own server's state and downloads no vulnerability
data. On APT and pacman systems it reports the installed packages, and Plexus
assesses them against the distribution's CVE feed, which Plexus downloads
([OS CVE feeds](os-cve-feeds.md)); Plexus then needs outbound HTTPS to the feed
hosts listed there. DNF hosts read their security advisories from the
repository metadata already on the host. The one exception is the optional
Docker image scan, where Trivy refreshes its own vulnerability database.

## What is monitored

| Reading | Coverage |
|---|---|
| Health, once per minute | CPU utilization, memory in use, configured mount usage, required systemd service state, and container state, health check and restart count from the rootful local Docker daemon. No Docker health check means unknown health, not healthy. Works on any systemd Linux, including one whose distribution Plexus does not recognise. |
| Storage, once per minute | Linux software RAID (md) arrays from `/proc/mdstat`: state (active, broken, inactive), read-only, level, devices working of total, failed and spare members, and a running resync, recovery, reshape or check with its progress. ZFS pool health (`ONLINE`, `DEGRADED`, `FAULTED`, `OFFLINE`, `REMOVED`, `UNAVAIL`) from `zpool list` when OpenZFS is installed and loaded. Up to 32 arrays and 32 pools. No md driver or no ZFS module shows as not available, never as healthy. |
| SMART, with posture | Overall SMART health (`smartctl --health`) of up to 16 disks found by `smartctl --scan`, when smartmontools is installed. A disk in standby or sleep is skipped rather than spun up (`--nocheck=standby`) and shows as unknown, as does a disk without SMART support or one that could not be read. Failing means smartctl reported the disk failing. Attributes, error logs and self-tests are not read. |
| Installed packages, with posture | On Ubuntu, Debian and Debian-based systems the installed dpkg packages with their version, source package and source version; on Arch the native packages and versions (`pacman -Qn`). At most 10,000 rows, with the real count. Plexus keeps the list apart from the rest of the report, uses it only to assess CVEs, and shows only the count. |
| Ubuntu LTS 22.04, 24.04, 26.04 | APT pending updates and reboot flag, unattended-upgrade configuration, UFW state and inbound default policy. Package CVEs: Plexus matches the reported packages against Canonical's release-specific CVE data ([OS CVE feeds](os-cve-feeds.md)). |
| RHEL and Rocky Linux | DNF pending updates and applicable security advisories (and their CVEs) from the enabled repositories' cached updateinfo. Rocky uses the Rocky repository data, not RHEL version matching. RHEL needs its normal subscription/repository access. |
| Fedora | DNF/DNF5 pending updates and applicable Fedora repository security advisories and CVEs, using the same cached metadata rule. |
| Debian 12 (bookworm) and 13 (trixie) | APT pending updates and reboot flag, unattended-upgrade configuration. Package CVEs: Plexus matches the reported source package versions against the [Debian Security Tracker](https://security-tracker.debian.org/tracker/) data for the release ([OS CVE feeds](os-cve-feeds.md) describes how issues are counted and rated). |
| Debian-based systems | Systems whose `/etc/os-release` has `ID=debian` with a supported `VERSION_ID` and `VERSION_CODENAME` get the Debian row above; Proxmox VE keeps Debian's os-release. What OpenMediaVault and Raspberry Pi OS put in `ID` is not confirmed; whichever it is, the matching rule here applies. Other systems that list `debian` in `ID_LIKE` but not `ubuntu` (for example `ID=raspbian`) report APT pending updates, unattended-upgrade state and their packages; Plexus shows their CVEs as not assessed when no feed covers that `ID` and release (32-bit Raspberry Pi OS packages come from the separate Raspbian archive rather than Debian's). Packages a derivative ships from its own repository (Proxmox `pve-*` and `proxmox-*` packages and kernels, Raspberry Pi kernel and firmware packages) are not in Debian's data and are not assessed. Ubuntu derivatives such as Linux Mint are not treated as Debian. |
| Any other systemd Linux | Health, storage, SMART and the heartbeat work as above. Pending updates and package CVEs show **Not assessed on this distribution**, which is neither a failure nor a clean result. The firewall reading still tries firewalld and nftables. |
| Omarchy / Arch | Pending official repository updates using `checkupdates`. Package CVEs: Plexus matches the reported native packages against the [Arch Linux Security Tracker](https://security.archlinux.org/) data ([OS CVE feeds](os-cve-feeds.md)). AUR and other foreign packages are not reported and not assessed. |
| Firewall | Ubuntu reports UFW. Debian-based systems and Arch report UFW when it is installed. Otherwise firewalld state, active zones and default zone when available. On systems without those tools, the agent reports nftables input-chain policies when possible. This is not a firewall rules audit and does not determine Docker-published port exposure. |
| Docker image CVEs, optional | Trivy scans up to 12 immutable image IDs referenced by the listed containers. No container volumes, secrets, logs or writable layers are submitted. The Docker socket stays on the monitored host. |

Posture runs about every 30 minutes; a report older than two hours is marked
stale. DNF and APT use their existing metadata and do not refresh it; keep
normal package manager refresh jobs enabled. With no recognized DNF security
metadata the CVE check is unavailable, not clean. DNF advisory CVEs cover
security updates reported by the enabled repositories, not all known flaws
without a patch. A CVE check Plexus makes from a package list is assessed when
the readings are opened and on each evaluation, against the feed Plexus last
downloaded; the readings show when, and distinguish a feed still being
downloaded, feed downloads turned off, and a failed assessment (feed too old,
package list cut or unreadable) from a clean result. The reboot flag is the
presence of `/run/reboot-required`; which Debian packages create it is not
confirmed, so on Debian a false flag is not proof that no reboot is pending. Archive/third-party packages, Snap, livepatch state, and
manually installed software are not assessed. Package/container lists show up
to 200 rows; CVE lists show up to 100 findings per host or image.

### History and alerts

**Settings → Monitoring → Server agents → Readings** shows the latest
report, CPU and memory charts, filesystem usage, services, security posture and
a posture history chart (critical and high CVEs, pending updates). The existing
metrics API and rollups also retain `server_cpu_percent`,
`server_memory_percent`, and `server_disk_percent` (label `mount`) by inventory
host. Each posture report adds one sample, timed at the report and labelled
`source=agent`, of `server_cves_critical`, `server_cves_high`,
`server_cves_medium`, `server_cves_low` (from a completed CVE check),
`server_updates_pending`, `server_reboot_required`, `server_firewall_active`,
`server_containers_running`, `server_containers_stopped` and
`server_containers_unhealthy`; a failed read leaves a gap, not a zero. These are
separate from the network/SNMP poll series.

Plexus evaluates check-ins every minute on the server. These built-in alerts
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
- Package CVEs, from a posture report no older than two hours: critical findings raise a critical
  alert (`server_cves_critical`), high findings a warning (`server_cves_high`). A failed or not yet
  made assessment (feed too old, package list cut, feed not downloaded yet) keeps an open alert open;
  feed downloads turned off or no feed for the distribution has nothing to watch.
- Firewall (`server_firewall`), from the same fresh posture report: UFW or firewalld inactive, or a
  default incoming policy of allow. nftables input-chain policies alone are not judged.

Failed or absent reads do not clear an existing warning for the same condition.
Revoking an agent resolves all of them.
The heartbeat warns about missing agent telemetry; it does not replace ICMP
host availability or contribute to SLA uptime. Use an inventory ping poll or a
[synthetic probe](service-monitoring.md) for uptime and SLA measurement. Package
CVEs alert as above; they do not feed the network firmware tracker.

## Enroll a server

1. Add the server to **Inventory**. It can use ICMP-only monitoring or have no
   Plexus-initiated polls if it should only push reports.
2. Open **Settings → Monitoring → Server agents**, choose **Enroll a server**,
   select the host, leave **Operating system** set to **Linux**,
   and choose **Enroll**. Copy the credential shown once. It can submit for
   that host only, cannot read Plexus data, and cannot authenticate to other
   APIs. Rotate it if lost or revoke it when decommissioning a host.
3. Install the agent from the same trusted Plexus source release on the monitored host.
   The agent and the Plexus server must come from the same release: copy the three
   agent files below from the release your Plexus server runs, and update them
   when you upgrade Plexus: update Plexus first, then copy the new agent files and
   unit. A newer server accepts reports from older agents and shows the CVE check
   they made themselves until the new agent reports.
   It requires Python **3.10+**, systemd and the platform package manager. On RHEL/Rocky
   8/9, install `python3.11` if `/usr/bin/python3` is older than 3.10 and use the
   systemd override below. Ubuntu and Debian need no extra package (Debian 12 and
   13 ship Python 3.11 and 3.13). For Omarchy install `pacman-contrib` (provides
   `checkupdates`). For SMART disk health install `smartmontools`. ZFS pools are
   read when OpenZFS is already installed. Docker and Trivy are optional. Agents of
   earlier releases needed `curl`, OpenSCAP and `python3-defusedxml` for the CVE
   feeds; after the upgrade they can be removed if nothing else uses them, and so
   can the feed cache in `/var/lib/plexus-server-agent`.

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
an environment HTTP proxy. The firewall, Docker, SMART and zpool reads need local
privilege, so the shipped systemd service runs as root, limited to the
capabilities those reads need (`CAP_NET_ADMIN`, `CAP_SYS_RAWIO`, `CAP_SYS_ADMIN`,
`CAP_DAC_READ_SEARCH`, and `CAP_SETUID` / `CAP_SETGID` to run `dpkg-query`,
`apt-get -s`, `apt-config` and `pacman -Q` as `nobody`), with read-only system
paths apart from its private state directory and the DNF4 metadata cache
(needed for its cache lock), no home directories, its own `/tmp`, IPv4, IPv6,
netlink and local sockets only, and the kernel tunables, modules, logs, control
groups, namespaces, personality and writable-executable memory locked down
(`systemd-analyze security` rates it 3.5, earlier releases 8.8). Storage reads
are read-only: `/proc/mdstat`, `zpool list` and `smartctl --health`, which needs
the raw disk devices, so the unit leaves `/dev` visible (no `PrivateDevices=`,
`DevicePolicy=` or `ProtectClock=`). It never installs a package, opens a port,
changes firewall rules, or restarts a service or container. To pin its
connections to Plexus, add `IPAddressDeny=any` and `IPAddressAllow=` with the
Plexus address in a `systemctl edit` override (on Arch, `checkupdates` also needs
the mirrors). Enable `scan_images` only after installing a trusted Trivy binary;
its vulnerability database requires outbound HTTPS, the one case where the agent
host downloads vulnerability data. Otherwise data stays between the host and
Plexus.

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
