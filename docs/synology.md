# Synology NAS (DSM)

Plexus monitors a Synology NAS running DiskStation Manager (DSM) over SNMP,
without an agent. DSM answers the standard MIBs (HOST-RESOURCES, UCD-SNMP,
IF-MIB) and Synology's own MIBs under the enterprise subtree
`1.3.6.1.4.1.6574`, and Plexus reads the system, disk, storage, expansion
unit and High Availability state from them in every monitoring poll.

| Device type | SNMP | SSH | Examples |
|---|---|---|---|
| `synology_dsm` (Synology NAS (DSM)) | Yes | **Not used** | DiskStation / RackStation / FlashStation models on DSM 6.2.4 or later |

DSM can run an SSH server, but nothing Plexus runs over SSH applies to a NAS
(there are no routes, VLANs, neighbors or a network running configuration to
back up), so the type has no SSH driver: jobs, deployments, configuration
backups, drift, compliance, inventory collection, the Upgrades tool and the
SSH part of the monitoring poll skip it, the same as the APC UPS and the
SNMP-only Netgear and Aruba Instant On switches. DSM is updated from its own
Control Panel; Plexus only shows the version and whether an update is
available.

Every object identifier and value below is from Synology's
[DSM SNMP MIB Guide](https://global.download.synology.com/download/Document/Software/DeveloperGuide/Firmware/DSM/All/enu/Synology_DiskStation_MIB_Guide.pdf)
(last updated Nov 17, 2026) and the MIB files Synology publishes with it
([Synology_MIB_File.zip](https://global.download.synology.com/download/Document/Software/DeveloperGuide/Firmware/DSM/All/enu/Synology_MIB_File.zip)).
**None of it has been run against a live NAS**: the readings are tested
with invented rows shaped as the guide defines them.

## Adding a NAS

1. In DSM, open **Control Panel > Terminal & SNMP > SNMP** and tick
   **Enable SNMP service** (Synology Knowledge Center, *SNMP*):
   - **SNMPv3** (recommended): tick *SNMPv3 service*, enter a user name and
     password and choose the authentication protocol; tick *Enable SNMP
     privacy*, choose the privacy protocol and enter its password. Click
     *Apply*.
   - **SNMPv1 / SNMPv2c**: tick *SNMPv1, SNMPv2c service*, enter a community
     name and click *Apply*. Use SNMPv2c in the Plexus profile, not v1;
     do not leave `public` in use.
   Plexus only reads. The guide says to "use SNMPv2c to obtain the complete
   Synology OID information" (the volume sizes are Counter64, which SNMPv1
   cannot carry); SNMPv3 also carries them.
2. Allow UDP 161 from the Plexus server in DSM's firewall (*Control Panel >
   Security > Firewall*) if it is on.
3. In Plexus, add the NAS in Inventory with the device type **Synology NAS
   (DSM, SNMP only)** and give its group or the host an SNMP profile with the
   same version and credentials. Discovery recognises a NAS by Synology's
   subtree: DSM's system description names only Linux, so the identity GET
   of every device also asks for SYNOLOGY-SYSTEM-MIB `modelName`,
   `serialNumber` and `version` (one request; any other device answers "no
   such object"). A device whose description names no other platform and
   that answers `modelName` is added as `synology_dsm` with that model,
   serial and DSM version.

## What Plexus collects

Each monitoring poll reads, as for any Linux SNMP host: ICMP latency and
loss, uptime (`sysUpTime`), CPU (`hrProcessorLoad`) and memory
(`hrStorageUsed` / `hrStorageSize`) through the generic HOST-RESOURCES
read, and the interfaces (IF-MIB). Synology's own `cpuUtilization` /
`memUtilization` objects are not read again.

Then one GET of these SYNOLOGY-SYSTEM-MIB and SYNOLOGY-SHA-MIB scalars
(the `.0` instance of each):

| Value | Object | OID | Values (guide) |
|---|---|---|---|
| System status | `systemStatus` | `1.3.6.1.4.1.6574.1.1` | Normal (1), Failed (2): system partition |
| System temperature (°C) | `temperature` | `1.3.6.1.4.1.6574.1.2` | Integer, degrees Celsius (MIB text) |
| Power supplies | `powerStatus` | `1.3.6.1.4.1.6574.1.3` | Normal (1), Failed (2) |
| System fan | `systemFanStatus` | `1.3.6.1.4.1.6574.1.4.1` | Normal (1), Failed (2) |
| CPU fan | `cpuFanStatus` | `1.3.6.1.4.1.6574.1.4.2` | Normal (1), Failed (2) |
| Model | `modelName` | `1.3.6.1.4.1.6574.1.5.1` | String |
| Serial | `serialNumber` | `1.3.6.1.4.1.6574.1.5.2` | String |
| DSM version | `version` | `1.3.6.1.4.1.6574.1.5.3` | String (format not documented, see below) |
| Update available | `upgradeAvailable` | `1.3.6.1.4.1.6574.1.5.4` | Available (1), Unavailable (2: up to date), Connecting (3), Disconnected (4: no connection to the update server), Others (5: upgrading or downloading) |
| Thermal status | `thermalStatus` | `1.3.6.1.4.1.6574.1.8` | Normal (1), Failed (2) |
| HA cluster status | `clusterStatus` | `1.3.6.1.4.1.6574.106.5` | normal (0), warning (1), critical (2), upgrading (3), processing (4) |
| HA heartbeat | `heartbeatStatus` | `1.3.6.1.4.1.6574.106.6` | normal (0), abnormal (1), disconnected (2), empty (3: no passive server) |

And one walk of each table:

| Table | Entry OID | Columns read |
|---|---|---|
| SYNOLOGY-DISK-MIB `diskTable` | `1.3.6.1.4.1.6574.2.1.1` | `diskModel` (.3), `diskType` (.4), `diskStatus` (.5), `diskTemperature` (.6, °C), `diskRole` (.7), `diskRetry` (.8), `diskBadSector` (.9), `diskIdentifyFail` (.10), `diskRemainLife` (.11), `diskName` (.12), `diskHealthStatus` (.13) |
| SYNOLOGY-RAID-MIB `raidTable` | `1.3.6.1.4.1.6574.3.1.1` | `raidName` (.2), `raidStatus` (.3), `raidFreeSize` (.4, bytes), `raidTotalSize` (.5, bytes), `raidHotspareCnt` (.6), `raidSummary` (.7, DSM Enterprise) |
| SYNOLOGY-EBOX-MIB `eboxTable` | `1.3.6.1.4.1.6574.105.1.1` | `eboxModel` (.2), `eboxPower` (.3), `eboxRedundantPower` (.4) |

A table walk that does not run to its end (a timeout) counts as not read:
its alerts are neither raised from part of it nor cleared. A NAS that
answered none of the generic walks is not asked for the Synology objects;
one that answers none of them logs `monitoring: no NAS state read from
<host> over SNMP` on the server.

### How each value is classed

Every value the guide lists is put in one class: **ok**, **degraded**
(warning alert), **failed** (critical alert), **operator task** (no alert:
the item is being repaired, expanded, scrubbed, upgraded), **not in use**
(no alert) or **unknown** (a value the guide does not list). An item in an
operator task or an unknown state neither raises nor clears its alert: a
degraded pool that is being repaired keeps its open alert until it reads
normal.

| Object | ok | degraded | failed | operator task | not in use |
|---|---|---|---|---|---|
| `systemStatus`, `powerStatus`, fans, `thermalStatus` | Normal | | Failed | | |
| `diskStatus` (Table 3-4) | Normal | System partition failed (4), Disconnect (6) | Crashed (5) | | Initialized (2), Not initialized (3) |
| `diskHealthStatus` (Table 3-6) | Normal | Warning (2) | Critical (3), Failing (4) | | |
| `diskRole` (Table 3-5) | data, hotspare, ssd_cache, cache | unknown ("an error occurred") | | | none |
| `raidStatus` (Table 3-8) | Normal (1) | Degrade (11) | Crashed (12) | Repairing (2) to Canceling (10), DataScrubbing (13) to RaidMigrateSHR1ToSHR2 (20) | |
| `raidSummary` (Table 3-9) | Healthy (1) | Degraded (4), Abnormal (5), Unknown (0: not responding) | Crashed (2), Read only (3) | Locked (6), Repairing (7), Processing (8), Updating drive firmware (9) | |
| `eboxPower` (Table 3-18) | Normal (1) | Poor (2) | Disconnection (3) | | |
| `eboxRedundantPower` | Normal (1) | Poor (2), Disconnection (3) | | | |
| `clusterStatus` (Table 3-20) | normal (0) | warning (1) | critical (2) | upgrading (3), processing (4) | |
| `heartbeatStatus` (Table 3-21) | normal (0) | abnormal (1) | disconnected (2) | | empty (3) |

`raidStatus` 21 (RaidUnknownStatus) is unknown. When a row has
`raidSummary` (DSM Enterprise) it is judged by it instead of `raidStatus`,
as the guide says. Choices that are Plexus's, not Synology's: *Failing* is
put with *Critical* (the guide lists it after *Critical*, but describes it
as "the drive health is degrading"); a redundant supply that is not
connected is degraded, the unit's main supply failed.

Where it goes:

- **Device page** (Monitoring > a device): a *NAS status* card with the
  system, power, fan and thermal state, the system temperature, the number
  of disks and those with a problem, the hottest disk, each volume and
  storage pool with its state and use, the HA cluster when there is one,
  and the model, serial, DSM version and update state. The *Overview*
  charts keep CPU and memory.
- **History**: `synology_temperature_c` (system), `synology_disk_temperature_c`
  (label `disk`), `synology_volume_used_pct` (label `volume`, every RAID
  row), `synology_disks_problem` and `synology_storage_problem` (the disks
  and storage items degraded or failed) are metric samples, rolled up
  hourly and daily like CPU and memory, so they outlive the raw-poll
  retention. The newest state is kept per host
  (`GET /api/monitoring/hosts/{host_id}/vendor-status`, kind
  `synology_dsm`).
- **Host fields**: the model, serial and DSM version as the host's software
  version.
- **Role**: a `synology_dsm` host is in the `server` device category, so the
  Topology map draws it with the server icon. A role set by hand is kept.
- **Availability and SLA**: the host is up while it answers the poll,
  through the same pipeline as every inventory host (transitions, uptime %,
  latency, loss, SLA targets evaluated on the server).

## Alerts

Raised on the server by the monitoring poll into the monitoring alerts and
the notification channels, once per condition and host (deduplicated like
the other built-in checks), resolved when a poll that read the objects no
longer finds the condition, and suppressible per metric (Monitoring >
Suppressions). A poll that read nothing raises and resolves nothing.

| Alert metric | Raised when | Severity |
|---|---|---|
| `synology_system` | `systemStatus` Failed (system partition) | Critical |
| `synology_power` | `powerStatus` Failed (a power supply failed) | Critical |
| `synology_fan` | `systemFanStatus` or `cpuFanStatus` Failed | Critical |
| `synology_thermal` | `thermalStatus` Failed | Critical |
| `synology_temperature` | System temperature 60 °C or more | Warning from 60 °C, critical from 70 °C |
| `synology_disk` | A disk degraded or failed by status, health or role (table above) | Critical when any is failed, else warning |
| `synology_disk_bad_sectors` | A disk reports bad sectors (`diskBadSector` above 0) | Warning |
| `synology_disk_temperature` | A disk at 55 °C or more | Warning from 55 °C, critical from 60 °C |
| `synology_storage` | A volume, storage pool or dual pool degraded or failed; or `raidHotspareCnt` below 0 (an error, per the guide) | Critical when any is failed, else warning |
| `synology_volume_full` | A volume 90 % used or more | Warning from 90 %, critical from 95 % (the file system levels the OPNsense health uses) |
| `synology_expansion_power` | An expansion unit's power poor or disconnected | Critical when the main supply is disconnected, else warning |
| `synology_ha` | HA cluster warning / critical, or heartbeat abnormal / disconnected | Critical when critical or disconnected, else warning |

The temperature levels are Plexus defaults (`SYSTEM_TEMPERATURE_C`,
`DISK_TEMPERATURE_C` in `netcontrol/integrations/synology/snmp.py`), not
Synology figures: the guide gives none, DSM's own verdict is
`thermalStatus` (its own alert), and hard drives are commonly rated for
60 °C in operation. Bad sectors are an alert of their own so that a drive
with a few remapped sectors can be suppressed without hiding a crash.

`raidTable` has no column that tells a volume from a storage pool. The
volume-full alert takes the rows whose name contains "volume" (DSM's
Storage Manager names them *Volume 1*, *Storage Pool 1*); a storage pool
fully allocated to its volumes is not "full". This naming is not
documented in the guide and has not been checked against a live NAS.

Alert rules can use `synology_temperature_c`, `synology_disk_temperature_c`
(the hottest disk), `synology_volume_used_pct` (the fullest volume),
`synology_disks_problem` and `synology_storage_problem`, for example
*volume use above 80 %*.

## Software versions and advisories

The software tracker lists the host under the platform **Synology DSM**
(`dsm`). SYNOLOGY-SYSTEM-MIB documents `version` only as "The version of
this DSM", not its format. Plexus reads the version, build and update
number written the way Synology's release notes (`7.2.1-69057 Update 5`)
and security advisories (`7.2.1-69057-5`) write them, with or without a
leading `DSM`, and tracks them as `7.2.1-69057-5`, so releases order by
version, then build, then update. How a live NAS spells the string has not
been checked.

Advisories are entered by hand or imported (Software > Advisories), with
affected versions in the same form (`<7.2.1-69057-6`). Synology publishes
its Product Security Advisories (Synology-SA) as web pages and an RSS feed
(`https://www.synology.com/api/rssfeed/security/en-global`); the feed
items carry the advisory id, title and a free-text description with CVE
ids, but no affected or fixed versions (those are only in the HTML of
each advisory page), and Synology publishes no CSAF or other
version-matched feed. So there is no synced advisory source: this is a
documented gap in [vendor-monitoring-coverage.md](vendor-monitoring-coverage.md).

## Limits

- Not run against a live NAS: every reading is tested with invented rows
  shaped as the MIB guide defines them.
- DSM sends no SNMP traps (the guide: "DSM does not support SNMP traps"), so
  a fault is seen at the next poll (the monitoring interval, 300 s by
  default). DSM's syslog messages have no built-in rules.
- Not read: SYNOLOGY-SMART-MIB (per-attribute SMART values, one row per
  attribute and drive; `diskHealthStatus` is DSM's verdict on them),
  SYNOLOGY-STORAGEIO-MIB and SYNOLOGY-SPACEIO-MIB (per-disk and per-volume
  I/O counters and latency), SYNOLOGY-FLASHCACHE-MIB (SSD cache hit rates),
  SYNOLOGY-ISCSILUN-MIB / ISCSITarget / NVMeoF (LUN throughput and latency),
  SYNOLOGY-SERVICES-MIB, SMB and NFS (users and operations per service),
  SYNOLOGY-UPS-MIB (a UPS on the NAS's USB port: the guide gives a partial
  table with string and float values; monitor the UPS itself instead),
  SYNOLOGY-GPUINFO-MIB, CAM and MailPlus.
- `diskRemainLife` is shown on the state but not alerted: the guide gives no
  unit. `diskSerialNumber` (DSM Enterprise, typed Integer in the guide) and
  `controllerNumber` are not read.
- The HA objects are those of SYNOLOGY-SHA-MIB on DSM; on a box without a
  cluster they are not there and the HA alert is never judged.
- SRM (Synology Router Manager) and ActiveProtect Manager answer some of the
  same MIBs; only DSM is a supported type.
