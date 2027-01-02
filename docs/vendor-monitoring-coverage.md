# Vendor monitoring coverage

The standard every vendor is held to is the "Vendor Monitoring Parity Standard"
section of `AGENTS.md`: one availability/SLA pipeline and one software/CVE
pipeline, fed the same way for every supported vendor, with Cisco, Cato, AWS
and Azure as the priority set. This page is the per-vendor state of that
standard. A row must never claim coverage the code does not have; update it in
the same change that adds or removes a capability.

Legend: **Yes** = implemented and tested. **Partial** = some entities or
metrics only (the cell says which). **Manual** = works only with hand-entered
or imported data. **No** = not implemented.

[Cisco ACI](cisco-aci.md) in **Sources** reads controller and switch inventory,
fabric links and external connections from APIC, on demand or on a schedule.
The [map and path trace](cisco-aci.md#topology-map-and-path-trace) show
learned attachments and evaluate group contracts. These policy results
do not contribute to uptime. [Configuration history](cisco-aci.md#configuration-history)
tracks changes to selected APIC settings and shows matching audit users.
Selected devices can be imported. [Software Versions](cisco-aci.md#software-versions-and-support)
tracks APIC and ACI switches separately. No release has been qualified
on a live fabric. The separate [APIC fault feed](cisco-aci.md#apic-faults)
reads current faults every 15 minutes by default. Only explicit clears
resolve them. Faults and clears between polls can be missed.

## Availability and SLA

**Monitoring modes.** An inventory group or host is monitored in one of four
modes (`docs/monitoring.md#monitoring-mode-per-group-and-host`): `full` (the
poll pipeline below), `ping` (the poll pipeline, ICMP only), `source` (not
polled: up / down is the state of the topology source device the host was
imported from, so its availability, SLA and alerts are the topology
pipeline's, for every provider that reports device entities: Meraki, Cato,
FMC, Panorama, Appgate, OPNsense, vSphere, F5 BIG-IP, Cisco ACI, Cisco Catalyst SD-WAN, AWS, Azure and GCP alike) and `off`
(inventory only: no poll, no availability, no alert). The source import links
the hosts it adds to their source device. Automatic linking by address or
name for older hosts skips Cisco ACI and Cisco Catalyst SD-WAN: both
require an explicit source link. In **Map Sources > Import devices**, selecting an existing
Cato Socket monitored from its source switches that host to `full` in its
current group. Devices of AWS, Azure and GCP accounts are not offered by
**Import devices** today, so their hosts get the link from that best-effort
match only.

Polled inventory hosts (full or ping-only mode) go
through the poll pipeline in `netcontrol/routes/monitoring.py`: per-poll
availability transitions, uptime %, latency, jitter, packet loss, MTTR/MTTD,
hourly and daily rollups in `sla_metrics`, and SLA targets evaluated on the
server into `monitoring_alerts` and notification channels. The SSH part of
that poll (VPN tunnels and the route count, every vendor with a command line
alike) is read every `cli_poll_interval_seconds` (900 s by default) instead
of every poll, and the polls between carry its last reading; a host whose
SNMP does not answer is still read over SSH at every poll, so its up / down
state is detected as before (`docs/monitoring.md#how-a-host-is-polled`).
Remote pollers (`docs/remote-pollers.md`) run the SNMP and ping part of this
poll at a remote site for every SNMP vendor the same way and feed the same
pipeline; they do not read SSH, and they do not cover API-collected vendors
(Meraki, Cato, AWS, Azure and the rest stay collected by central).
API-collected
entities go through the topology availability tracker
(`netcontrol/integrations/availability.py`,
`routes/db/topology_availability.py`), which diffs every stored snapshot
against the last known state, persists transitions, computes time-weighted
uptime % and alerts on down/degraded. It also stores the latency, jitter and
loss a vendor reports for an entity, and the traffic rate (bits per second
in / out) of an entity whose vendor reports byte or bit counters, computed between
two readings (stored collections and, for an OPNsense firewall in the inventory, its monitoring polls; `netcontrol/integrations/traffic.py`; raw samples
plus daily rollups kept for the SLA retention), and SLA targets with a `provider` are evaluated on the
server in the scheduled SLA pass for the tracked entities they cover
(uptime for every entity; latency, jitter and loss where the vendor reports
them) into `monitoring_alerts` / notification channels
(`netcontrol/routes/topology_sla.py`, `docs/sla-monitoring.md`).

Synthetic probes and services are vendor neutral
(`netcontrol/synthetic_probes.py`, `netcontrol/routes/services.py`,
`docs/service-monitoring.md`): the HTTP, TCP, DNS and ICMP checks run from
the Plexus server against any target it can reach, so they cover every
vendor alike, an inventory host or not. Checks and their daily rollups are
persisted (rollups for the SLA retention), alerts are raised on the server
into `monitoring_alerts` (a probe with an inventory host) or the
notification channels, and a service (hosts, interfaces and probes) has a
persisted status history, time-weighted uptime and an SLA evaluated on the
server. The HTTP, TCP, DNS and ICMP types add no vendor row to the table
below: they do not read a vendor's own state. The application type (`app`,
`netcontrol/integrations/apps`, `docs/app-monitoring.md`) does: it reads an
application's own API (Home Assistant, Jellyfin), so those two have rows.

An inventory host whose address a non-admin added or changed is not polled
(SNMP/SSH/ICMP and the FDM collector alike, every vendor) until an admin
confirms it, so no shared credential or SNMP secret reaches it
(`netcontrol/managed_targets.py`). It is skipped, never recorded as down:
no poll row, availability transition or alert, and its SLA shows no data.

| Vendor / source | Entities tracked | State source | Latency / loss / jitter | SLA targets | Notes |
|---|---|---|---|---|---|
| [Cisco ACI](cisco-aci.md#availability-and-sla) | Controllers, leaves, spines, fabric links, single-port external attachments, tunnels, BGP and OSPF neighbors | APIC runtime observations per collection; disabled and unread states are unknown | None. Separate [health scores](cisco-aci.md#health-scores) with history and alert rules for the fabric, tenants and application endpoint groups | Uptime for devices and connections | No inferred reachability for policies, protected paths or health scores. No independent timer if collection stops. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#availability-and-sla) | Controllers, WAN edges, sites, logical transports and directed BFD sessions | Manager reachability, site connectivity, transport and tunnel status per scheduled or manual collection. [Path Mode](cisco-sdwan.md#topology-map-and-path-trace) checks directed tunnels against installed overlay routes and centralized policy. Transport alerts can carry a likely outage cause. | Per-direction tunnel latency, jitter and packet loss from the last hour of application-aware routing statistics | Uptime for all tracked entities; latency, jitter and packet loss for tunnels | Single-tenant Manager 20.18.1; fields and units not verified on a fabric. Imported devices use source status. Planned shutdowns and Manager read failures give unknown states. No independent timer if collection stops. |
| [F5 BIG-IP](f5-big-ip.md#availability-and-sla) | Appliance and peers, floating traffic groups by device, configuration sync, virtual servers, pools, pool members and certificates in use | Failover, sync, service status and certificate expiry per collection. A working pool with an enabled member down is degraded. Disabled services are unknown. | Connection counts and traffic rates where reported. [Appliance health](f5-big-ip.md#appliance-health) with history and alerts: CPU, memory, logical disks, power supplies, fans, temperatures and interfaces. No latency, loss or jitter. | Uptime for all tracked entities | Health readings and [read-only configuration backups](f5-big-ip.md#configuration-backups) are local to the appliance that answers. Active and standby are up; forced-offline devices are degraded. Failed reads do not mark objects down. No separate status pass. Field names and status words are based on invented samples, not verified on hardware. |
| Cisco IOS / IOS XE / IOS XR / NX-OS / ASA (inventory) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes | Full pipeline. |
| Check Point Gaia Security Gateway (`checkpoint_gaia`) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Check Point product ID and an answer to `fwNumConn` (even zero). `sysName`, appliance product name and serial, `svnVersion`, `procUsage`, active / total real RAM in bytes, concurrent connections and IF-MIB. A generic Linux ID or a view hiding the firewall counter prevents recognition. Appliance objects may be absent on open servers. |
| SonicWall SonicOS (`sonicwall_sonicos`) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | SonicWall enterprise ID plus an answer to `sonicCurrentRAMUtil` to exclude other products. `sysName`, common model, serial and firmware objects, instantaneous CPU and RAM percentages, connection cache entries and IF-MIB. Gap: no RAM capacity from those percentages. Restricted views can hide the identification objects. |
| WatchGuard Firebox (`watchguard_firebox`) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Firebox X or XTM product subtree, including newer models listed there. `sysName`, model from `sysDescr`, `wgSoftwareVersion`, one-minute CPU in hundredths of a percent, total minus available RAM (UCD-SNMP-MIB, KB), active connections and IF-MIB. No memory estimate without `memSysAvail`. Gap: no standalone serial documented in the Fireware enterprise MIBs. |
| Eaton UPS network card (`eaton_ups`) | host, interfaces, UPS battery and output state | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a number under Eaton's enterprise (534) and an answer to `upsBatteryStatus`. The standard UPS-MIB (RFC 1628), which Eaton's Network-M2 guide lists as supported: model, card version, battery state, charge, runtime, battery temperature, output source, load, input and output voltage, input frequency and the active alarms, into the state, metrics and alerts an APC UPS has (`netcontrol/power_units.py`). Gap: no serial number and no environment probe (only Eaton's own xUPS and Sensor MIBs hold them; those files were not reviewed, so nothing is read from them). No CPU or memory object. No traps handled. Invented walk only; not verified on a live card. |
| Vertiv Liebert UPS (`vertiv_ups`) | host, interfaces, UPS battery and output state | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a number under Liebert's enterprise (476) and an answer to `upsBatteryStatus`: the card's **RFC-1628 MIB** setting must be enabled (IntelliSlot Unity guide SL-52645). Reads what the Eaton row reads, the same way. Gap: no serial number (only the Liebert Global Products MIB holds it; not reviewed, so not read). No CPU or memory object. No traps handled. Invented walk only. |
| Raritan PX power strip (`raritan_pdu`) | host, interfaces, inlet and outlet state | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a number under Raritan's enterprise (13742) and an answer to `pduModel` of PDU 1. PDU2-MIB: model, serial, main controller firmware, inlet voltage, frequency and active power, each outlet's active power and on / off state. Overload is the inlet current sensor above its upper critical threshold; inlet voltage, power or frequency past a critical threshold is the unit fault alert. Gap: no load percentage and no input on / off state in the MIB; external sensors, over-current protectors and residual current are not read; a linked chain's first PDU only. No CPU or memory object. Shown in the UPS category. Invented walk only. |
| Server Technology PRO power strip (`servertech_pdu`) | host, interfaces, input cord and outlet state | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a number under Server Technology's enterprise (1718) and an answer to `st4SystemFirmwareVersion`. Sentry4-MIB: unit 1's model and serial, firmware, input cords on / off, the most used cord's share of its power capacity as the load, the cords' active power, first phase voltage, frequency, each outlet's active power and on / off state. Off when every cord is off. Gap: units that answer only the older Sentry3-MIB are not recognised; a value below zero is taken as no reading (the MIB gives the range, not the meaning). No CPU or memory object. Shown in the UPS category. Invented walk only. |
| Supermicro server BMC (`supermicro_bmc`) | host, interfaces, power supplies | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by an answer to `bmcMajorVesion` of ATEN-IPMI-MIB, the MIB Supermicro publishes for its BMC. The MIB names no sysObjectID, so discovery asks for that object in its first request to every device. `sysName`, product name and serial (else the board's), the firmware version from the MIB's three numbers, server power on / off, each sensor's reading as text, the state of each RAID disk and volume, predicted disk failures and the power supplies' fan speed. Gap: the MIB has no CPU or memory use (an inventory only) and no overall health object; it is for the X11 generation's BMC, and Supermicro does not say which other boards answer it, nor whether the BMC answers IF-MIB; the objects are under the enterprise number of the BMC firmware's maker (21317), so another maker's server whose BMC answers the same object would be taken for a Supermicro one (set its type by hand). No traps handled. Checked against an invented walk, not a live server. |
| Dell iDRAC, HPE iLO, Lenovo XClarity Controller | Not read | Gap | Yes (ICMP), as an ICMP-only host | Yes (host) | Gap: no definition. Dell, HPE and Lenovo publish their MIBs on support sites that refuse an automated download or ask for a sign-in, so their text was not reviewed and nothing is read by guess. |
| TrueNAS (`truenas`) | host, interfaces, storage pools, drives | SNMP + ICMP poll; CPU and memory through HOST-RESOURCES-MIB | Yes (ICMP) | Yes (host) | Recognised by an answer to `zfsArcSize` of TRUENAS-MIB, the [MIB file TrueNAS publishes](https://www.truenas.com/docs/files/truenas-mib-28.txt). The MIB names no sysObjectID, so discovery asks for that object in its first request to every device. `sysName`; each pool's health (`zpoolHealth`: degraded is a warning, faulted critical) and space (the used and available bytes of the dataset named as the pool), and each drive's temperature (`hddTempValue`), kept in the NAS state a Synology unit has and raised by its alerts: storage problem, volume nearly full (90 % / 95 %), disk temperature (55 °C / 60 °C). Gap: the MIB has no model, serial number or version object and no fan, power supply, system temperature or drive health object; `zpoolHealth` is a text whose values the MIB does not list (the three OpenZFS documents are judged, any other is held); datasets below a pool are not judged for space; an earlier release's FREENAS-MIB was not reviewed; the traps TrueNAS sends for its own alerts are not read. Checked against an invented walk, not a live system. |
| Ruckus SmartZone controller (`ruckus_smartzone`) | host, interfaces, access points | SNMP + ICMP poll; memory through UCD-SNMP-MIB, CPU through HOST-RESOURCES-MIB | Yes (ICMP) | Yes (host; each AP from its own state changes) | Recognised by an answer to `ruckusSZSystemStatsNumAP`, from Ruckus's [SmartZone SNMP reference guide](https://docs.ruckusnetworks.com/prod/ruckus-docs/sz-720-snmpmibreference-sz144vsz) (7.2.0). The guide names no sysObjectID, so discovery asks for that object in its first request to every device. `sysName`, the serial number (`ruckusSZSystemStatsSerialNumber`), the counts of access points and clients as readings, and each access point in the wireless views (see Wireless access points). Gap: the model and version are in a table indexed by the node's serial number, which a definition cannot address; CPU is given as load averages only; fan and temperature state exist as traps only; the node and cluster status are not read. ZoneDirector has no definition: its guide lists numbers without instances, units or status values. Not run against a device. |
| Extreme wireless controller (`extreme_wireless`) | host, interfaces, access points | SNMP + ICMP poll; CPU and memory through HOST-RESOURCES-MIB | Yes (ICMP) | Yes (host; each AP from its own state changes) | Recognised by a sysObjectID under the controller branch of HIPATH-WIRELESS-PRODUCTS-MIB, from the [MIB package](https://www.extremenetworks.com/support/policies) Extreme Networks publishes. `sysName`, the serial number (`sysSerialNo`), the version (`sysSoftwareVersion`), the counts of configured and active access points and of clients as readings, and each access point in the wireless views. Gap: no model object (the sysObjectID names the platform); the MIB has no CPU, memory, fan, power supply or temperature object, and the controller's guide does not list HOST-RESOURCES-MIB, so a controller may show neither CPU nor memory. Whether ExtremeCloud IQ Controller and WiNG controllers answer these modules was not reviewed. Not run against a device. |
| Ubiquiti UniFi access point (`ubiquiti_unifi_ap`) | host, interfaces, its radios and clients | SNMP + ICMP poll; CPU and memory through HOST-RESOURCES-MIB | Yes (ICMP) | Yes (host) | Recognised by an answer to `unifiApSystemModel` of [UBNT-UniFi-MIB](http://dl.ubnt-ut.com/snmp/UBNT-UniFi-MIB), the module Ubiquiti publishes. It names no sysObjectID, so discovery asks for that object in its first request to every device. `sysName`, the model, the version (`unifiApSystemVersion`), the clients of its BSSs as a reading, and the access point itself in the wireless views. Gap: no serial number, CPU, memory or temperature object; the channel use objects (`unifiRadioCuTotal`) have no unit and are kept as a reading of unknown unit, not as a utilization. SNMP has to be enabled for the site in the UniFi controller. Not run against a device. |
| Printer, any maker (`printer`) | host, interfaces, supplies, trays and the printer's own alerts (as readings) | SNMP + ICMP poll; CPU and memory through HOST-RESOURCES-MIB where the printer serves them | Yes (ICMP) | Yes (host) | Recognised by an answer to `prtGeneralConfigChanges` of the standard Printer MIB ([RFC 3805](https://www.rfc-editor.org/rfc/rfc3805)), which names no sysObjectID, so discovery asks for that object in its first request to every device. `sysName`, the model (`hrDeviceDescr`) and the serial number (`prtGeneralSerialNumber`). Readings: device status and activity (`hrDeviceStatus`, `hrPrinterStatus`), the level and capacity of each supply and tray, the lifetime count, and each row of the printer's alert table with its severity and text. A low supply is information: no reading raises an alert of its own (an alert rule on a reading can); a printer that stops answering is the host's own outage. Gap: no firmware version object in the MIB; levels are in the unit each row names, which is not read, so no percentage is worked out; the printer is taken to be device 1 of its table (the RFC fixes no number); `hrPrinterDetectedErrorState` is not decoded; each maker's own MIB is not read. No traps handled. Invented walk only; not verified on a printer. |
| APC NetBotz Rack Monitor (`apc_netbotz`) | host, interfaces, temperature and humidity sensors, contact inputs (door, leak) | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a sysObjectID in the environmental monitor branch of APC's PowerNet-MIB (`monitors`) and an answer to `memSensorsStatusTableSize`. `sysName`, and the model, serial number and firmware of the `emsIdent` objects. A sensor the unit holds in warning or critical (`memSensorsAlarmStatus`, one state for its temperature and humidity, by the unit's own thresholds) raises the temperature alert at that severity. Readings: each sensor's temperature (in the unit's scale, Celsius or Fahrenheit, not converted), humidity and connection, and each contact input's state and alarm status. Gap: an open door, water or a lost sensor is a reading and raises no alert of its own (an alert rule on the reading can); the MIB does not say which module is the unit, so a unit that does not answer `emsIdent` has no model, serial number or version; outputs, beacons, wireless sensors and rack access are not read; the older Environmental Management System and Monitoring Unit and the NetBotz appliances with their own MIB are not recognised. No CPU or memory object. No traps handled. Invented walk only. |
| Vertiv Geist environmental monitor, also sold as Geist (`geist_watchdog`) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a sysObjectID under the enterprise number registered to Geist, now Vertiv (21239). `sysName`, uptime and the interface only. Gap: Vertiv gives the unit's MIB only as a download from the unit and inside a firmware archive, and its download pages could not be read, so no object of it was reviewed: no model, serial number or version, and none of the temperature, humidity, water, door and airflow sensors or their alarms are read yet. A Geist rack power strip answers under the same number and is taken for this type (set its type by hand). The MIB archive from a unit closes the gap. No traps handled. Invented walk only. |
| NetApp ONTAP (`netapp_ontap`) | host, interfaces, volumes and aggregates (space) | SNMP + ICMP poll | Yes (ICMP) | Yes (host) | Recognised by a sysObjectID under NetApp's enterprise number (789). `sysName`; the size and use of each volume and aggregate from the five `df` objects a [NetApp knowledge base article](https://kb.netapp.com/on-prem/ontap/Ontap_OS/OS-KBs/Is_it_possible_to_get_size_available_capacity_and_usage_of_storage_object_like_FlexGroup_via_SNMP) names (`dfFileSys`, `dfPerCentKBytesCapacity`, `df64TotalKBytes`, `df64UsedKBytes`, `df64AvailKBytes`), kept in the NAS state and raised by the volume nearly full alert. Gap: NetApp's MIB file is on its support site behind a sign-in and was not reviewed, so nothing else is read: no model, serial number or ONTAP version, no CPU or memory (the knowledge base names `cDOTCpuTable` without its columns), no disk, RAID, fan, power supply, temperature, NVRAM battery or failover state, and a volume has space and no state. Every device under enterprise 789 is taken for ONTAP, NetApp's other product lines included: set such a device's type by hand. A FlexGroup volume shows as its member volumes; Snapshot reserve rows are left out. |
| QNAP NAS (`qnap_nas`) | host, interfaces | SNMP + ICMP poll; CPU and memory through HOST-RESOURCES-MIB where the NAS serves it | Yes (ICMP) | Yes (host) | Recognised by a sysObjectID under one of QNAP's two enterprise numbers (24681, 55062), which [QNAP's documentation](https://docs.qnap.com/operating-system/qts/5.2.x/en-us/downloading-the-snmp-mib-AAB5A006.html) gives as "the default OID for QNAP NAS devices". `sysName`. Gap: QNAP publishes its MIB (`NAS.mib`) only as a download from the NAS itself, so it was not reviewed and none of its objects is read: no model, serial number or firmware version, and no volume, storage pool, disk, space, SMART, fan, power supply or temperature reading. A QNAP NAS therefore has none of the storage checks and alerts a Synology unit has. Not implemented by guess. |
| Cisco FTD via FDM REST | host, interfaces | FDM API poll into the same pipeline | Partial (ICMP if reachable) | Yes | `netcontrol/integrations/cisco_fdm`. |
| Cisco FTD / ASA via FMC | FTDs; uplinks, site-to-site tunnels, HA and cluster links | FMC snapshot status, recorded per collection (scheduled, hourly by default, per-source interval or opt-out) | No: the FMC REST API's site-to-site VPN health (`health/tunnelstatuses`, read today: `status`, `lastChange`, peers; `health/tunnelsummaries`: counts) has no latency, jitter, loss or byte counters; FTD SD-WAN application monitoring is a dashboard with no documented REST read found (gap, not implemented by guess). An FTD that is an inventory host gets ICMP latency and loss; synthetic probes are the alternative | Uptime only (topology SLA targets) | Full pipeline when the FTD is an inventory host. Its devices can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`, see `docs/meraki-topology.md#after-adding-a-source`), as `cisco_ftd` hosts polled over SNMP. Gap: an HA pair's link is tracked up / down, but a role swap (active / standby failover) raises no failover alert, unlike an OPNsense CARP group. |
| Cisco Meraki | devices (MX/MS/MR/MG/MV/MT); uplinks, AutoVPN and IPsec tunnels | `devices/statuses`, `uplinks/statuses`, `appliance/vpn/statuses` in the org snapshot, recorded per collection (scheduled, hourly by default, per-source interval or opt-out), and between collections by a status read of the same three calls every 5 minutes by default (see Source status reads below) | Loss and latency per MX uplink (`devices/uplinksLossAndLatency`): each collection reads the five-minute windows since the newest stored sample (up to 6 hours, one org call per window), one sample per uplink and window; no jitter (Meraki reports none, none derived). AutoVPN tunnels: loss, latency, jitter (the worst `avg...` of the peer pair's uplink pairs) and traffic in / out (`usageSummary`) from `appliance/vpn/stats`, one sample per tunnel and 20-minute window (Meraki's usage aggregation; the newest window ends 30 minutes before the collection), one org call per window, same span as the uplinks. Third-party IPsec tunnels: none (the API reports AutoVPN peers only) | Uptime, latency, jitter (AutoVPN tunnels) and packet loss (topology SLA targets, evaluated server-side) | `docs/meraki-topology.md#uplink-loss-and-latency`, `docs/meraki-topology.md#autovpn-loss-latency-jitter-and-traffic`. Optional (`include_uplink_metrics`, `include_vpn_stats`, both on by default); a refused call is one collection warning. VPN stats: kilobytes taken as 1,000 bytes and jitter as milliseconds (the reference states neither). A source collected less often than every 6 hours keeps a gap before each read. Response shape checked against the Dashboard API reference, not a live organization. Its devices can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`, see `docs/meraki-topology.md#after-adding-a-source`), as ICMP-only hosts (ping latency, loss and SLA targets on the LAN address). Near-real-time alerts as well: assurance alerts polled every 60 s and an optional webhook receiver, persisted in `meraki_alerts` and raised server-side into `monitoring_alerts` / notification channels (`docs/meraki-alerts.md`). They alert; they do not feed the availability history or uptime %. An appliance or uplink down availability alert carries its likely cause (Meraki and Cato; a regional ISP outage is found across every source with WAN uplinks: `docs/meraki-alerts.md#regional-isp-outage`; on the alert's page, also with no inventory host; `docs/meraki-alerts.md#likely-outage-cause`). |
| Cato Networks | sites, Sockets and IPsec sites; Socket uplinks, tunnels | `accountSnapshot` connectivityStatus / operationalStatus / tunnel state, recorded per collection (scheduled, hourly by default, per-source interval or opt-out), and between collections by a status read of the sites query every 5 minutes by default (see Source status reads below) | RTT, jitter, loss and traffic per Socket WAN link (`accountMetrics`): each collection reads the five-minute buckets since the newest stored sample (up to 6 hours, one query per 50 sites); jitter and loss are the worse of Cato's upstream and downstream values; traffic from `bytesUpstream` / `bytesDownstream` (per second). IPsec site tunnels: traffic from the same query (matched by `ipsecInfo` Cato / site address, else role); RTT, jitter and loss stored only if Cato reports an RTT for the tunnel (not known) | Uptime, latency, jitter and packet loss (topology SLA targets, evaluated server-side) | `docs/cato-topology.md#wan-link-rtt-jitter-and-loss`. Optional (`include_link_metrics`, on by default); a refused query is one collection warning. An HA pair is one in `accountMetrics` (filed under the primary Socket's links). Not checked against a live account: link matching by interface id, else name; IPsec tunnel matching by `ipsecInfo`. Its devices can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`, see `docs/meraki-topology.md#after-adding-a-source`), Sockets that report a LAN address import as `cato_socket` hosts: pinged there, and SNMP-polled once an SNMP profile is assigned (see the Cato Sockets row of the inventory table); other devices import as ICMP-only hosts. The Socket's Cato status stays the source's; its host's up / down is its own poll. One outage raises one alert: once the `cato_socket` host is reported down, its `host_down` alert counts the Socket, site and tunnels behind it, and they raise none of their own. Exceptions: a collection that sees the Socket down before the host is reported down, and a Cato events feed alert that arrives before any collection, alert separately. Uptime and SLA are kept twice: the host's from its poll (**Monitoring > Availability & SLA > Devices**), the Cato entities' from the source (**Availability & SLA > Integrations**); see `docs/cato-topology.md#polling-sockets-over-snmp`. A site, Socket or WAN link down alert carries its likely cause, as for Meraki (`docs/meraki-alerts.md#likely-outage-cause`). Cato supplies to it, from the stored snapshot: each Socket WAN link's state, public IP, ISP name (`tunnelRemoteIPInfo.provider`), RTT and loss history (full collections only, not status reads), each Socket's state and tunnel to its PoP, and the site's address and city. Not supplied, so unknown: coordinates (placing the device under Geolocation gives them for the regional comparison), a state per IPsec tunnel (only that all are down with the site), power signals, and any link reading for an IPsec site with no Socket. A disconnected port Cato gives no public address for is not in the snapshot, so it raises no alert. |
| AWS | instances, Transit Gateways, NAT and Direct Connect gateways; site-to-site VPN connections, Direct Connect circuits, VPC peerings, TGW/VGW attachments; managed services (RDS / Aurora instances, clusters and proxies, load balancers, VPC endpoints, EFS, ElastiCache, OpenSearch, MSK, Redshift, Redshift Serverless and Redshift-managed VPC endpoints) | resource state fields in the account discovery, recorded by the hourly discovery loop; instances, VPN connections, TGW attachments, VPC peerings and Direct Connect connections and virtual interfaces also by a status read every 5 minutes by default (see Source status reads below) | No latency, jitter or loss: AWS publishes none for a VPN tunnel or Direct Connect connection (documented gap; a synthetic probe across the tunnel, `docs/service-monitoring.md`, is the alternative). Traffic: site-to-site VPN connections (CloudWatch `AWS/VPN` `TunnelDataIn` / `TunnelDataOut`, Sum, dimension `VpnId`) and Direct Connect connections (`AWS/DX` `ConnectionBpsIngress` / `ConnectionBpsEgress`, Average), five-minute periods over the last three hours, one `GetMetricData` call per region per discovery (optional, `cloudwatch:GetMetricData`) | Uptime only (topology SLA targets); latency / jitter / loss targets are no data | `docs/aws-topology.md#vpn-and-direct-connect-traffic`: a refused CloudWatch read is a measurement warning (removals still happen). Transit gateway attachment and Direct Connect virtual interface traffic not read (gap). AWS Health, CloudWatch alarms and EC2 status checks are read as alerts every 5 minutes (`docs/cloud-alerts.md`, see Vendor alert feeds below); they alert, they do not change the tracked state or uptime. Managed services are tracked as `service` entities by their state (`docs/meraki-topology.md#cloud-managed-services`); Classic Load Balancers report none and are not tracked. Amazon FSx file systems and ONTAP SVMs: state collected and shown in the VPC details, not tracked (gap: they are no service records yet). |
| Azure | VMs, VPN gateways, firewalls, NAT gateways; VPN connections, ExpressRoute circuits, VNet peerings, gateway attachments; managed services (load balancers, application gateways, private endpoints) | provisioning / connection state fields in the account discovery for VPN gateways, firewalls, NAT gateways and the other entities, recorded by the hourly discovery loop. VMs carry no state: the network API reports no power state, so a VM's status is empty and reads as online (gap: the compute API power state is not read); ExpressRoute circuits, gateway connections and VNet peerings also by a status read every 5 minutes by default (see Source status reads below) | No latency, jitter or loss: Azure Monitor has none for a gateway connection, VPN gateway or ExpressRoute circuit; Connection Monitor measures between user-configured agents, not a tracked entity (documented gap; synthetic probes, `docs/service-monitoring.md`, are the alternative). Traffic: gateway connections (`Microsoft.Network/connections` `BitsInPerSecond` / `BitsOutPerSecond`, Average) and ExpressRoute circuits (same metrics, Total over peerings and links), one-minute values averaged into five-minute buckets over the last three hours, metrics batch API (one call per type, region and 50 resources; optional, `Microsoft.Insights/Metrics/Read`) | Uptime only (topology SLA targets); latency / jitter / loss targets are no data | `docs/azure-topology.md#gateway-connection-and-expressroute-traffic`: a refused read is a measurement warning (removals still happen); public cloud only. Resource Health (Unavailable / Degraded) and fired Azure Monitor alerts (including Service Health and Resource Health alert rules) are read as alerts every 5 minutes (`docs/cloud-alerts.md`, see Vendor alert feeds below); they alert, they do not change the tracked state or uptime. Load balancers (provisioning state), application gateways (operational state) and private endpoints (provisioning and connection state): collected (each optional), shown in the VNet details and tracked as `service` entities (`docs/meraki-topology.md#cloud-managed-services`). |
| GCP | instances, Cloud Routers, HA VPN gateways, Cloud NAT, Interconnects; HA VPN tunnels, Interconnect attachments, VPC peerings; managed services (load balancers, Private Service Connect endpoints and service attachments, Cloud SQL instances, Memorystore for Redis instances) | state fields in the project discovery, recorded by the hourly discovery loop (no status read yet: gap, see Source status reads below) | No: Cloud Monitoring has no latency, jitter or loss metric for an HA VPN tunnel or Interconnect attachment (documented gap; synthetic probes are the alternative). Its per-tunnel byte counters are not read (gap, see Tunnel traffic below) | Uptime only (topology SLA targets) | Load balancers (forwarding rules), Private Service Connect endpoints (connection status) and service attachments: collected (each optional), shown in the network details and tracked as `service` entities (`docs/meraki-topology.md#cloud-managed-services`). A load balancer and a service attachment have no state of their own: up while they exist unless a `backend_health` on the record says otherwise. Backend health (`backendServices.getHealth` / `regionBackendServices.getHealth`, optional section `backend_health`, at most 200 calls per discovery) is collected onto the load balancer record as `backend_health` (healthy / unhealthy / unknown) with `backend_health_groups`; target pool health is not read (gap). Cloud SQL instances (state RUNNABLE, SUSPENDED...) and Memorystore for Redis instances (state READY...) are collected (optional sections `cloud_sql_instances`, `memorystore_redis_instances`, through their own APIs) with the provider state as `status`. |
| Palo Alto via Panorama | managed firewalls; uplinks, tunnels, HA links | Panorama snapshot status, recorded per collection (scheduled, hourly by default, per-source interval or opt-out) | No: path latency, jitter and loss exist only with the Panorama SD-WAN plugin (its Monitoring tab) and in PAN-OS device telemetry sent to Palo Alto; no XML API command for them was confirmed (gap, not implemented by guess). A firewall that is an inventory host gets ICMP latency and loss; synthetic probes are the alternative | Uptime only (topology SLA targets) | Full pipeline when the firewall is an inventory host. Its devices can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`, see `docs/meraki-topology.md#after-adding-a-source`), as `paloalto_panos` hosts polled over SNMP. Gap: an HA pair's link is tracked up / down, but a role swap (active / standby failover) raises no failover alert, unlike an OPNsense CARP group. |
| Appgate SDP | appliances, sites; appliance peer links | `/appliances/status` health, recorded per collection (scheduled, hourly by default, per-source interval or opt-out) | No: `/appliances/status` reports appliance health and load, no latency, jitter or loss between appliances or to clients (documented gap; synthetic probes are the alternative) | Uptime only (topology SLA targets) | Its devices can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`, see `docs/meraki-topology.md#after-adding-a-source`), as ICMP-only hosts. |
| OPNsense | the firewall, OpenVPN server instances; gateways (as uplinks), IPsec connections, WireGuard peers and OpenVPN client instances (as tunnels); CARP groups, one per interface and VHID (as links); the services the configuration enables (as services); the certificates in use and the CAs they depend on (as certificates) | `routes/gateway/status` (dpinger: `none` with monitor data up, `delay` / `loss` / `delay+loss` degraded, `down` / `force_down` down, no monitor data unknown), `ipsec/sessions/search_phase1` (SA or not) with `search_phase2` / `connections/search_child` (an SA whose configured child SAs are none installed: degraded), `wireguard/service/show` (`peer-status` online / stale / offline, else handshake age), `openvpn/service/search_sessions` (client state; server running or not), `diagnostics/interface/get_vip_status` (CARP role: MASTER / BACKUP up, DISABLED degraded, INIT down, MASTER / BACKUP degraded while demoted or in maintenance mode; a MASTER / BACKUP role change raises a failover warning), `core/service/search` (an enabled service that does not run is down; a service turned off is not listed, so its entity is removed and its alert resolved), `trust/cert/search` / `trust/ca/search` (24.7+; `config.xml` on older releases: a certificate's expiry tier, valid up, expiring / critical / expired degraded, never down; alerts per tier, see Certificate expiry below), recorded per collection (scheduled, hourly by default, per-source interval or opt-out) | Gateways: Yes (dpinger RTT as latency, RTT deviation as jitter, loss; stored per collection, raw for the monitoring retention and daily rollups for the SLA retention). Tunnels (IPsec connections, WireGuard peers, OpenVPN client instances) and OpenVPN servers: traffic in / out in bits per second, averaged between two readings of the byte counters (IPsec child SA `bytes-in` / `bytes-out`, WireGuard `transfer-rx` / `transfer-tx`, OpenVPN `bytes_received` / `bytes_sent`): every collection and, when the firewall is an inventory host, every monitoring poll (same API session as the health), against the last reading kept in `topology_traffic_counters`; no sample on a first reading, a counter reset, a rekeyed child SA or ended session (one poll interval lost), or a gap over three hours; stored the same way. Gap: a firewall that is not an inventory host is read by its hourly collections only, so its IPsec tunnels (child SAs rekeyed about hourly) rarely get a sample. No latency or loss for tunnels | Yes (topology SLA targets: uptime for every entity, latency / jitter / packet loss for gateways) | CARP VIPs (`diagnostics/interface/get_vip_status`) are shown in the firewall's details and tracked per CARP group; a VIP in INIT or a non-zero demotion is also an informational collection warning. Two sources sharing a VHID and virtual address are drawn as one HA cluster whose link status is display only (no pair-level split-brain alert: the two collections are not simultaneous). Full pipeline when the firewall is an inventory host. The firewall can be imported into the inventory from the steps after adding the source (`/api/sources/{id}/import-devices`), as an `opnsense` host polled over SNMP (no SSH driver). The ARP / NDP tables feed MAC tracking (the inventory host's ARP table) and the DHCP leases (ISC, Kea, Dnsmasq) feed IPAM as an `opnsense` DHCP server; neither is an availability entity. Health over the API, no SNMP profile needed (CPU from `top`'s CPU line, memory without the ZFS ARC, file systems, temperature, state table, uptime, load): shown in the firewall's details at every collection; for an inventory host also read at every monitoring poll (six calls, not the services) into the poll's CPU / memory / uptime (only where SNMP left them empty) and the `fw_*` metric samples, with built-in alerts for a file system at 90 % and a state table at 80 % of its limit, resolved when they clear (`docs/opnsense-topology.md#health-and-services`). Gaps: a firewall that is no inventory host keeps no health history (only collection warnings for a full disk or state table); no swap, mbuf or per-core CPU; health answer shapes checked against the OPNsense source only, not a live firewall. `docs/opnsense-topology.md`. A gateway down alert carries its likely cause, in its notification and on its alert page (`docs/meraki-alerts.md#likely-outage-cause`). OPNsense supplies to it, from the stored snapshot: each gateway's state, loss, latency and address at the last collection, the firewall's state, and IPsec, WireGuard and OpenVPN tunnel states. From Plexus records: the ISP from a circuit record on the firewall's inventory host whose interface is the gateway, or the interface the gateway is on (else the owner of the gateway's address, when public), and the address and position of the Geolocation site the firewall is placed at. A rise in loss or latency before a drop comes from the readings Plexus stored at its collections; power signals from the UPS alerts of inventory devices at the site; OPNsense itself supplies none. A firewall that was read before and cannot be connected to at two collections in a row (at least five minutes apart) alerts as the firewall, with a cause from its last readings, unless Plexus monitors its inventory host (the host down alert covers it) or cannot show that its own network works; a refused key, certificate error, refused connection, unresolved name or unreadable answer is no outage, and no ping is sent. Gaps: the alert waits for the second collection; its gateways and tunnels keep their last state meanwhile; when Plexus has other sources and none beyond its own uplink (Meraki, Cato, a cloud account or a public address) is read, it is held, so a fleet reached only over private addresses or names raises none; a CARP pair whose two firewalls are both unreachable alerts once each. Every gateway counts as a WAN link, also one on a VPN or LAN interface. |
| VMware vSphere (vCenter or one ESXi host) | hosts and virtual machines (as devices); clusters and datastores (as services). Not tracked: a standalone host's compute resource, virtual switches, physical and virtual adapters, templates | Connection, power and maintenance state and overall status of each host, power and connection state and overall status of each virtual machine, accessibility of each datastore, overall status and member hosts of each cluster, recorded per collection (scheduled, hourly by default, per-source interval or opt-out). A powered-off or suspended machine, a host in maintenance mode, in standby or disconnected, and anything a failed part of the collection would have reported are unknown, never down; a failed collection changes no state ([virtualization.md](virtualization.md#availability-of-a-vsphere-source)) | No path latency, loss or jitter: vSphere reports none. Kept per collection instead, with daily rollups: CPU, memory, storage, disk latency and network traffic of hosts and virtual machines, the space of datastores and the age of a machine's oldest snapshot; a value not read is a gap ([virtualization.md](virtualization.md#usage-history-and-alerts-of-a-vsphere-source)) | Uptime only (topology SLA targets) | `netcontrol/integrations/vsphere/availability.py`, `metrics.py`, `perf.py`. **Assets > Virtualization** lists hosts and virtual machines. The [all-groups topology map](virtualization.md#hosts-on-the-topology-map) shows each host with its virtual machines in the host panel. A host that is also an inventory host gets its alerts on that host. Built-in alerts for a datastore filling up, a host short of CPU or memory and an old snapshot, and alert rules on the values (`netcontrol/routes/entity_values.py`). Gaps: no status or value read between collections; disk latency and traffic are the server's newest sample, for at most 2000 hosts and machines; the built-in alert levels are fixed; a datastore in maintenance mode is not told apart. ESXi hosts and the vCenter are in Software Versions: see the software table below. An ESXi host that is also an inventory host is polled like any host. |
| Juniper / Arista / Fortinet / PAN-OS (inventory) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes | Full pipeline. CPU: Juniper the Routing Engine rows of `jnxOperatingCPU`, Fortinet `fgSysCpuUsage`, Arista and PAN-OS the mean of `hrProcessorLoad`; memory: Juniper the Routing Engine `jnxOperatingBuffer`, Fortinet `fgSysMemUsage` with `fgSysMemCapacity`, Arista and PAN-OS the `hrStorageRam` row times its allocation unit (`docs/monitoring.md#how-a-host-is-polled`). Checked against invented walks only. |
| HPE Aruba AOS-CX / AOS-Switch (HP ProCurve) (inventory) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes | Full pipeline. CPU and memory: HP `STATISTICS-MIB` / `NETSWITCH-MIB` on AOS-Switch, HOST-RESOURCES-MIB on AOS-CX. AOS-Switch upgrade tool: steps built, campaigns refuse the platform until they are checked on a lab switch (`docs/upgrade-tool-guide.md#aruba-aos-switch`). `docs/aruba-switches.md`. |
| HPE Aruba Instant On 1830 / 1930 / 1960 (inventory) | host, interfaces | SNMP + ICMP poll (`aruba_instant_on`, no SSH: the switch has no command line) | Yes (ICMP) | Yes | Full pipeline over SNMP. The switch answers SNMP only in local management mode (v1/v2c read-only on the 1830); a cloud-managed one is ICMP only. CPU and memory only when it answers HOST-RESOURCES-MIB. |
| Netgear managed switches (M4250 / M4300 / M4350 / M4500) (inventory) | host, interfaces | SNMP + ICMP poll | Yes (ICMP) | Yes | Full pipeline. CPU and memory only when the switch answers HOST-RESOURCES-MIB (no built-in vendor OIDs: gap). State captures read switching state over SSH (no modules or BGP peers: gap). Not run against a device yet. Upgrade tool: M4250 (16 ports or fewer), M4300, M4350 (`docs/upgrade-tool-guide.md#netgear-prosafe`). `docs/netgear.md`. |
| Netgear smart switches and access points (inventory) | host, interfaces | SNMP + ICMP poll (`netgear_smart`, `netgear_ap`, no SSH: no command line) | Yes (ICMP) | Yes | Full pipeline over SNMP. An access point answers SNMP only when it is enabled in standalone mode; one that offers none is ICMP only. No wireless client or radio data. |
| Dell SmartFabric OS10, ExtremeXOS, HPE Comware switches (inventory) | host, interfaces | SNMP + ICMP poll (`dell_os10`, `extreme_exos`, `hp_comware`: read by their device definitions, `netcontrol/device_definitions/`; no SSH driver of their own) | Yes (ICMP) | Yes | Full pipeline over SNMP. Discovery recognises each by its sysObjectID (Dell `os10Products`, Extreme `extremeProduct` with "ExtremeXOS" in the description, HPE `hpSwitch`) and sets the type of a new device. CPU: OS10 the mean of `hrProcessorLoad`, ExtremeXOS `extremeCpuMonitorTotalUtilization`, Comware `hh3cLswSysCpuRatio`. Memory: OS10 the `hrStorageRam` row, ExtremeXOS `extremeMemoryMonitorSystemTotal` less `extremeMemoryMonitorSystemFree` (Kbytes), Comware `hh3cLswSysMemoryRatio` (a percent, no sizes: the size objects stop at 4 GB). Interfaces from IF-MIB as every host. Gaps: Dell's MIB modules hold no CPU or memory object and Dell's list of the MIBs OS10 answers could not be retrieved, so an OS10 switch that does not answer HOST-RESOURCES-MIB shows neither; HPE's per-model MIB Companion could not be retrieved, so a Comware model that lacks one of the objects shows nothing for it; H3C-branded devices and the other Extreme operating systems are not matched; the name, model and serial are the ones discovery reads for every device (the definitions' own identity sources are shown by **Test** only). Checked against invented walks only, not run against a device. |
| Ruckus ICX (FastIron), Huawei S series, Ubiquiti EdgeSwitch switches (inventory) | host, interfaces | SNMP + ICMP poll (`ruckus_fastiron`, `huawei_vrp`, `ubiquiti_edgeswitch`: read by their device definitions, `netcontrol/device_definitions/`; no SSH driver of their own) | Yes (ICMP) | Yes | Full pipeline over SNMP. Discovery sets the type of a new device: Ruckus by its sysObjectID (`snFastIronStackFamily` and the ICX families of FOUNDRY-SN-ROOT-MIB), Huawei by its sysObjectID (`lanSw` of HUAWEI-MIB), an EdgeSwitch by "EdgeSwitch" in its description and an answer to `agentInventoryMachineModel` (Ubiquiti documents no sysObjectID). CPU: Ruckus `snAgGblCpuUtil1MinAvg`, Huawei the mean of the `hwEntityCpuUsage` rows above 0, EdgeSwitch the standard `hrProcessorLoad` where it answers. Memory: Ruckus `snAgSystemDRAMUtil` (a percent, no sizes: the size objects stop at 2 GB), Huawei `hwEntityMemUsage` of the first entity above 0 with `hwEntityMemSizeMega`, EdgeSwitch `agentSwitchCpuProcessMemAvailable` less `agentSwitchCpuProcessMemFree` (KBytes). Interfaces from IF-MIB as every host. Name, model, serial and version sources: Ruckus `snChasType`, `snChasSerNum`, `snAgImgVer`; Huawei ENTITY-MIB row 1 and the release in sysDescr; EdgeSwitch `agentInventoryMachineModel`, `agentInventorySerialNumber`, `agentInventorySoftwareVersion` and the `ubntModel` group. Gaps: the Ruckus MIB gives no unit for its CPU object (read as a percent) and its per-unit stack tables are not read; Huawei's table has a row for every physical entity and names no column that tells the processors, so the rows above 0 are taken, and a walk stops at 500 rows; Ubiquiti's CPU object is a line of text and is not read, its MIB does not say which switches answer UBNT-EdgeMAX-MIB, and no Ubiquiti module describes a UniFi switch, so none is matched; Huawei CloudEngine switches and the other Ruckus and Huawei product lines are not matched; the name, model and serial are the ones discovery reads for every device (the definitions' own identity sources are shown by **Test** only). Checked against invented walks only, not run against a device. |
| MikroTik RouterOS, VyOS, Ubiquiti EdgeRouter (EdgeOS) routers (inventory) | host, interfaces | SNMP + ICMP poll (`mikrotik_routeros`, `vyos`, `ubiquiti_edgerouter`: read by their device definitions, `netcontrol/device_definitions/`; no SSH driver of their own) | Yes (ICMP) | Yes | Full pipeline over SNMP. Discovery sets the type of a new device: RouterOS by a sysObjectID under MikroTik's enterprise number (`mikrotik` of MIKROTIK-MIB) and an answer to `mtxrLicVersion`, VyOS by the sysObjectID its documentation gives ("A VyOS router always reports 1.3.6.1.4.1.44641"), an EdgeRouter by "EdgeOS" in its description and an answer to `ubntModel` (Ubiquiti documents no sysObjectID). CPU and memory: on all three the standard `hrProcessorLoad` (the mean of the cores) and the `hrStorageRam` row, since none of the vendors has an object of its own; MikroTik's manual lists HOST-RESOURCES-MIB among the MIBs RouterOS answers. Interfaces from IF-MIB as every host. Name, model, serial and version sources: RouterOS `mtxrBoardName`, `mtxrSerialNumber`, `mtxrLicVersion`; VyOS the version after "VyOS" in sysDescr (the documented default description); EdgeRouter `ubntModel`, `ubntSerialNumber`, `ubntVersion`. Gaps: VyOS documents no model or serial number object and no CPU, memory or hardware health object, so a VyOS router that does not answer HOST-RESOURCES-MIB shows no CPU and no memory; Ubiquiti does not document whether EdgeOS answers HOST-RESOURCES-MIB, nor which routers answer UBNT-EdgeMAX-MIB; MikroTik documents neither the sysObjectID nor the sysDescr a router reports, nor which boards answer which health objects; a router whose description was changed (VyOS, EdgeOS) loses its version or is not recognised; MikroTik SwOS devices are not matched; the name, model and serial are the ones discovery reads for every device (the definitions' own identity sources are shown by **Test** only). Checked against invented walks only, not run against a device. |
| APC Smart-UPS through a Network Management Card (inventory) | host (the card's interface), UPS battery and output state | SNMP + ICMP poll (`apc_ups`, no SSH driver: the card's command line is used only by the Upgrades tool); PowerNet-MIB battery status, capacity, runtime, replace indicator, temperature, output status, load and voltage, input voltage and frequency, last transfer cause, and the card's temperature probe; plus the card's SNMP traps (v1 / v2c, and SNMPv3 with the host's SNMPv3 poll user, decoded on arrival) | Yes (ICMP) | Yes | Full pipeline over SNMP. The UPS state is stored per host (`host_vendor_status`), kept as metric samples with hourly / daily rollups, and raises server-side alerts into `monitoring_alerts` / notification channels: on battery, battery low / fault / not present / needs replacing, output off or on bypass, overload, battery temperature (warning 40 °C, critical 50 °C), each resolved when it clears (`netcontrol/integrations/apc/snmp.py`). Traps: Yes. A PowerNet-MIB trap from an `apc_ups` host raises or resolves the same alerts at once (same dedup keys as the poll; communication lost / established too) and triggers an immediate re-poll of the host (`netcontrol/integrations/apc/traps.py`). No CPU or memory (none to read). A trap is acted on only with the community stored for the host (SNMPv3: authenticated with the host's SNMPv3 poll user, exact security level, replay-checked) and from the host's own address (the v1 agent address only through an inventory source). Gaps: outlet groups, humidity and the per-module tables of a parallel / three-phase UPS are not read. `docs/apc-ups.md`. |
| Cato Sockets (inventory, `cato_socket`) | host, interfaces | Ping at the LAN address; SNMP poll once an SNMP profile is assigned (SNMPv3, read-only; Cato requires `authPriv` with SHA-256 and AES-128; Cato sends no traps) | Yes (ICMP) | Yes | Standard MIBs through the `cato_socket` profile (`routes/metrics_engine.py`): CPU from HOST-RESOURCES-MIB `hrProcessorLoad`, memory from the RAM row of `hrStorageUsed` / `hrStorageSize`, uptime from sysUpTime. IF-MIB counters and critical-interface rules. `netcontrol/integrations/cato/snmp.py` reads CATO-SOCKET-MIB for serial, firmware, WAN mapping and state, role, health and tunnel codes. The device card joins WAN ports by ifIndex to IF-MIB, with per-port state history, a warning for each enabled port down and a count for rules. Role and health codes are fixed; tunnel codes have no published state mapping. No HA or tunnel alerts from SNMP. Routing, module, sensor and component tables are not read. Based on the published MIB, not a live Socket. One outage raises one alert: the host's `host_down`, with the matched Cato Socket behind it and no entity-down alert (exceptions in the Cato Networks row above). The host's uptime and SLA are under **Availability & SLA > Devices**, the Cato Socket entity's under **Integrations**. `docs/cato-topology.md#polling-sockets-over-snmp`. |
| Synology NAS on DSM (inventory) | host, interfaces, NAS system / disk / storage / expansion unit / HA state | SNMP + ICMP poll (`synology_dsm`, no SSH driver); CPU and memory through HOST-RESOURCES-MIB; SYNOLOGY-SYSTEM-MIB system, power, fan and thermal status, temperature, model, serial, DSM version and update state; SYNOLOGY-DISK-MIB, SYNOLOGY-RAID-MIB and SYNOLOGY-EBOX-MIB tables; SYNOLOGY-SHA-MIB cluster and heartbeat status | Yes (ICMP) | Yes | Full pipeline over SNMP. The NAS state is stored per host (`host_vendor_status`, kind `synology_dsm`), kept as metric samples with hourly / daily rollups (system and disk temperature, volume use, disks and storage items in trouble), and raises server-side alerts into `monitoring_alerts` / notification channels: system partition, power supply, fan, thermal status, system temperature (Plexus defaults 60 / 70 °C), disk status / health / role, disk bad sectors, disk temperature (55 / 60 °C), volume or pool degraded / crashed, volume full (90 / 95 %), expansion unit power, HA cluster and heartbeat; each resolved when it clears, an item being repaired or scrubbed holds its alert (`netcontrol/integrations/synology/snmp.py`). Traps: not applicable (Synology's MIB guide: DSM does not support SNMP traps), so a fault is seen at the next poll. Gaps: SMART attributes, per-disk / per-volume I/O, SSD cache, iSCSI LUN, services and the NAS's own UPS MIB are not read; volume vs storage pool is told by its name; not run against a live NAS. `docs/synology.md`. |
| ICMP-only hosts | host | ICMP | Yes | Yes | |
| Home Assistant (application probe) | the application (one probe per instance; optionally linked to an inventory host) | Synthetic probe of type `app` over the Home Assistant REST API with a long-lived access token: `GET /api/` (reachability, response time), `GET /api/config` (`state`: a stopping or stopped core is down), the Core / OS / Supervisor update entities read one at a time | Latency (response time of `GET /api/`); no loss or jitter | Through a service that includes the probe (persisted status history, uptime, SLA evaluated on the server); the probe's own down and latency alerts go to `monitoring_alerts` (with a host) or the notification channels | Probe pipeline: results and daily rollups persisted (rollups for the SLA retention), down / slow / certificate alerts server-side. Not run against a live instance: built from the REST API documentation and invented payloads. The update entity ids are derived from the `hassio` integration's source, not a documentation page; a renamed entity reads as "not applicable". `docs/app-monitoring.md`. |
| Jellyfin (application probe) | the server (one probe per instance; optionally linked to an inventory host) | Synthetic probe of type `app`: `GET /health` (reachability, response time; 503 while starting), `GET /System/Info/Public`; with an optional API key `GET /System/Info` (shutting down is down; pending restart) and the count of `GET /Sessions` active in the last 10 minutes | Latency (response time of `GET /health`); no loss or jitter | As Home Assistant | Probe pipeline, as Home Assistant. Not run against a live instance: built from the OpenAPI description, the monitoring documentation and invented payloads. `docs/app-monitoring.md`. |
| Ubuntu LTS, Debian 12/13 and Debian-based (Proxmox VE, Raspberry Pi OS, OpenMediaVault), RHEL, Rocky Linux, Fedora, Arch / Omarchy, any other systemd Linux (inventory server agent) | server agent, configured mounts and systemd services, Docker containers, Linux md arrays, ZFS pools, SMART disks | Agent heartbeat, Linux resource reads, systemd and Docker state, `/proc/mdstat`, `zpool list`, `smartctl -H` | No agent latency/loss/jitter; use inventory ICMP | Agent state does not feed SLA; use inventory ICMP or synthetic probes | CPU, memory and disk feed the metrics pipeline and rollups; each posture report adds samples of CVE counts by severity, pending updates, reboot flag, firewall state and containers by state. Heartbeat, disk, service, container, storage (md degraded/failed/inactive, ZFS pool not ONLINE, SMART failing), package CVE (critical: critical alert, high: warning) and firewall (inactive or allow incoming) alerts use monitoring alerts and notification channels. Latest OS/kernel, updates and firewall posture are shown per host. The agent downloads no CVE data: APT and pacman hosts report their installed packages and Plexus assesses them against the feed it downloads (Canonical for Ubuntu, Debian Security Tracker for Debian 12/13, Arch Security Tracker; [OS CVE feeds](os-cve-feeds.md)); RPM distros read their enabled repositories' DNF security advisories on the host. Debian derivatives that do not identify as `debian` are not assessed unless a feed covers their `ID`; packages a derivative ships itself (Proxmox, Raspberry Pi) are not in Debian's data. Other distributions get health, storage and heartbeat, and their updates/CVEs show as not assessed. Optional local Trivy (downloads its own database). No firmware tracker entry; heartbeat is not host availability. [Linux server monitoring](linux-server-monitoring.md). |
| Windows Server 2019, 2022 and 2025 (inventory server agent) | server agent, configured volumes and Windows services, physical disks, storage pools and virtual disks, automatic updates, pending updates and a needed restart, the three Windows Firewall profiles, Microsoft Defender, known vulnerabilities of the Windows build | Agent heartbeat; CPU, memory, uptime, volume usage, service state and Windows Storage provider health read through WMI on the server, once a minute. Every 30 minutes a posture report: automatic installation setting, pending updates and the restart flag from the Windows Update Agent, each firewall profile's state and default inbound action from the policy in force, Microsoft Defender's running mode, protection and definition age, and the exact build with the installed updates | No agent latency/loss/jitter; use inventory ICMP | Agent state does not feed SLA; use inventory ICMP or synthetic probes | CPU, memory and volume usage feed the metrics pipeline and rollups; heartbeat, disk, service and storage alerts use monitoring alerts and notification channels, as for Linux agents. A stopped, paused or missing service raises the service alert. Degraded or failing storage raises a storage alert. Unreadable health shows as unknown and neither raises nor clears an alert. From the posture report: a firewall profile in use that is off or allows incoming traffic by default raises `server_firewall`, and Microsoft Defender not running, without antivirus or real-time protection, or with definitions older than 7 days raises `server_defender`; pending updates and a needed restart are shown and charted (`server_updates_pending`, `server_reboot_required`) without an alert, as for Linux agents. **Automatic updates** shows whether scheduled installation is configured, without an alert or chart. Unreadable, unrecognized or omitted settings show **Unknown**. A failed read, a value that could not be read, an update count from a search older than 7 days and a posture report older than two hours are unknown: none raises or clears an alert or adds to the history. Administrators can sign the scripts and install a Windows service that starts automatically under Local Service (see `deploy/windows/server-agent/README.md`). Plexus finds the known vulnerabilities of the build from Microsoft's monthly security update documents, which it downloads itself (`docs/os-cve-feeds.md#windows-server`): critical and high ones raise `server_cves_critical` and `server_cves_high`, and a build it cannot judge is not assessed, never clean. Chosen events of the System, Application and Security logs can be sent with the heartbeat (off until the server's administrator names them in the agent's configuration, at most 100 of one log a minute, the number left out stated): they are listed under Monitoring > Events and custom syslog rules alert on them. Gaps: no pre-signed release package, no built-in rule for Windows events, CVE assessment of anything but Windows itself, firewall rule audit, container state or disks hidden by hardware RAID; Defender in passive mode is shown, and the other antivirus product is not checked; uptime is stored with the report but not shown or charted; individual readings under Local Service still need confirmation across the supported versions. No firmware tracker entry; heartbeat is not host availability. |
| Microsoft Hyper-V (Windows server agent on each Hyper-V server) | Servers and virtual machines as devices; failover clusters and datastores as services. Agent 0.9.0 adds Cluster Shared Volumes once per cluster and local VM volumes on standalone servers. One source so a machine keeps its history when it moves. No separate entity for standalone clusters, virtual switches (a switch that is not healthy degrades its server), adapters or virtual disks | Agents report every 5 minutes. Plexus checks availability once a minute and records state changes, outages and uptime. Down: a machine reported off (even for a planned shutdown), a running or paused machine with failed health, a silent server another node reports down, a cluster with no node up and one down, a failed local volume or a shared volume reporting no access. Redirected access is degraded. Unknown: a saved machine, a paused machine without failed health, a node paused in its cluster, a server with no report for over 15 minutes unless reported down, its machines, a volume in maintenance and readings missing after a failed or cut read ([virtualization.md](virtualization.md#availability-of-hyper-v-servers)) | No path latency, loss or jitter. Kept per report with daily rollups: CPU and memory of each server (from the agent's health report), running machines and memory assigned to them, CPU and assigned memory of each running machine, datastore capacity, free and used bytes and % used. A value not read is a gap ([virtualization.md](virtualization.md#usage-history-and-alerts-of-hyper-v-servers)) | Uptime only (topology SLA targets) | `netcontrol/integrations/hyperv/availability.py`, `metrics.py`, `netcontrol/routes/hyperv_monitoring.py`. Built-in server CPU and memory alerts on the inventory host, datastore space alerts at 85% and 95% used, and alert rules on the values (`netcontrol/routes/entity_values.py`). The agent's host volume alert is separate. Limits: a standalone server or a whole cluster that stops is unknown, not down (the host's own polling and the agent heartbeat alert); no disk latency, network traffic, guest memory, file space or checkpoint age of a machine; no server-wide storage total; an agent before 0.7.0 sends no health or use; the state is up to 6 minutes old; built-in levels are fixed; read access for the restricted service account is not confirmed on every Windows Server release and the agent's tests were never run on a server with the role (`deploy/windows/server-agent/README.md#hyper-v`). Each server's Windows version is in Software Versions: see the software table below. |
| Ubuntu LTS (local Plexus server) | Docker containers on the local system daemon, the host's packages, UFW and APT state | Periodic read of Docker lifecycle and health-check state, UFW, APT and the dpkg package list by a sandboxed collector with no network | No | No | Not a topology or inventory status source. Release, kernel, APT updates, UFW and automatic-upgrade posture are shown in Settings → System. Package CVEs: Plexus assesses the reported package list against Canonical's data, which Plexus downloads ([OS CVE feeds](os-cve-feeds.md)); optional Trivy scans local container images (and downloads its own database). With the inventory host of the Plexus server set, alerts go into monitoring alerts and notification channels on that host (report missing / invalid / stale, critical and high package CVEs, UFW inactive or allow incoming, unhealthy containers), and each report adds metric samples (CVE counts by severity, pending updates, reboot flag, firewall state, containers by state) with normal rollups; without it, latest read only. No device firmware version history, availability rollups or SLA evaluation for these readings. Use a [synthetic probe](service-monitoring.md) for Plexus service uptime and SLA. See [Ubuntu host monitoring](ubuntu-host-monitoring.md). |

Firewall rule posture: only OPNsense is checked today. A new config.xml
backup (stored by a collection, or by a config backup policy run, which
downloads config.xml over the source's API key with no SSH and no policy
credential) compares its filter rules with the previous
backup and raises a `monitoring_alerts` alert on the firewall's inventory
host for each rule the change made any-to-any or shadowed (alert type
`opnsense_rule_change`, resolved when a later backup no longer has it;
`docs/opnsense-topology.md#rule-change-alerts`). The rule counters are
kept per host across counter resets (`opnsense_rule_counters`) and a rule
without a hit for 90 tracked days is flagged in the rule view; that flag
is view-only and raises no alert. Gap: no other vendor's rule base (Meraki
L3 rules, Cato, FMC access policies, Panorama security rules, cloud
security groups) is checked for any-to-any or shadowed rules, and none
keeps rule hit history.

IPAM names: an OPNsense collection with Config backup on also stores the
firewall's DNS names and DHCP reservations (Unbound overrides, Dnsmasq
hosts, ISC static mappings, Kea reservations, read from config.xml) as the
allocations of an `opnsense` IPAM source, next to the DHCP leases of its
`opnsense` DHCP server; both are fed by the collection and never synced or
pushed to (`docs/opnsense-topology.md#dns-names-and-dhcp-reservations`).

Tunnel traffic: the API-collected tunnels and connections that report
traffic (in / out bits per second, stored in the same topology metrics
store, daily rollups and charts as OPNsense's) are OPNsense tunnels and
OpenVPN servers (from byte counters), Cato Socket WAN links and IPsec site
tunnels (`accountMetrics` `bytesUpstream` / `bytesDownstream`), Meraki
AutoVPN tunnels (`appliance/vpn/stats` usage, 20-minute windows), AWS
site-to-site VPN connections (CloudWatch `TunnelDataIn` / `TunnelDataOut`)
and Direct Connect connections (`ConnectionBpsIngress` / `Egress`), and
Azure gateway connections (site-to-site, VNet-to-VNet, ExpressRoute) and
ExpressRoute circuits (Azure Monitor `BitsInPerSecond` / `BitsOutPerSecond`),
the vendor's own buckets stored once each
(`netcontrol/integrations/link_metrics.py`). Cisco IOS, IOS XE, ASA and
FTD inventory hosts store per-peer IPsec rates as metric samples (see
`docs/monitoring.md#cisco-ipsec-tunnels`). Gap: Meraki third-party IPsec
peers (no statistics in `appliance/vpn/stats`), FMC, Panorama and Appgate
tunnels, AWS transit gateway attachments and Direct Connect virtual
interfaces, and the GCP HA VPN tunnels and Interconnect attachments
(Cloud Monitoring has per-tunnel `vpn.googleapis.com/network/sent_bytes_count`
/ `received_bytes_count` and Interconnect attachment byte counters; not
read) store no traffic. The pipeline is generic: a
normaliser that puts a `traffic` block (byte counters), `in_bps` /
`out_bps` metrics or bucketed `metric_samples` on an edge or node gets them
stored, rolled up and charted without further changes.

### Source status reads

A full collection of a topology source runs hourly by default, so an
entity that goes down could take up to an hour to show as down. Between
collections, each source with a status read gets one every
`source_status_interval_seconds` (Settings > Monitoring, 300 s by default,
never below the monitoring minimum interval, 0 off; a Meraki or Cato
source can set its own in its edit form, `status_interval_seconds`). It
asks only the calls that carry state, builds them with the vendor's own
normaliser onto the last stored collection, and feeds the same
availability tracker (transitions, uptime, root cause, mutes, alerts into
`monitoring_alerts` / notification channels). It stores no snapshot and
never adds or removes an entity (`netcontrol/routes/source_status.py`,
`docs/monitoring.md#source-status-reads`).

| Vendor / source | Status read | Calls per read | Notes |
|---|---|---|---|
| F5 BIG-IP | No | None | State, service traffic, health and certificate expiry are read on collection. The default inventory import uses source status, not a separate poll. |
| Cisco ACI | No | None | Manual and scheduled collections update state and health scores. Imported devices use APIC status by default. The [fault feed](cisco-aci.md#apic-faults) does not refresh availability. |
| Cisco Catalyst SD-WAN | No | None | Availability changes with each collection. The [Manager alarm feed](cisco-sdwan.md#manager-alarms) does not refresh it. Imported hosts use the source and device UUID, with no address-based linking or separate device poll by default. |
| Cisco Meraki | Yes | `devices/statuses`, `uplinks/statuses`, `appliance/vpn/statuses` (3 organization calls, paginated) | Devices, uplinks, AutoVPN and third-party VPN tunnels. Same paced client as the alert poll. A refused uplink or VPN call is one warning (those keep their state); a refused device status call fails the read. |
| Cato Networks | Yes | `accountSnapshot` sites query (1 GraphQL call; the reduced queries when the full one is refused, each one warning) | Sites, Sockets, WAN links and IPsec tunnels. |
| AWS | Yes | Per region: `ec2:DescribeInstanceStatus` (`IncludeAllInstances`), `DescribeVpnConnections`, `DescribeTransitGatewayAttachments`, `DescribeVpcPeeringConnections`, `directconnect:DescribeConnections`, `DescribeVirtualInterfaces` | Instances, VPN connections (with tunnel telemetry), TGW / VGW attachments, VPC peerings, Direct Connect connections and circuits. Needs `ec2:DescribeInstanceStatus` (the discovery does not; the EC2 status alert feed does); an access-denied call is one warning. Not refreshed: managed services, NAT and Direct Connect gateways, gateway associations (discovery only). |
| Azure | Yes | ExpressRoute circuits (list all), gateway connections of each resource group that has one, VNet peerings of each VNet that has one | Same `Microsoft.Network` read permissions as the discovery. Not refreshed: VMs, gateways, firewalls, NAT gateways, managed services (discovery only). |
| GCP | No | None | Gap: a reduced read exists (`vpnTunnels.aggregatedList`, `interconnectAttachments.aggregatedList`, `instances.aggregatedList`) but is not wired yet; state changes with the hourly discovery. |
| Cisco FMC, Palo Alto Panorama, Appgate SDP | No | None | Gap: the state comes from calls the collection makes per device (FMC device health and `health/tunnelstatuses`, Panorama per-firewall operational commands, Appgate `/appliances/status`); not split out of the collection yet. Their state changes with the collection; a firewall that is an inventory host is polled every 5 minutes. |
| OPNsense | No | None | Gap: the status endpoints (`routes/gateway/status`, the tunnel and CARP status calls) are read by the collection only; a firewall that is an inventory host gets its health every monitoring poll. |

### Muting and removal of API-collected entities

Both live in the shared topology availability tracker, so they behave the
same for every source (`docs/meraki-topology.md#muting`,
`docs/meraki-topology.md#removed-entities`). Inventory hosts use
acknowledge and Suppressions instead.

| Vendor / source | Mute (entity or site, server-side, no alert or notification while muted) | Removed when gone at the source | Faster than the next collection |
|---|---|---|---|
| F5 BIG-IP | Yes | Devices, HA links and services require complete availability data, including member readings. Certificates require a complete assignment and file list. Incomplete reads preserve unseen records of the affected types. | No |
| Cisco ACI | Yes | No. APIC can hide objects from the account. An unseen device or connection becomes unknown, not recovered or removed. | No |
| Cisco Catalyst SD-WAN | Yes | No. A Manager account can lose visibility of devices and paths; missing entries become unknown. | No |
| Cisco Meraki | Yes | Yes: devices at any stored collection; uplinks and tunnels when no organization-wide call failed | Yes, for a device that had an open Meraki alert: confirmed with one API call by the alert poll, about a minute |
| Cato Networks | Yes | Yes, at a collection with no warnings (a refused `accountMetrics` link measurement aside) and no site marked not collected | No |
| Cisco FMC, Palo Alto Panorama, Appgate SDP | Yes | Yes, at a collection with no warnings | No |
| OPNsense | Yes (muting the firewall covers its CARP groups and their failover warnings, its services, its certificates with their expiry alerts, its IDS alerts and its rule change alerts) | Yes, at a collection with no warnings other than informational ones (an incomplete security audit, a pending firmware update, audit findings, config.xml not stored, a CARP VIP in INIT or a CARP demotion, certificates expiring, certificates read from config.xml or not read on a release without the trust API) | No |
| AWS, Azure, GCP | Yes | Partly: at a discovery with no warnings and no *not collected* network (a peered VPC or VNet outside the collected accounts and regions). One failed region or account, or one such peering, keeps everything of that cloud `unknown` until the retention cleanup. Gap: removal per account and region | No |

When a collection cannot confirm removal, most sources mark the missing
entity `unknown` until it returns or retention cleanup removes it. BIG-IP
keeps the last state for uptime and the last traffic group role for
failover comparisons. An explicit `unknown` reading is different: that
time is excluded from uptime.

### Certificate expiry

Certificates a device uses are tracked as `certificate` entities of the
device in the same tracker: `up` while valid, `degraded` from 30 days
before the end and once expired (never `down`, so expiry is no downtime in
uptime or SLA figures). The alert is on the expiry tier, server-side into
`monitoring_alerts` (the device's inventory host) or the notification
channels: a warning from 30 days, critical from 7 days and once expired,
each tier once (also on first sight), resolved by a renewal or when the
certificate is replaced and removed; mutes apply.

| Vendor / source | Certificates tracked | Source | Notes |
|---|---|---|---|
| F5 BIG-IP | Certificate and chain files in use by virtual servers | Client and server SSL profiles, including inheritance, and SSL certificate files | [Expiry alerts](f5-big-ip.md#virtual-server-certificates) at 30 days, 7 days and expiry. Unused files are shown on the appliance only. |
| OPNsense | Yes: certificates in use, and the CAs a tracked certificate or a service depends on; unused and user certificates are listed only | `trust/cert/search`, `trust/ca/search` (24.7+; the private keys in the answer are dropped at once), else the `<cert>` / `<ca>` of `config.xml` | Days left worked out at each collection; fixed thresholds. `docs/opnsense-topology.md#certificates`. |
| Inventory hosts, every vendor (Cisco IOS / IOS XE / NX-OS / ASA / FTD, Juniper, Arista, Fortinet, PAN-OS, Meraki and Cato devices in the inventory, OPNsense, APC ...) | Yes: the certificate each host presents on its management address on the configured TLS ports (443 by default; more per group and per host; a host or group can opt out) | A TLS handshake from the Plexus server, daily by default (`netcontrol/cert_inventory.py`, the certificate inventory); nothing sent after the handshake; hosts whose address awaits an admin's confirmation are not contacted | Server-side alerts into `monitoring_alerts` on the host: `cert_expiry` warning / critical / expired with configurable thresholds (30 / 7 days by default), each tier once, resolved when the renewed certificate is read; `cert_weak` (RSA under 2048 bits, SHA-1 / MD5 signature; info, can be turned off); `cert_changed` (off by default). No second expiry alert for a port a synthetic probe with certificate alerts watches, or an OPNsense certificate the tracker above alerts on. Manual entries for certificates no handshake reaches. Vendor-neutral: checked against invented local TLS servers in the tests, not a live device of each vendor. `docs/certificate-monitoring.md`. |
| Cloud and controller certificates (Cato, AWS, Azure, Meraki, FMC, Panorama, Appgate, GCP) | No (a certificate an inventory host of these serves on its address is checked as above; a manual entry covers the rest) | None | Gap. Candidates: AWS Certificate Manager (`ListCertificates`, `NotAfter`, `InUseBy`), Azure Key Vault / App Service certificates, FMC / FDM internal certificates, VPN (IKE) and RADIUS (EAP) certificates, which no TLS handshake to the management address reads. |

### Hardware module health

The monitoring poll of an inventory host reads the operational state of
its hardware modules (line cards, supervisors, sub-modules) over SNMP and
raises one server-side `module_down` alert per module that is not working
into `monitoring_alerts` / notification channels (critical, suppressible by
metric), resolved when the module reads OK, is disabled by an operator, or
is gone from a table the poll read; a poll that read no table raises and
resolves nothing. The count is the `module_down` metric sample and alert
rule metric (`netcontrol/module_health.py`,
`docs/monitoring.md#hardware-module-health`). It is the state-based
backstop of the module syslog rules: it also finds a module that never came
up after a reload, or whose message was lost.

| Vendor / platform | Module health | Source | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE / NX-OS / IOS XR (inventory: `cisco_ios`, `cisco_xe`, `cisco_nxos`, `cisco_xr`) | Yes | CISCO-ENTITY-FRU-CONTROL-MIB `cefcModuleOperStatus` (one walk per poll; rows of entity class module), `cefcModuleAdminStatus` to tell an operator's power-off, names and models from ENTITY-MIB `entPhysicalName` / `entPhysicalDescr` / `entPhysicalModelName` for the modules down only | Every `ModuleOperType` value classified (OK, passing, admin, down) in `netcontrol/module_health.py`; the `okBut...` states (diagnostics, power over budget, integrity check) are working modules and raise no module alert. Tested with invented rows, not a live chassis. |
| Juniper Junos (inventory: `juniper`, `juniper_junos`) | Yes | JUNIPER-MIB `jnxFruTable`: `jnxFruState` (one walk), `jnxFruType` of the present rows to keep the modules (FPC, PIC, routing engine, control, fabric and forwarding boards), `jnxFruName` and `jnxFruOfflineReason` (an operator's offline) for the modules down | Fans, power supplies and empty slots are not modules. Tested with invented rows, not a live device. |
| Cisco ASA / FTD | No | None | Gap: support for the module table not confirmed from Cisco's ASA / FTD MIB documentation; not implemented by guess. |
| Arista EOS | No | None | Gap. EOS lists ENTITY-STATE-MIB as supported, but `entStateOper` is indexed over every physical entity (ports, sensors, transceivers), so a bounded read needs the module rows first; which entity classes EOS populates is not documented. |
| HPE Aruba AOS-CX / AOS-Switch | No | None | Gap: no module operational-state object confirmed from the HPE Aruba MIB documentation yet; not implemented by guess. |
| Fortinet, PAN-OS, Netgear, Dell OS10, ExtremeXOS, HPE Comware, Ruckus ICX, Huawei S series, Ubiquiti EdgeSwitch, MikroTik RouterOS, VyOS, Ubiquiti EdgeRouter, Aruba Instant On, OPNsense, APC UPS, Synology NAS, ICMP-only | No | None | Not read (no request is sent): fixed-configuration devices or no documented module state object. |
| Cato Sockets (`cato_socket`) | No | None | Not read: the type is on the poll's not-read list (`netcontrol/health_checks.py`). |
| Meraki, AWS, Azure, GCP and other API sources | n/a | n/a | No hardware modules the operator manages (device health comes from the vendor's own status, see Availability and SLA). |

Gaps for every vendor: a module that leaves the table without ever
reading not OK raises nothing (needs a stored baseline of the modules).
Stack members (Cisco CISCO-STACKWISE-MIB) and supervisor redundancy state
(CISCO-RF-MIB) are read by the HA check below.

### Power supplies, fans and temperature

The monitoring poll of an inventory host reads the state of its power
supplies, fans and temperature sensors over SNMP and raises one server-side
alert per item into `monitoring_alerts` / notification channels:
`power_supply_down` (critical), `fan_down` (warning), `temperature_alarm`
(the device's warning or critical), suppressible by metric. Each resolves
when the item reads OK or is turned off / locked by an operator, or is gone
from a table the poll read; a poll that read no table raises and resolves
nothing, and a table read empty counts as "no items" (its open alerts
resolve) only at the third empty poll in a row. The counts are metric
samples, with hourly and daily rollups, and alert rule metrics
(`netcontrol/environment_health.py` on `netcontrol/snmp_health.py`, the
plan per device type in `netcontrol/health_checks.py`;
`docs/monitoring.md#power-supplies-fans-and-temperature`). It is the
state-based backstop of the power supply and fan syslog rules and of the
traps. None of it has been run against a live device: every table is tested
with invented rows shaped as its MIB text defines them.

| Vendor / platform | Power supplies | Fans | Temperature | Notes |
|---|---|---|---|---|
| F5 BIG-IP | Failed count, critical | Failed count, warning | Hottest reading; critical at a sensor's own high limit | [Reporting appliance only](f5-big-ip.md#appliance-health), from `sys/hardware` at collection. A partial list can show failure without confirming recovery. |
| Cisco IOS / IOS XE / NX-OS / IOS XR / ASA / FTD | CISCO-ENVMON-MIB `ciscoEnvMonSupplyState`, else CISCO-ENTITY-FRU-CONTROL-MIB `cefcFRUPowerOperStatus` (rows not on kept when `entPhysicalClass` is powerSupply(6); `cefcFRUPowerAdminStatus` off(2) is an operator's) | `ciscoEnvMonFanState`, else `cefcFanTrayOperStatus` | `ciscoEnvMonTemperatureState` (warning, critical, shutdown), else CISCO-ENTITY-SENSOR-MIB `entSensorThresholdEvaluation` of celsius sensors (minor: warning; major, critical: critical) | Every CiscoEnvMonState, PowerOperType and fan tray value classified. Which table a model answers (ENVMON on IOS / IOS XE; FRU and sensor tables on NX-OS) is not confirmed per platform; the poll takes the first that has rows. ASA / FTD answers not confirmed. |
| Juniper Junos | JUNIPER-MIB `jnxFruState` of FRU types powerEntryModule(7), powerDistributionUnit(17), powerSupplyModule(18) | `jnxFruState` of fan(13) | Gap | One walk of `jnxFruTable` shared with module health; `jnxFruOfflineReason` tells an operator's offline. Gap: JUNIPER-MIB gives temperature readings (`jnxOperatingTemp`) but no per-sensor threshold or state. |
| Arista EOS | ENTITY-STATE-MIB `entStateOper` of entities of class powerSupply(6); `entStateAdmin` locked(2) is an operator's | ARISTA-ENTITY-SENSOR-MIB `aristaFanStateOper` | ENTITY-STATE-MIB `entStateAlarm` (critical / major: critical; minor / warning: warning) of sensors whose `entPhySensorType` is celsius | EOS lists ENTITY-STATE-MIB as supported; which entities it fills, and whether it sets `entStateAlarm` on sensors (its `aristaEntSensorAlarm` notification carries it), is not confirmed on a device. |
| PAN-OS | `entStateOper` of powerSupply(6) entities | `entStateOper` of fan(7) entities | `entStateAlarm` of celsius sensors | PAN-OS documents ENTITY-STATE-MIB on the PA-7000 and PA-5450 (PA-3400 from 11.1): other models answer nothing and raise nothing (gap). |
| Fortinet FortiOS | FORTINET-FORTIGATE-MIB `fgHwSensorEntAlarmStatus` of sensors named as a supply (`PS1`, `PSU`, `power supply`) | of sensors named as a fan | of sensors named as a temperature (`temp`, `DTS`, `thermal`) | The table has a name and an alarm flag, no type and no severity: the kind comes from the name (a convention, not the MIB) and temperature alarms are warnings. |
| HPE Aruba AOS-Switch / ProCurve | HP-ICF-CHASSIS `hpicfSensorStatus` of sensors whose `hpicfSensorObjectId` is icfPowerSupplySensor | icfFanSensor | icfTemperatureSensor (warning(3): warning; bad(2): critical) | FAN-MIB / POWERSUPPLY-MIB not read (the sensor table covers both). |
| HPE Aruba AOS-CX | ARUBAWIRED-POWERSUPPLY-MIB `arubaWiredPSUStateEnum` | ARUBAWIRED-FAN-MIB `arubaWiredFanStateEnum` | Gap | `faultAbsent(2)` is taken as an empty bay, as `empty(12)`. Gap: `arubaWiredTempSensorState` is a free string the MIB does not enumerate. Fan trays (`arubaWiredFanTrayStateEnum`) not read: the fans are. |
| Netgear managed switches (`netgear_prosafe`) | NETGEAR-BOXSERVICES-PRIVATE-MIB `boxServicesPowSupplyItemState` | `boxServicesFanItemState` | `boxServicesTempSensorState` (low, warning: warning; critical, shutdown: critical) | Gap: smart switches (`netgear_smart`, a MIB under another branch) and access points not read. |
| Dell SmartFabric OS10 (`dell_os10`) | DELLEMC-OS10-CHASSIS-MIB `os10PowerSupplyOperStatus` (up: OK; down, lowerLayerDown, failed: down; notPresent: an empty bay) | `os10FanOperStatus`, a row per fan | Gap | `os10ChassisTemp` is a value in degrees with no state or threshold object: stored as the reading `custom_os10_chassis_temperature` (a custom alert rule can use it), no built-in alert. Fan trays (`os10FanTrayOperStatus`) not read: the fans are. The tables have no name column. |
| ExtremeXOS (`extreme_exos`) | EXTREME-SYSTEM-MIB `extremePowerSupplyStatus` (presentOK: OK; presentNotOK: down; notPresent: an empty bay) | `extremeFanOperational` | `extremeOverTemperatureAlarm`, one alarm for the enclosure (warning) | `extremeCurrentTemperature` is also stored as the reading `custom_exos_temperature`. Gap: the module revision read lists three power supply states; a value a newer revision adds neither raises nor clears an alert. The tables have no name column, and how a stack numbers its rows is not in the MIB. |
| HPE Comware (`hp_comware`) | HH3C-LswDEVM-MIB `hh3cDevMPowerStatus` (active: OK; deactive: down; not-install, unsupport: not an item) | `hh3cDevMFanStatus` | Gap | Gap: `hh3cLswSysTemperature` and `hh3cEntityExtTemperature` give a value whose unit the MIB does not state and no alarm state; `hh3cEntityExtErrorStatus` has a sensor error state but a row for every physical entity, ports included, with nothing in the MIB to tell the sensors: not read. |
| Ruckus ICX (`ruckus_fastiron`) | FOUNDRY-SN-AGENT-MIB `snChasPwrSupplyOperStatus` (normal: OK; failure: down; other: neither) | `snChasFanOperStatus`, the same states | Gap | `snChasActualTemperature` (units of 0.5 degrees) is stored as the reading `custom_fastiron_temperature`; `snChasWarningTemperature` and `snChasShutdownTemperature` are thresholds with no alarm state. A row not OK is named by its description column. Gap: on a stack the per-unit tables (`snChasPwrSupply2Table`, `snChasFan2Table`) and the per-sensor `snAgentTemp2Table` are not read. |
| Huawei S series (`huawei_vrp`) | HUAWEI-ENTITY-EXTENT-MIB `hwEntityPwrState` (supply: OK; notSupply: down; sleep, unknown: neither) | `hwEntityFanState` (normal, abnormal) | Gap | Items are named by slot and number ("Fan 0.1"). Gap: `hwEntityPwrPresent` / `hwEntityFanPresent` are not read and the MIB does not say what state an empty bay gives; `hwEntityTemperature` is a value per physical entity with a threshold and no alarm state: not read. |
| Ubiquiti EdgeSwitch (`ubiquiti_edgeswitch`) | UBNT-EdgeMAX-MIB `ubntPsuOperStatus` (up, down) | Gap | Gap | The MIB gives a fan speed and a temperature with no state: the slowest `ubntFanRpm` is the reading `custom_edgeswitch_fan_rpm`, the hottest `ubntThermTemperature` `custom_edgeswitch_temperature` (a custom alert rule can use either). Gap: the MIB does not say which switches answer it, nor what an empty power bay gives. |
| MikroTik RouterOS (`mikrotik_routeros`) | MIKROTIK-MIB `mtxrHlPowerSupplyState` ("PSU state ok": true OK, false down), one item named "Power supply 0" | Gap | Gap | `mtxrHlBackupPowerSupplyState` is the reading `custom_routeros_backup_psu_ok` (1 OK, 0 not; a device may have one power item from one object only, so a custom alert rule covers the backup supply). `mtxrHlTemperature` and `mtxrHlProcessorTemperature` are `custom_routeros_temperature` and `custom_routeros_cpu_temperature`, `mtxrHlFanSpeed1` / `2` `custom_routeros_fan1_rpm` / `fan2_rpm`: values with no state or threshold. Gap: the MIB gives the temperatures one decimal place and no unit; `mtxrGaugeTable` (a name, a value and one of six units per row) is not read, and MikroTik does not document which boards answer it or the objects above. |
| VyOS (`vyos`) | Gap | Gap | Gap | VyOS publishes no MIB of its own and documents no power supply, fan or temperature object; not implemented by guess. |
| Check Point Gaia | `powerSupplyStatus` (Up / Down) | `fanSpeedSensorStatus` | `tempertureSensorStatus` | [Check Point SNMP Best Practices](https://sc1.checkpoint.com/documents/PDF/CP_SNMP_BestPracticesGuide.pdf) and CHECKPOINT-MIB. Out of range raises an alert; a sensor read error neither raises nor clears one. Temperature in °C, voltage status and RAID volume and disk states are additional readings where available. |
| SonicWall SonicOS | Gap | Sensor readings only | Sensor readings only | [SonicWall MIBs](https://www.sonicwall.com/support/knowledge-base/sonicwall-oid-values-from-the-mib-files/kA1VN0000000HVZ0A2): SONICWALL-FIREWALL-IP-STATISTICS-MIB names each sensor, its value and unit. Mixed units, no documented alarm thresholds or separate supply state. |
| WatchGuard Firebox | Gap | Gap | Gap | [Fireware enterprise MIBs](https://www.watchguard.com/help/docs/help-center/en-US/Content/en-US/Fireware/basicadmin/snmp_mibs_details_c.html): FireCluster reports hardware health per member, without component states or alarm thresholds. |
| Eaton UPS, Vertiv Liebert UPS (`eaton_ups`, `vertiv_ups`) | n/a | UPS-MIB `upsAlarmFanFailure` | UPS-MIB `upsAlarmTempBad`; `upsBatteryTemperature` | [RFC 1628](https://www.rfc-editor.org/rfc/rfc1628) well-known alarms in `upsAlarmTable`: fan, temperature, input, output, bypass, charger, fuse, general fault, failed test and lost communication raise one `ups_fault` alert that names them; battery temperature uses the APC thresholds. Not items of the power supply, fan or temperature checks. |
| Raritan PX power strip (`raritan_pdu`) | Gap | Gap | Gap | PDU2-MIB inlet sensor states only (see the availability table). External sensors are one table of mixed kinds; not read. |
| Server Technology PRO power strip (`servertech_pdu`) | Sentry4-MIB `st4InputCordStatus` per input cord | `st4FanSensorStatus` | `st4TempSensorStatus` | [Sentry4-MIB](https://www.servertech.com/support/sentry-mib-oid-tree-downloads) DeviceStatus: lost, read error, unreachable, power error, breaker tripped, fuse blown, low or high alarm, limit, memory, profile and conflict states are down; warnings and a read in progress raise nothing; purged and never connected rows are left out. |
| Supermicro server BMC (`supermicro_bmc`) | ATEN-IPMI-MIB `psuStatus` (fail: down; good: OK) | Gap | Gap | [Supermicro's BMC MIB](https://www.supermicro.com/products/accessories/software/SMT_MIB.zip) (`IPMI-SNMP-Agent.mib`). Its sensor table gives every fan, temperature and voltage a name, a reading and thresholds as text, with no unit, sensor type or state: each is the reading `custom_bmc_sensor`, and none raises a fan or temperature alert. The slowest `fanRPM1` of the power supplies is `custom_bmc_psu_fan_rpm` (a custom alert rule can use it). Disks: `fwState` per disk (`custom_bmc_disk_state`), the highest `predictedFailCount` (`custom_bmc_disk_predicted_failures`) and each RAID volume's `state` (`custom_bmc_volume_state`) are readings; their codes are not ordered by severity. Gap: no object for the server's overall health. |
| Dell iDRAC, HPE iLO, Lenovo XClarity Controller | Gap | Gap | Gap | The vendors' MIB text was not reviewed (see the monitoring table above); not implemented by guess. |
| TrueNAS (`truenas`) | Gap | Gap | Own reader: TRUENAS-MIB `hddTempValue` per drive (thousandths of a degree Celsius), the Synology disk temperature alert (55 °C / 60 °C, Plexus defaults) | The MIB has no fan, power supply or system temperature object. |
| Ruckus SmartZone (`ruckus_smartzone`), Extreme wireless controller (`extreme_wireless`), Ubiquiti UniFi AP (`ubiquiti_unifi_ap`) | Gap | Gap | Gap | Ruckus documents the controller's fan and temperature state as trap objects only; the Extreme and Ubiquiti modules have no hardware object. Nothing is read by guess. |
| Printer (`printer`), APC NetBotz Rack Monitor (`apc_netbotz`), Vertiv Geist environmental monitor (`geist_watchdog`) | n/a | n/a | PowerNet-MIB `memSensorsAlarmStatus` (warning: warning; critical: critical) on APC; gap on the others | The APC state covers a sensor's temperature and humidity together. A printer's own alerts (`prtAlertSeverityLevel`) and an APC contact input's alarm are readings. The Geist MIB was not reviewed: nothing is read by guess. |
| NetApp ONTAP (`netapp_ontap`), QNAP NAS (`qnap_nas`) | Gap | Gap | Gap | The vendors' MIB files were not reviewed (see the monitoring table above); not implemented by guess. |
| Ubiquiti EdgeRouter (`ubiquiti_edgerouter`) | UBNT-EdgeMAX-MIB `ubntPsuOperStatus` (up, down) | Gap | Gap | As the EdgeSwitch: the slowest `ubntFanRpm` is the reading `custom_edgeos_fan_rpm`, the hottest `ubntThermTemperature` `custom_edgeos_temperature`. Gap: the MIB does not say which routers answer it, nor what an empty power bay gives. |
| Aruba Instant On | Gap | Gap | Gap | No MIB reference for its environment tables found; not implemented by guess. |
| OPNsense | n/a | n/a | Over its API | The hottest sensor is the `fw_temperature_c` sample (see OPNsense firewall metrics); not read again over SNMP. |
| APC UPS | n/a | n/a | Own reader | Battery temperature and the UPS state are `netcontrol/integrations/apc/snmp.py`. |
| Synology NAS (`synology_dsm`) | Own reader: SYNOLOGY-SYSTEM-MIB `powerStatus`; SYNOLOGY-EBOX-MIB `eboxPower`, `eboxRedundantPower` of expansion units | Own reader: `systemFanStatus`, `cpuFanStatus` | Own reader: `thermalStatus`, `temperature` (system), `diskTemperature` (each disk) | Not the generic environment tables; alerts `synology_power`, `synology_expansion_power`, `synology_fan`, `synology_thermal`, `synology_temperature`, `synology_disk_temperature` (`netcontrol/integrations/synology/snmp.py`). `powerStatus` is one value for all supplies: which supply failed is not told. |
| Cato Sockets (`cato_socket`) | n/a | n/a | n/a | Not read: the type is on the poll's not-read list. |
| Meraki, AWS, Azure, GCP and other API sources | n/a | n/a | n/a | No hardware the operator monitors over SNMP. |

Gaps for every vendor: a supply pulled from its bay leaves the table and
its alert resolves (as an empty bay, it is not an item).

### Optics and PoE

The monitoring poll of an inventory host reads the alarm state of its
transceivers' light levels and its Power over Ethernet ports and power
sources over SNMP, and raises one server-side alert per item into
`monitoring_alerts` / notification channels: `optic_level_alarm` (the
device's warning or critical: a receive or transmit level outside the
thresholds the device holds for the optic), `poe_port_fault` (warning),
`poe_supply_down` (critical) and `poe_budget_high` (warning: the
consumption at the device's `pethMainPseUsageThreshold`, else 90%),
suppressible by metric. Each resolves when the item reads OK, disabled, or
gone from a table read completely; an optic in alarm on a port that is
admin down is not an alert. The counts are metric samples and alert rule
metrics (`netcontrol/environment_health.py`, `netcontrol/poe_health.py`;
`docs/monitoring.md#optics`, `docs/monitoring.md#power-over-ethernet`).
They are the polled backstop of the PoE and optic syslog and trap rules and
of the sensor traps that name no sensor type: the temperature and optical
power sensors are polled, other sensor types are not. Not run against a
live device.

| Vendor / platform | Optics | PoE | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE | CISCO-ENTITY-SENSOR-MIB `entSensorThresholdEvaluation` of dBm(14) sensors (minor: warning; major, critical: critical) | POWER-ETHERNET-MIB `pethPsePortDetectionStatus`, `pethMainPseOperStatus`, consumption against `pethMainPsePower` | The threshold table is walked once per poll for optics and (where ENVMON has no rows) temperature. The port of a sensor is found through ENTITY-MIB (`entPhysicalContainedIn`, `entAliasMappingIdentifier`): not confirmed per platform that the alias mapping is filled. |
| Cisco NX-OS / IOS XR / ASA / FTD | as IOS | Not read | No PoE ports. |
| Juniper Junos | JUNIPER-DOM-MIB `jnxDomCurrentAlarms` / `jnxDomCurrentWarnings` receive and transmit power bits (alarm: critical; warning: warning), per ifIndex | POWER-ETHERNET-MIB | Whether EX switches fill POWER-ETHERNET-MIB is not confirmed. Lane alarms (`jnxDomCurrentLaneTable`, multi-lane optics) not read. |
| Arista EOS | ENTITY-STATE-MIB `entStateAlarm` of sensors named Rx / Tx power (ARISTA-ENTITY-SENSOR-MIB thresholds set it) | POWER-ETHERNET-MIB | ENTITY-SENSOR-MIB has no dBm type: an optic is told by its sensor name (a convention seen in EOS sensor names, not the MIB). |
| PAN-OS | as Arista, where ENTITY-STATE-MIB is filled | Not read | No PoE ports. |
| HPE Aruba AOS-Switch / ProCurve | HP-ICF-TRANSCEIVER-MIB `hpicfXcvrAlarms` receive and transmit power bits, when `hpicfXcvrDiagnostics` is dom(1) | POWER-ETHERNET-MIB | |
| HPE Aruba AOS-CX | Gap | POWER-ETHERNET-MIB | Gap: no transceiver light-level table in the ARUBAWIRED MIBs retrieved; ARUBAWIRED-POE-MIB not read (the standard MIB is tried). |
| Fortinet FortiOS, Netgear | Gap | POWER-ETHERNET-MIB | Gap: no transceiver light-level table in the MIBs retrieved. |
| Any other SNMP platform | Not read | POWER-ETHERNET-MIB | A switch without PoE costs one walk of each table an hour once confirmed empty. |
| APC UPS, Synology NAS, ICMP-only; Cato, Meraki, AWS, Azure, GCP and other API sources | n/a | n/a | |

Gaps for every vendor: POWER-ETHERNET-MIB does not map a PoE port to its
interface, so a port is named by group and port number; an optic whose
port cannot be found (a Cisco device that does not fill
`entAliasMappingIdentifier`) alerts whatever the port's state.

### BGP peers and OSPF neighbors

The monitoring poll reads the BGP peers and OSPF neighbors of every
SNMP-polled inventory host (any device type but a UPS or an ICMP-only host)
and raises one critical server-side alert per peer (`bgp_peer_down`) or
neighbor (`ospf_neighbor_down`), resolved when it is up again, stopped by
an operator, or gone from the table (`netcontrol/routing_health.py`;
`docs/monitoring.md#bgp-peers-and-ospf-neighbors`). A peer never
established (neither the device's established-transitions counter nor
Plexus has seen it up) is not alerted; an OSPF neighbor alerts after two
polls in a non-healthy state, and a neighbor seen healthy that left the
table alerts as gone for 24 hours. Not run against a live device.

| Vendor / platform | BGP | OSPF | Notes |
|---|---|---|---|
| Cisco (all inventory types) | CISCO-BGP4-MIB `cbgpPeer3State` (every VRF, IPv4 and IPv6; the message names the VRF), else `cbgpPeer2State` (IPv4 and IPv6), else BGP4-MIB `bgpPeerState` | OSPF-MIB `ospfNbrState` | Gap: on software without `cbgpPeer3Table`, peers in VRFs that only an SNMP context shows. |
| Juniper Junos | BGP4-V2-MIB-JUNIPER `jnxBgpM2PeerState` (all routing instances, IPv4 and IPv6), else `bgpPeerState` | `ospfNbrState` | `jnxBgpM2PeerStatus` halted(1) is an operator's stop. |
| Arista EOS | ARISTA-BGP4V2-MIB `aristaBgp4V2PeerState`, else `bgpPeerState` | `ospfNbrState` | |
| Fortinet, PAN-OS, HPE Aruba, Netgear and any other SNMP platform | `bgpPeerState` | `ospfNbrState` | Whether each answers BGP4-MIB / OSPF-MIB is not confirmed; a device that never answers a table costs one walk of it an hour after its third empty poll. |
| APC UPS, Synology NAS, ICMP-only | Not read | Not read | |
| Cato, Meraki, AWS, Azure, GCP and other API sources | n/a | n/a | Tunnels and peers of API sources are in their own availability tracking. |

The memory of peers and neighbors seen up, and of rows pending the
two-poll rule, is kept in the database for every vendor alike
(`netcontrol/health_memory.py`, table `health_memory`): a restart of
Plexus neither hides a peer down across it nor resolves a gone neighbor's
alert.

Gaps for every vendor: OSPFv3 neighbors (OSPFV3-MIB).

### EIGRP, IS-IS, IP SLA and IPsec tunnels

The monitoring poll reads the EIGRP neighbors, IS-IS adjacencies and IP
SLA probes of an inventory host over SNMP and raises one server-side alert
per item: `eigrp_neighbor_down` and `isis_adjacency_down` (critical: down
at two polls in a row, or seen and gone from the table, remembered 24
hours, also across a restart of Plexus) and `ip_sla_down` (critical for a
probe that gets no answer, warning for a result over the probe's own
threshold, at two polls in a row)
(`netcontrol/routing_health.py`;
`docs/monitoring.md#eigrp-is-is-and-ip-sla`). Cisco IPsec tunnels: one
`vpn_down` per peer down (warning, at two polls in a row; seen-up memory
7 days, also across a restart) (`netcontrol/ipsec_health.py`;
`docs/monitoring.md#cisco-ipsec-tunnels`). Not run against a live
device.

| Vendor / platform | EIGRP | IS-IS | IP SLA | IPsec tunnels |
|---|---|---|---|---|
| Cisco IOS, IOS XE, ASA, FTD | CISCO-EIGRP-MIB `cEigrpPeerTable` (established peers only; keyed by VRF, AS and address) | ISIS-MIB `isisISAdjState`, else CISCO-IETF-ISIS-MIB `ciiISAdjState` (keyed by circuit and neighbor system ID) | CISCO-RTTMON-MIB `rttMonLatestRttOperSense`; `rttMonCtrlOperState` not active is not an alert | CISCO-IPSEC-FLOW-MONITOR-MIB `cipSecTunnelTable` / `cikeTunnelTable` (active tunnels only) against the peers that should be up: seen up (vanished in use, or a VTI) and VTI peers in the newest configuration backup; idle on-demand crypto map peers never alert. One `vpn_down` per peer, feeding `vpn_tunnels_up` / `vpn_tunnels_down` over the SSH read; per-peer in / out and drop rates as metric samples (`docs/monitoring.md#cisco-ipsec-tunnels`). FTD support of the MIB is not documented by Cisco; ASA multiple context mode lacks it. |
| Cisco NX-OS, IOS XR | As above | As above | As above | Not read (no crypto MIB) |
| Check Point Gaia | n/a | ISIS-MIB `isisISAdjState` | n/a | CHECKPOINT-MIB `tunnelState` per IPv4 peer (active, destroy, idle, phase1, down, init). A reading, not a tunnel SLA or a `vpn_down` alert. Use individual rows: the highest state code is not the worst state. |
| SonicWall SonicOS | n/a | ISIS-MIB `isisISAdjState` | n/a | Phase 2 associations by policy (`sonicIpsecSaIndex`, `sonicSAStatUserName`). Multiple associations may belong to one tunnel. No configured tunnel state. |
| WatchGuard Firebox | n/a | ISIS-MIB `isisISAdjState` | n/a | WATCHGUARD-IPSEC-TUNNEL-MIB `wgIpsecTunnelNum` and age in seconds per current tunnel. No configured tunnel state. |
| Juniper, Arista, PAN-OS, Fortinet, HPE Aruba, Netgear and any other SNMP platform | n/a | ISIS-MIB `isisISAdjState` | n/a | Not read |
| APC UPS, Synology NAS, ICMP-only; API sources | n/a | n/a | n/a | Tunnels of API sources are in their own availability tracking. |

HSRP and VRRP are the HA check (`fhrp_group_down`).

IP SLA statistics and sensor readings (`netcontrol/measured_values.py`;
`docs/monitoring.md#ip-sla-statistics-and-sensor-readings`): the Cisco
platforms of the IP SLA column above also store each running operation's
round-trip time, jitter, loss and MOS (UDP jitter operations; others their
completion time and loss) as series with rule metrics. Temperature,
voltage and current sensor values: Cisco from CISCO-ENTITY-SENSOR-MIB,
else ENTITY-SENSOR-MIB; any other SNMP platform from ENTITY-SENSOR-MIB
(Arista, PAN-OS and others that implement it). Gap: Juniper and Fortinet
sensor values (no ENTITY-SENSOR-MIB; their alarms are read), the ICMP
jitter statistics table. Built from the MIB texts with invented rows; not
run against a live device.

### HA and redundancy state

The monitoring poll reads the HA and redundancy state of an inventory host
over SNMP and raises one server-side alert per item into
`monitoring_alerts` / notification channels: `ha_peer_down` (critical: a
failover unit, redundancy peer, stack / VSF / cluster member down, out of
sync, missing or gone), `ha_link_down` (warning: a failover, stack, Virtual
Chassis or VSX link down) and `fhrp_group_down` (warning: a VRRP or HSRP
group stuck in its initial state while its interface is admin up),
suppressible by metric. Each resolves when the item reads OK, is turned off
by an operator, or is gone from a table the poll read; a poll that read no
table raises and resolves nothing, and the empty-table rules are those of
the other polled checks. Roles (active / standby, master / backup) are not
faults; a role that changed between two polls raises one `ha_role_change`
event alert per device (warning, resolved an hour after the last change).
A standby, ring or port that has never been seen working is not alerted
(a chassis without a standby, a single switch); once seen, it is
remembered for 7 days, in the database so a restart of Plexus does not
forget it (`netcontrol/ha_health.py` on `netcontrol/snmp_health.py`,
`netcontrol/health_memory.py`; `docs/monitoring.md#ha-and-redundancy-state`).
A modular chassis built for two supervisors is counted from the hardware
inventory instead (`supervisor_redundancy`, critical, one per device,
raised and resolved after each complete read in
`netcontrol/hardware_components.py`; the chassis models and the supervisor
rule are `netcontrol/drivers/show_inventory.py`'s, shared with `show module`).
It is the state-based backstop of the HA syslog rules and traps. None of it
has been run against a live device: every table is tested with invented
rows shaped as its MIB text defines them.

| Vendor / platform | HA / redundancy units | HA links | VRRP / HSRP | Notes |
|---|---|---|---|---|
| F5 BIG-IP | Appliance roles, floating traffic groups per device and configuration sync | Peer links on the map are structural | No | A traffic group switching between active and standby raises a warning. Sync problems are degraded, not downtime. |
| Check Point Gaia | `haState` and `haStatCode` (working, attention, down) | Gap | VRRP below | Local cluster member readings, not a peer or heartbeat alert. |
| SonicWall SonicOS | Gap | Gap | VRRP below | No pollable HA role in the cited firewall and common MIBs. A change of serial does not establish HA state. |
| WatchGuard Firebox | FireCluster enabled, both roles and each member's system, hardware and monitored port health | Gap | VRRP below | WATCHGUARD-CLUSTER-STATUS-MIB readings. Member IDs are not documented as serials. A backup role is not a failure. |
| Cisco ASA / FTD (`cisco_asa`, `cisco_ftd`) | CISCO-FIREWALL-MIB `cfwHardwareStatusValue` of the primaryUnit(6) / secondaryUnit(7) rows (active, standby, backup, up: OK; down, error, overTemp, noMedia: down; `cfwHardwareStatusDetail` and `cfwHardwareInformation` read for the rows down) | the netInterface(4) row (failover LAN interface) | n/a | A device without failover: the ASA reads `Failover Off` / `not Configured` in the detail (ASA's wording, not the MIB's): not an alert. Whether FTD answers the table is not confirmed. |
| Cisco IOS / IOS XE / NX-OS / IOS XR | CISCO-RF-MIB `cRFStatusPeerUnitState` (disabled after the peer was seen up: down; the standby sub-states pass); CISCO-STACKWISE-MIB `cswSwitchState` per member (mismatches, invalid: down; provisioned or removed after seen ready, or gone: down) | `cswRingRedundant` (false after seen true: down), `cswStackPortOperStatus` forcedDown(3) (down(2) is "not connected or shut": the ring tells a pulled cable) | CISCO-HSRP-MIB `cHsrpGrpStandbyState` (initial: down at the second poll; learn, speak pass; listen, standby, active OK); VRRP below | A stack member is a chassis entity, not a `cefcModuleTable` module: one alert. A dual-supervisor modular chassis (Catalyst 9400 / 9600, 4500-E `R`, 6500-E, 6807-XL, Nexus 7000 / 7700 / 9500) with one supervisor in the hardware inventory read raises `supervisor_redundancy` (critical, state-based: no seen-up requirement, no 7-day lapse; not for StackWise Virtual / VSS, one supervisor per chassis). Gap: the RF local unit state, a standby stuck in a cold sub-state, StackWise Virtual, a quad-supervisor SVL down to three. |
| Juniper Junos | JUNIPER-MIB `jnxRedundancyState` (routing engines, control boards: disabled after seen master / backup, or gone: down) | JUNIPER-VIRTUALCHASSIS-MIB `jnxVirtualChassisPortOperStatus` (down after seen up: down; `jnxVirtualChassisPortAdminStatus` down: an operator's) | VRRP below | An offline routing engine is also the module check's `module_down`; a pulled one (FRU empty) only this check's. Gap: SRX chassis clusters (JUNIPER-CHASSIS-CLUSTER-MIB), Virtual Chassis member state (the member table has roles, no state; a member down is its FPC in the module check). |
| Fortinet FortiOS | FORTINET-FORTIGATE-MIB `fgHaStatsSyncStatus` per member (unsynchronized at two polls: down), the member count (fewer than seen: down), `fgHaSystemMode` standalone: no items | n/a | VRRP below (not confirmed that FortiOS answers VRRP-MIB) | Gap: the HA heartbeat interfaces and the primary role (no state column). |
| Palo Alto PAN-OS | PAN-COMMON-MIB `panSysHAState` (non-functional, suspended: down), `panSysHAPeerState` (non-functional, suspended: down; unknown at two polls: down), `panSysHAMode` disabled: no items | Gap | n/a | The state words are PAN-OS's HA states (the MIB gives DisplayStrings without a list). Gap: HA1 / HA2 link state (PAN-OS has no MIB object for it; the HA link traps are named). |
| HPE Aruba AOS-CX | ARUBAWIRED-VSF-MIB `arubaWiredVsfMemberStatus` (version_mismatch, communication_failure, in_other_fragment: down; not_present after seen ready, or gone: down) | ARUBAWIRED-VSX-MIB `arubaWiredVsxIslOperState` (outSync), `arubaWiredVsxKeepAliveOperState` (outofSyncEstablished, failed), at two polls; `arubaWiredVsxDeviceRole` notConfigured: no items | VRRP below | Gap: ARUBAWIRED-VSFv2-MIB, the VSX peer's own state. |
| Any SNMP platform (also Arista EOS, AOS-Switch, Netgear, Linux) | Gap | Gap | VRRPV3-MIB `vrrpv3OperationsStatus`, else VRRP-MIB `vrrpOperState` (initialize at two polls with the interface admin up and the group enabled: down; backup, master OK) | |
| Arista EOS | Gap | Gap | VRRP | Gap: MLAG (no public ARISTA-MLAG-MIB found). |
| HPE Aruba AOS-Switch, Netgear | Gap | Gap | VRRP | Gap: stacking (no MIB with enumerated member states confirmed). |
| OPNsense | Over its API | n/a | n/a | The CARP state is read over the source's API (`docs/opnsense-topology.md#carp-pairs`), re-collected on a CARP syslog message; not read again over SNMP. |
| Cato, Meraki, AWS, Azure, GCP and other API sources | n/a | n/a | n/a | HA pairs of API sources (a Cato Socket HA pair, a Meraki warm spare) report through the vendor's own status (Availability and SLA). |
| Synology NAS (`synology_dsm`) | Own reader: SYNOLOGY-SHA-MIB `clusterStatus` (warning: warning; critical: critical; upgrading, processing: held) | `heartbeatStatus` (abnormal: warning; disconnected: critical; empty: no passive server, no alert) | n/a | Its own alert `synology_ha`, not `ha_peer_down` / `ha_link_down`; no role-change event. Only when the NAS answers the SHA objects (a High Availability cluster). |

For every vendor alike, the memory of units and members seen working,
rows pending the two-poll rule, roles and FortiGate cluster sizes is kept
in the database: a peer down across a restart of Plexus still alerts, a
member gone keeps its alert, and a role change across it is reported.
Gap for every vendor: the empty-table memory is not saved, so after a
restart a check that merges a table the device answers empty with another
(a Catalyst's redundancy peer with its stack members) raises and resolves
nothing until the third poll.

### Layer 2: spanning tree and LACP

The monitoring poll reads the spanning tree and the LACP port-channel
members of an inventory host over SNMP and raises server-side alerts into
`monitoring_alerts` / notification channels: `stp_root_change` (event,
warning, one per host: the root bridge of an instance changed from the
one remembered, or the root port changed; resolved an hour after the
last), `stp_topology_storm` (warning, per instance: the topology change
counter rose by 5 or more at two polls in a row), `lacp_member_down`
(warning, per member: a port seen bundled left its bundle) and
`lacp_bundle_degraded` (critical, per port-channel: down to its last
member, or none). A member shut by an operator and a port never seen
bundled raise nothing. The roots, members seen bundled and topology change
counts are kept in the database across a restart (`netcontrol/layer2_health.py`;
`docs/monitoring.md#spanning-tree-and-lacp-port-channels`). Each read has a
switch in Settings > Monitoring. None of it has been run against a live
device: the OIDs and LacpState bits are from the MIB texts, and the tests
use invented rows in the MIBs' shape.

| Vendor / platform | Spanning tree (BRIDGE-MIB) | LACP (IEEE8023-LAG-MIB) | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE | VLAN 1 in the default context, each other operational VLAN (CISCO-VTP-MIB `vtpVlanState`) in its own (`community@vlan`, SNMPv3 context `vlan-<id>`), at most `stp_max_vlans` (16) | Yes | Gap: VLANs beyond the cap; MST instances other than the CIST. |
| Cisco NX-OS | Default context only (VLAN 1 under PVST+) | Yes | Gap: per-VLAN trees (NX-OS maps VLANs to SNMP contexts by its own configuration). |
| Cisco IOS XR | n/a (routers) | Yes | |
| Cisco ASA / FTD | n/a | Gap | Not read: whether the firewalls answer IEEE8023-LAG-MIB is not confirmed. |
| Juniper Junos | Default context (RSTP, or the MSTP CIST) | Yes | Gap: MSTI instances (IEEE8021-MSTP-MIB), VSTP. |
| Arista EOS | Default context (MSTP CIST by default) | Yes | Gap: MSTI instances, Rapid-PVST per VLAN. |
| HPE Aruba AOS-CX, AOS-Switch | Default context | Yes | Gap: MSTI instances. |
| Netgear | Default context | Yes | |
| Fortinet FortiOS | n/a (a FortiGate) | Yes | FortiSwitch has no device type of its own: its spanning tree is not read. |
| Palo Alto PAN-OS | n/a | Gap | Not read (aggregate interfaces: not confirmed in the PAN-OS MIBs). |
| Any other SNMP platform | n/a | Yes | |
| Synology NAS (`synology_dsm`) | n/a | Not read | Gap: excluded from the health walks with the APC UPS and ICMP-only hosts, so a NAS's bonded interfaces (DSM link aggregation) are not checked. |
| Cisco Meraki and other API sources | Gap | Gap | The stored Meraki data holds the STP settings (RSTP on, bridge priorities) and port settings, no root, topology change or port-channel state; not read. |

Not alerted on for any vendor: a port's role or state (blocking,
discarding: what spanning tree does at any change, not a fault the MIB can
tell). The topology STP scan (Settings > Discovery) records port state
changes and, with a root policy per group and VLAN, raises
`stp_unexpected_root_election`; the poll does not read those policies.

### DHCP pool utilization

Each pool's size, use and level are stored (`dhcp_pools`) with a sample
per read (`dhcp_pool_samples`, monitoring retention), evaluated on the
server against Settings > Monitoring (warning 80 %, critical 95 % or under
5 free addresses, pools under 8 addresses only when full, 5 points of
hysteresis) into `dhcp_pool` alerts (`netcontrol/dhcp_pools.py`;
`docs/monitoring.md#dhcp-pool-utilization`). Poll-read pools alert as
built-in checks; API-collected pools through `deliver_alert` (a host
alert when matched to an inventory host, else the notification channels).
None of the reads has been run against a live device or account: the
shapes come from vendor documentation and the tests use invented samples
in those shapes. DNS resolution is covered by the DNS synthetic probes
(`docs/service-monitoring.md`).

| Vendor / platform | Pool source | Status | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE | `show ip dhcp pool` in the poll's SSH session, at the CLI read interval | Yes | Size = total - excluded, used = leased. SNMP (CISCO-IETF-DHCP-SERVER-MIB) not used: not implemented on most IOS XE releases. |
| Cisco NX-OS, IOS XR, ASA / FTD | n/a | Gap | No pool read (NX-OS and IOS XR relay; ASA `show dhcpd` not parsed). |
| Cisco Meraki MX / Z | `GET /devices/{serial}/appliance/dhcp/subnets` per appliance network | Yes | Switch (MS) DHCP servers not read. |
| OPNsense | config.xml DHCPv4 ranges (ISC, Kea, Dnsmasq) counted against the collected leases; IPv4 OpenVPN tunnel networks counted against the connected OpenVPN clients' tunnel addresses, as the scopes of the firewall's second collection-fed IPAM DHCP server | Yes | Needs the Config backup option for the ranges and tunnel networks; IPv6 ranges not tracked. WireGuard and IPsec mobile pools are not counted (no user list). |
| Kea, Windows DHCP, Infoblox (IPAM DHCP servers) | Scope counts of each IPAM sync | Yes | Only servers added under IPAM > DHCP. |
| Cato | Each collection: site network ranges of DHCP type DHCP range, counted against the site's known hosts (DHCP leases, reservations, hosts seen in 7 days) and static hosts; IPv4 VPN pools (dynamic IP allocation ranges, default remote user range) counted against the connected remote users and SDP static IP allocations. Stored as the scopes of the account's collection-fed IPAM DHCP server (provider `cato`) | Yes (derived) | No lease or usage counter in the API: use is derived from the hosts read (at most 1000 known hosts a site) and a pool's size is taken to be its usable addresses (Cato does not document which it hands out). A range on the account default or a relay has no pool. Not checked against a live account. |
| Appgate SDP, Cisco FMC, Palo Alto Panorama, Meraki client VPN | Each collection that read who is connected: IPv4 VPN address pools (Appgate IP pools, FTD address pools, GlobalProtect pools, MX client VPN pools) counted against the connected users' tunnel addresses (Appgate `tunIPv4` / `tunIPv6` claims, FMC sessions' assigned addresses, GlobalProtect `virtual-ip`, Meraki online clients inside a client VPN pool). Stored as the leases and scopes of the source's collection-fed IPAM DHCP server (providers `appgate`, `fmc`, `panorama`, `meraki`; `netcontrol/routes/lease_feed.py`) | Yes (derived) | No pool counter in the APIs: use is derived from the users read. A user who was not read counts as free (an Appgate user past the 500 access details; the users of an FMC headend that did not answer the command relay); a GlobalProtect pool needs every firewall of its box read. Meraki marks no client as a client VPN client: taken by address and Online status. FMC session field names undocumented; no GlobalProtect IPv6 virtual address. Not checked against a live system. |
| AWS, Azure, GCP | n/a | n/a | No customer-run DHCP pools (the clouds assign addresses). |
| Fortinet, Juniper, Arista, PAN-OS (DHCP servers) | n/a | Gap | Not read; the stored snapshots hold no DHCP server usage. Appgate runs no DHCP server; the VPN pools of Appgate, FMC and Panorama are in the row above. |

### Wireless access points

Each AP of a wireless controller host or Meraki organization is stored
(`wireless_aps`) with its state, clients and radios, a sample per read
(`wireless_ap_samples`, monitoring retention) and its state changes
(`wireless_ap_transitions`, SLA retention: uptime % and outages per AP),
evaluated on the server into `wireless_ap_down` (one per AP, one summary
alert for a mass drop), `wireless_channel_util` and `wireless_ap_clients`
(`netcontrol/wireless_health.py`; `docs/monitoring.md#wireless-access-points`).
Controller APs are not inventory hosts and do not enter the topology
availability tracker (it is keyed by integration source); their uptime is
computed from their own transitions. Nothing was checked against a live
controller or organization.

| Vendor / platform | Source | AP state | Clients | Channel utilization | Notes |
|---|---|---|---|---|---|
| Cisco AireOS WLC | SNMP: AIRESPACE-WIRELESS-MIB, CISCO-LWAPP-AP-MIB | Yes (oper / admin status, absent = down) | Yes, per radio | Yes, per radio | A radio that is off shows as off (`bsnAPIfOperStatus`). |
| Cisco Catalyst 9800 (IOS XE) | SNMP: the same tables | Yes (listed = joined, absent = down) | Yes if the load table answers | Yes if the load table answers | Which AIRESPACE tables each 9800 release answers is not confirmed. |
| Cisco Meraki MR / CW | Organization wireless clients overview, channel utilization, radio overrides, radio statuses (beta) and RF profiles by device, in each collection | Yes (device status; down alerts through availability tracking) | Yes, per AP | Yes, per band (hour average) | A radio set to Off on the AP, turned off by its RF profile or down by its status shows as off. Per client: signal, and failed association, authentication and DHCP counts over 24 h (failed connections by network; unknown when not read). |
| HPE Aruba ArubaOS controller | SNMP: WLSX-WLAN-MIB | Yes (up / down) | Yes, per radio | Yes, per radio | Band of each radio (2.4, 5, 6 GHz) from its type. No radio on/off column in the MIB: only a radio on channel 0 shows as off. |
| Aruba Instant, Aruba Central | n/a | Gap | Gap | Gap | Not read (no virtual controller MIB read, no Central API integration). |
| Ruckus SmartZone | SNMP: RUCKUS-CTRL-MIB (`ruckusCtrlApTable`, `ruckusCtrlApRadioTable`) | Yes (`ruckusCtrlApStatus` 1 online; a listed AP without a status is offline, as the guide says; a controller that answers no status at all reads unknown) | Yes, per AP and per radio | Gap | The radio index names the band (0: 2.4, 1: 5, 2: 6 GHz). The airtime objects have no unit in the guide, so no utilization and no channel alert. Ruckus cautions that these tables are meant for debugging and recommends its API for monitoring: they are read at the wireless interval, not at every poll. Asked by device type `ruckus_smartzone`. |
| Ruckus ZoneDirector | n/a | Gap | Gap | Gap | Its SNMP guide gives `ruckusZDWLANAPStatus` no values and the tables no index: not read. |
| Extreme wireless controller | SNMP: HIPATH-WIRELESS-HWC-MIB | Yes (`apState` active / inactive) | Yes, per AP (the sum of `apTotalStations` of each connection mode) | Yes, per radio (`apPerfRadioCurrentChannelUtilization`, in %) | An AP is known by its serial number (no MAC address in the table). No per-radio clients and no radio on/off state. An AP that moved to the availability partner reads inactive, and down, on its home controller. Asked by device type `extreme_wireless`. |
| Ubiquiti UniFi access point | SNMP: UBNT-UniFi-MIB, from the access point itself (no controller is read) | Up while it answers SNMP (its being down is the device's own alert) | Yes (stations of its BSSs that are not down), per radio | Gap | Listed as the one AP of its own host. The channel use objects have no unit; the band is told from the channel number. Asked by device type `ubiquiti_unifi_ap`. |
| Juniper Mist, Fortinet FortiAP, others | n/a | Gap | Gap | Gap | No integration. |
| Cato, AWS, Azure, GCP | n/a | n/a | n/a | n/a | No wireless. |

### QoS class statistics (queue drops)

The monitoring poll reads the class-based QoS statistics of an inventory
host over SNMP, on its own cadence (at most every
`qos_poll_interval_seconds`, 300 by default, with the configuration cached
for an hour), stores each class's offered, transmitted and dropped rates,
drop % and queue depth as labelled metric samples with hourly and daily
rollups, and raises server-side `qos_class_drops` alerts into
`monitoring_alerts` / notification channels: one per host, interface,
direction and class whose drops held at two reads in a row; a priority
class (priority queue, or a name matching the priority globs) at any drop,
critical; another class past 1 % of its offered bytes and 8 kb/s, warning;
`class-default` not by default (`netcontrol/qos_health.py`;
`docs/monitoring.md#qos-policy-monitoring`). Nothing was checked against a
live device: the OIDs and index joins are from the MIB text, and the tests
use invented rows in the MIB's shape.

| Vendor / platform | Source | Status | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE | CISCO-CLASS-BASED-QOS-MIB: service policies, object tree, policy / class names, priority queueing, class, queueing and police statistics (64-bit) | Yes | Nested (parent / child) policies; at most `qos_max_classes` (200) classes per host, the rest named as truncated. Control plane policies (CoPP) not read. |
| Cisco NX-OS, IOS XR | n/a | Gap | Not asked: whether they answer the tables used (and with the same object tree) is not confirmed. |
| Cisco ASA / FTD | n/a | Gap | ASA QoS is per-flow priority and policing, not in this MIB as far as confirmed; not read. |
| Juniper Junos | n/a | Gap | JUNIPER-COS-MIB `jnxCosQstatTable` (per interface and queue: queued, transmitted, tail and RED drops) is one bounded table, but its queues are numbered, not named: the forwarding class names come from the class-of-service configuration tables, a second join not built. The MIB text was not retrieved to check the OIDs. |
| Arista EOS | n/a | Gap | No per-queue drop table confirmed in the Arista MIBs retrieved (ARISTA-QUEUE-MIB not found); not read. |
| HPE Aruba, Fortinet, PAN-OS, Netgear, others | n/a | Gap | No vendor queue table read. |
| Cisco Meraki, Cato | n/a | n/a | Traffic shaping is configuration in their APIs, with no queue or drop statistics; out of scope. |
| AWS, Azure, GCP | n/a | n/a | No customer-run queues. |

### Route tables

Every stored route table capture of an inventory host (the SSH part of the
monitoring poll, the topology inventory collection, the OPNsense
collection) is parsed with the path trace's route parser of its platform
and compared with the capture before it: each prefix added, withdrawn or
changed (next hops, protocol, administrative distance, metric) is a row of
`route_changes` (kept for the monitoring `retention_days`), and
server-side alerts go into `monitoring_alerts` / notification channels:
`route_withdrawn` (a watched prefix missing, a default route lost),
`route_next_hop_changed` (a watched prefix on another next hop),
`route_mass_withdrawal` and `route_churn` over their thresholds
(`netcontrol/route_monitor.py`; `docs/monitoring.md#route-table-monitoring`).
The memory the rules need is kept through a restart (`health_memory`).
Tests read each platform's sample capture from the path trace tests; nothing
was checked against a live device.

| Vendor / platform | Table source | Parsed into history | Distance / metric | Status | Notes |
|---|---|---|---|---|---|
| Cisco ACI | No installed route table | No | No | [Path Mode](cisco-aci.md#topology-map-and-path-trace) checks learned endpoints, connected subnets and contracts | External security prefixes select policy, not routes. ACI does not supply IPAM subnet holders. |
| F5 BIG-IP | Self addresses and static routes from iControl REST | No | No | Map and path trace | [IPAM](ipam.md#where-subnets-come-from) lists connected self IP subnets, not static routes. The forwarding view comes from collection. No dynamic routes. |
| Cisco IOS / IOS XE | SSH `show ip route` + `show ip route vrf *` | Yes | Yes | Yes | |
| Cisco NX-OS | SSH `show ip route` + `vrf all` | Yes (best paths, ECMP) | Yes | Yes | |
| Cisco IOS XR | SSH `show route` + `vrf all` | Yes | Yes | Yes | |
| Cisco ASA / FTD | SSH (LINA) `show route` | Yes | Yes | Yes | No VRFs. An FTD read only through FDM or FMC (no SSH credential) has no capture, so no history (gap). |
| Arista EOS | SSH `show ip route` + `vrf all` | Yes | Yes | Yes | |
| Juniper Junos | SSH `show route` (every routing instance) | Yes | Preference as the metric when no metric is printed | Yes | |
| Fortinet FortiOS | SSH `get router info routing-table all` | Yes | Yes | Yes | No summary command: the whole table is read at every SSH read. |
| HPE Aruba AOS-CX, AOS-Switch | SSH `show ip route` (+ `all-vrfs` on AOS-CX) | Yes | Metric only | Yes | |
| OPNsense | Routing table over the OPNsense API (collection) | Yes | n/a | Yes | Read at each collection, not each poll. |
| Netgear | SSH `show ip route` | Read with the IOS parser | As printed | Partial | Not checked against a sample of its own. |
| Palo Alto PAN-OS | SSH `show routing route` (stored) | No: no parser | n/a | Partial | Only `route_churn` from the route count; watched prefixes, withdrawals and next hops are a gap until a PAN-OS route parser exists. |
| Any SNMP-only host | n/a | No | n/a | Gap | `inetCidrRouteTable` / `ipCidrRouteTable` are not walked; a host with no SSH read has no table. |
| Cisco Meraki, Cato | Routes in the topology snapshot (path trace) | No | n/a | Gap | Route changes of API sources are not in this history; their alerts are keyed to inventory hosts. |
| AWS, Azure, GCP | VPC / VNet route tables in the topology snapshot (path trace) | No | n/a | Gap | Cloud route tables are configuration read at each collection; a diff of them and its alerts are not built (alerts here are keyed to inventory hosts). |

Gaps for every vendor: AS paths (not in the captures: no hijack or AS-path
anomaly detection), IPv6 tables on the Cisco family where only `show ip
route` is read.

### Device restarts (polled uptime)

Every SNMP-polled inventory host: a polled sysUpTime lower than the
previous stored poll's (by more than a minute), or shorter than the time
since that reading (by more than 5 minutes), raises one server-side
`device_restarted` alert per host (warning, type `event`, resolved an hour
after the last restart seen); a 32-bit TimeTicks wrap (about 497 days) is
told apart from the elapsed time. The next poll re-reads the host's hardware
components. It covers every vendor alike, and catches a reboot faster than
the ping down threshold that sent no trap or syslog message. Gap: an SNMP
agent restart on a device that kept running reads the same on some
platforms (HOST-RESOURCES-MIB `hrSystemUptime` is not read), so the alert
says "device or SNMP agent". `netcontrol/device_restart.py`;
`docs/monitoring.md#device-restarts`.

### Host down and unreachable hosts (root cause)

Every SNMP / SSH / ICMP polled inventory host, every vendor alike: once
its last `host_down_after_polls` polls failed (default 2), the server
raises one alert per host into `monitoring_alerts` after the poll sweep.
Which alert comes from the stored layer 2 neighbor links between
inventory hosts (CDP, LLDP and links inferred from MAC tables; not BGP or
OSPF neighbors): a down host with a neighbor that is up is the root cause
(`host_down`, critical, notified, naming the hosts behind it); a down
host whose neighbors are all down is unreachable behind it
(`host_unreachable`, info, not notified, never escalated); a set of down
hosts with no up neighbor gets its best connected host as the root cause.
When the whole Geolocation site of a root cause is dark, its alert carries
a likely outage cause, the same for every vendor
([monitoring.md](monitoring.md#likely-cause-of-a-site-outage)).
Resolved when the host answers again or its class changes; suppressions
apply; hosts awaiting address confirmation are never reported down. It
reads only the poll result and the neighbor links, so it does not depend
on the vendor; a host with no stored neighbor link (neither it nor a
neighbor answered CDP or LLDP) is always its own root cause. A poll fails
for a host with no SNMP profile and no service credential too: the ping
that got no reply decides, when the host gave no SNMP, SSH or API answer
(`icmp_down_detection`, on by default; not for a host the FDM poller
reads), so down detection needs no per-vendor setup.
`netcontrol/host_reachability.py`;
`docs/monitoring.md#host-down-and-unreachable-hosts`.

| Source | Down alert | Root cause (unreachable behind) |
|---|---|---|
| [Cisco ACI](cisco-aci.md#availability-and-sla) | Yes, through topology availability | Fabric links behind their tracked ends; external ports, tunnels and routing neighbors behind their switch. No inferred outage from a contract or health score. |
| Inventory hosts of every vendor (Cisco, Juniper, Arista, Fortinet, PAN-OS, HPE Aruba, Netgear, APC, OPNsense, ICMP-only and the rest) | Yes (`host_down`) | Yes, over CDP / LLDP / MAC-inferred links between inventory hosts and the manual "depends on" parents of a host or its group |
| Meraki | Yes, through the topology availability tracker (`netcontrol/integrations/availability.py`) | Yes: devices behind their link layer neighbors, else the network's primary appliance; uplinks and AutoVPN / third-party tunnels behind their appliance. Not derived: a switch whose uplink is missing from the link layer (behind the appliance instead) |
| Cato | Yes, as above | Yes: Sockets behind their site, the secondary Socket of an HA pair behind the primary, WAN links and tunnels behind their Socket, a site behind the inventory hosts of its Sockets. Not derived: the hosts a site serves (not collected) |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#availability-and-sla) | Yes, through topology availability | Devices behind their tracked site, the site behind its linked inventory hosts, transports behind their edge and tunnels behind their endpoints. A transport color does not identify a physical interface. |
| AWS, Azure, GCP | Yes, as above | Partial: VPN connections, Direct Connect / ExpressRoute / Interconnect circuits and peerings behind a tracked gateway at their ends. Not derived: resources reachable only through a connection (the snapshot holds no such relation) |
| OPNsense sources | Yes, as above | Yes: gateways, tunnels, OpenVPN servers, services, certificates and CARP groups behind the firewall; tunnels behind the gateways when every gateway is down. Not derived: which gateway a tunnel leaves through |
| F5 BIG-IP | Yes, as above | Pool members behind their pool; a pool behind its enabled virtual servers when all are down. |
| FMC, Panorama, Appgate | Yes, as above | Partial: uplinks, tunnels and HA / peer links behind their device; Appgate appliances behind their site. Not derived: managed devices behind their manager (not tracked) |
| Inventory host <-> collected entity | | Yes: an entity matched to an inventory host (the same device) is behind it while it is reported down; the `host_down` message counts them |

`netcontrol/integrations/entity_dependencies.py`,
`netcontrol/routes/entity_root_cause.py`;
`docs/monitoring.md#down-root-cause-of-collected-entities`. The neighbor
alerts about a dead device (routing neighbor alerts naming one of its
addresses, interface alerts on a link to it) are tied to its host down
alert in the alert correlation (`netcontrol/neighbor_alerts.py`).

Gaps for every vendor: a host whose poll raises an error or times out
stores no poll row and keeps its last state, so the hosts behind it may be
reported as root causes; an inventory host cannot depend on a collected
entity; collected entities are classified only at their own collection.

### Critical interfaces and per-interface rules

Every SNMP-polled inventory host with an interface table (IF-MIB, so
every vendor alike): an operator flags interfaces as critical, or with
`critical_links_auto` every interface with a CDP / LLDP neighbor that is
an inventory host is critical. A critical interface down, or flagged and
missing from the table, raises one server-side `interface_critical_down`
alert per interface into `monitoring_alerts` (critical, notified,
resolved when it reads up or admin down). Alert rules can use the
per-interface metrics `if_down`, `if_utilization_pct`, `if_in_rate_bps`,
`if_out_rate_bps` and the error and discard rates, one alert per
interface, at most 25 per host and rule plus a summary alert.
`interface_down_alert_scope` `critical` quiets the per-host count alert;
`network_links` limits it, the `linkDown` trap alert and the Meraki switch
port alerts to links between network devices, by the last CDP / LLDP neighbor
of each port (`netcontrol/port_links.py`): every SNMP or SSH device topology
discovery reads, and Meraki switches through their source.
`netcontrol/interface_rules.py`;
`docs/monitoring.md#critical-interfaces-and-per-interface-rules`.

| Source | Critical interfaces | Per-interface rules |
|---|---|---|
| SNMP-polled inventory hosts (Cisco IOS / IOS XE / NX-OS / ASA / FTD, Juniper, Arista, Fortinet, PAN-OS, HPE Aruba, Netgear, APC, OPNsense, Cato Sockets and the rest) | Yes | Yes |
| ICMP-only and SSH-only inventory hosts (no interface table) | No (gap) | No (gap) |
| API-collected entities (Meraki, Cato, FMC, Cisco ACI, Cisco Catalyst SD-WAN, Panorama, Appgate, OPNsense, vSphere, F5 BIG-IP, AWS, Azure, GCP) | No (gap): tracked devices and connections have topology availability and SLA targets instead | No per-interface rules. ACI uses port state to qualify links and external attachments. BIG-IP has an appliance-wide count of down interfaces. SD-WAN transports are logical uplinks, not physical ports. |

Gaps for every vendor: an interface alert is not tied to a neighbor host
that is down; an interface critical only through its neighbor link raises
nothing when it is missing from the table; the rates are those of the last
poll interval (no baseline per interface).

### Streaming telemetry (gRPC dial-out)

A device pushes model-driven telemetry to the receiver
(`netcontrol/telemetry_receiver.py`, off by default, behind the listener
source allowlist); its samples go to the poll's tables (`metric_samples`,
`interface_ts`, `interface_stats`, `interface_error_stats`) and feed the
same charts, rules on stored samples and reports. It adds readings between
polls; availability and alerts still come from the poll.
`docs/monitoring.md#streaming-telemetry`.

| Vendor | Transport | Interface counters | CPU | Memory |
|---|---|---|---|---|
| Cisco IOS XE (16.10 and later) | gRPC dial-out (`grpc-tcp`), key-value GPB | Yes (`interfaces-ios-xe-oper`) | Yes (`process-cpu-ios-xe-oper`, five-minute average) | Yes (`memory-ios-xe-oper`, Processor pool) |
| Cisco IOS XR, NX-OS | Same transport accepted | No (gap): their models are not mapped; messages counted as an unread path | No (gap) | No (gap) |
| Juniper, Arista and other gNMI devices | gNMI dial-in or their own dial-out | No (gap): not received | No (gap) | No (gap) |
| Every other vendor | None | No: poll only | No | No |

Gaps: no TLS on the telemetry stream yet (clear text, as SNMP traps);
compact GPB (`encode-gpb`) is not decoded.

## Software versions and CVE advisories

The software tracker (`netcontrol/integrations/software/versions.py`,
`netcontrol/routes/software.py`) reduces every source's version string to one
platform key and version, matches devices against advisories, and opens
`software_alerts` with notification fan-out. Advisory sources are listed per
platform. Every advisory that names CVE ids, whatever its source, can be
enriched (off by default; `netcontrol/routes/software_cve.py`) from the NVD
CVE API 2.0 (CVSS base score) and the CISA Known Exploited Vulnerabilities
catalogue (known-exploited flag, dates): a missing score is filled, a default
or enriched severity follows the score (at least high when known exploited),
a vendor's or an administrator's severity is kept, and the results are cached
per CVE (`cve_enrichment`) and persisted on the advisory. See
[software-versions.md](software-versions.md#cve-enrichment-nvd-and-cisa-kev).

| Vendor / platform | Version source | Advisory source | Status | Notes |
|---|---|---|---|---|
| [Cisco ACI controllers](cisco-aci.md#software-versions-and-support) (`aci-apic`) | Running controller image, then the node's system and fabric records | Cisco PSIRT exact APIC product name after wildcard search; manual / import | Partial | No APIC version query. Product hits are unconfirmed and do not notify. Reviewed affected ranges can confirm them. Separate catalogue ID from switch results. |
| [Cisco ACI leaves and spines](cisco-aci.md#software-versions-and-support) (`aci-switch`) | Running switch image, then the node's system and fabric records. Keeps maintenance suffixes. | Cisco PSIRT `aci` for exact catalogued releases; manual / import | Partial | ACI mode only, advisories first published from July 2019. Coverage is per release. Unlisted releases and failed checks show a gap and keep earlier findings. No standalone NX-OS match. For both ACI platforms: missing build means no current row; conflicting or unfamiliar builds (`aci-unverified`) have history only. No automatic fixed versions or field notices. Empty or incomplete queries are partial. API responses not verified live. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#software-versions-and-support) | Per source and UUID, device version then inventory. Manager, Controller, Validator, identified IOS XE and vEdge models; unclassified builds retain history. No row without a reported version. | Cisco PSIRT version sync for identified IOS XE edges with plain 16.x, 17.x or 26.x releases only; manual / import for other builds and platforms | Partial | No verified openVuln version query for the three control roles or vEdge. Product names alone do not identify affected releases. No build truncation. Shared PSIRT IDs require a confirmed IOS XE and release pair; older shared records need reconfirmation. Unknown models require explicit unclassified notices; opaque builds are history only. Model mappings not verified live. |
| F5 BIG-IP | Each appliance and peer reporting a version in the latest collection; active software volume as fallback for the local appliance. Platform `bigip`. | Manual / import | Manual | No verified feed for F5's security or support policy articles. A build-only fix still matches the affected version. [Advisory and lifecycle examples](f5-big-ip.md#software-versions-advisories-and-end-of-support) |
| Cisco IOS / IOS XE / IOS XR / NX-OS / ASA / FTD / FMC / FXOS | SNMP sysDescr, SSH `show version` at inventory discovery / sync (service credential by default; also sets model, serial and device type), FMC snapshot | Cisco PSIRT openVuln (version query, with the advisories' Cisco bug IDs), manual, import. Cisco field notices: manual / import (kind `field-notice`, matched and alerted like advisories; `*` with a model match for hardware notices) | Yes (advisories); Manual (field notices) | Scheduled sync; advisories without a version match (product-family only) are not synced. Field notices: gap, no automatic source (Cisco publishes no public field notice feed, and cisco.com refuses automated clients); candidate: the CX Cloud API product-alerts field notices (`apix.cisco.com/cs/api/v2/product-alerts/field-notices`), which needs a CX Cloud API entitlement. |
| Cisco Meraki MX / MS / MR / MG / MV / MT | Meraki org snapshot firmware (the device's version); the Dashboard firmware status of each network, read on each collection (an alert, not an advisory source) | Cisco PSIRT product search per Meraki family, with affected and first-fixed firmware from each advisory's Cisco CSAF document; NVD as a second source for ranges (both opt-in under Settings → Meraki advisories); manual / import as well | Partial | Off by default. An advisory with no affected firmware for a family produces unconfirmed matches at the advisory's severity. Only confirmed matches can trigger notifications. Gap: Meraki's known-issue lists in firmware release notes are not available through the API, so they are not read. The CSAF layout Cisco uses for Meraki firmware ranges and the product search's wildcard are read from Cisco's documentation and sample data, not yet checked against a live Cisco answer. |
| Cato Socket | Cato `accountSnapshot` Socket version; inventory `cato_socket` firmware from `socketFirmwareVersion` over SNMP | Manual / import | Manual | Cato publishes no vulnerability API; release notes only. |
| AWS | None in the software tracker | None | No | Candidate: AWS Inspector / Security Hub findings. Virtual appliances are covered only as inventory hosts. Engine versions are collected, stored in the resource metadata (`engine_version`) and shown in the VPC details for RDS / Aurora / Neptune / DocumentDB (`EngineVersion`), ElastiCache (`EngineVersion`, serverless `FullEngineVersion`), OpenSearch (`EngineVersion`), MSK (`KafkaVersion`) and Redshift (`ClusterVersion` and revision, Serverless `workgroupVersion`), and for FSx Lustre (`FileSystemTypeVersion`), but not fed to the software tracker (gap: the tracker reads versions from snapshot nodes, and these managed services are not nodes; they also need platform keys per engine and an advisory source, for which AWS publishes no version-matched feed other than Inspector / Security Hub). ONTAP, Windows File Server and OpenZFS software is patched by AWS and no version is reported. |
| Azure | None | None | No | Candidate: Defender for Cloud assessments. Virtual appliances are covered only as inventory hosts. |
| GCP | None | None | No | |
| Palo Alto PAN-OS / Panorama | SNMP/SSH, Panorama snapshot | Manual / import | Manual | Candidate: Palo Alto security advisories feed. Discovery's SSH `show version` does not read PAN-OS (`show system info`): gap. |
| Appgate SDP | collective snapshot appliance version | Manual / import | Manual | |
| OPNsense | OPNsense snapshot: `core/firmware/status` product version (platform `opnsense`); pending update shown and warned | The firewall's own security audit (`pkg audit -F` via `core/firmware/audit`), synced at each collection as advisories of source `opnsense-audit` (one per VuXML entry, affected version the firewall's version, CVE ids, link), upserted by id, limited to the firewall(s) whose audit reported them (`device_keys`) and withdrawn per firewall when its audit no longer reports them; only an audit that verifiably completed (pkg audit's result line, no fetch / database error) changes advisories; manual / import as well | Partial | Covers vulnerable FreeBSD packages installed on the firewall, not OPNsense's own security advisories (OPNsense publishes no version-matched vulnerability API). `pkg audit` gives no severity: new advisories start as a default `medium`, which the NVD / CISA KEV enrichment of their CVE ids replaces with the score's severity (at least high when known exploited), filling the CVSS score and the known-exploited flag; later audits keep them, and an administrator's severity is kept. |
| Juniper Junos | SNMP/SSH; SSH `show version` at inventory discovery / sync (model, version, hostname; serial needs `show chassis hardware`) | Manual / import | Manual | Candidate: Juniper JSA feed. |
| Arista EOS | SNMP/SSH; SSH `show version` at inventory discovery / sync | Manual / import | Manual | |
| Fortinet FortiOS | SNMP/SSH | Manual / import | Manual | Candidate: FortiGuard PSIRT feed. Discovery's SSH `show version` does not read FortiOS (`get system status`): gap. |
| Check Point Gaia | SNMP `svnVersion` (`gaia`) | Manual / import | Manual | Gap: no sync of Check Point security advisories. The release does not identify installed hotfixes; check those before applying a notice. |
| SonicWall SonicOS | SNMP `snwlSysFirmwareVersion` (`sonicos`) | Manual / import | Manual | Gap: no sync of SonicWall PSIRT notices or matching of affected appliance families and builds. |
| WatchGuard Fireware | SNMP `wgSoftwareVersion` (`fireware`), running sysA when labelled | Manual / import | Manual | Gap: no sync of WatchGuard security advisories or matching of affected Firebox models and release branches. |
| Eaton UPS network card | SNMP `upsIdentAgentSoftwareVersion` (`eaton-ups-card`) | Manual / import | Manual | Gap: no sync of Eaton security notifications. The UPS's own firmware (`upsIdentUPSSoftwareVersion`) is shown on the device page, not tracked. |
| Vertiv Liebert UPS card | SNMP `upsIdentAgentSoftwareVersion` (`liebert-ups-card`) | Manual / import | Manual | Gap: no sync of Vertiv security advisories. The UPS firmware is shown, not tracked. |
| Raritan PX power strip | SNMP `boardFirmwareVersion` of the main controller (`raritan-px`) | Manual / import | Manual | Gap: no sync of the maker's security advisories. |
| Server Technology PRO power strip | SNMP `st4SystemFirmwareVersion` (`servertech-pro`) | Manual / import | Manual | Gap: no sync of the maker's security advisories. |
| Supermicro BMC firmware | SNMP `bmcMajorVesion`, `bmcMinorVesion` and `bmcBuildVesion`, joined with dots at discovery (`supermicro-bmc`) | Manual / import | Manual | Gap: no sync of Supermicro's security advisories. The MIB does not say how the BMC's own pages write the three numbers. The BIOS version (`biosVesion`) is not tracked. |
| Dell iDRAC, HPE iLO, Lenovo XClarity Controller firmware | Not read | n/a | n/a | Gap: no definition (the vendors' MIB text was not reviewed). |
| TrueNAS, NetApp ONTAP, QNAP QTS / QuTS hero | Not read over SNMP (platforms `truenas`, `ontap`, `qts`): a version a sync or a person stores on the host is tracked under the platform | Manual / import | Manual | Gap: none of the three gives its version in an object its maker documents openly, and no advisory feed of TrueNAS, NetApp or QNAP is synced. |
| Extreme wireless controller | SNMP `sysSoftwareVersion` at discovery (`extreme-wireless`) | Manual / import | Manual | Gap: no sync of Extreme's security advisories. |
| Ubiquiti UniFi access point firmware | SNMP `unifiApSystemVersion` at discovery (`unifi-ap`) | Manual / import | Manual | Gap: no sync of Ubiquiti's security advisories. The module does not say how the version text is written. |
| Ruckus SmartZone | Not read over SNMP (platform `smartzone`): the version is in a table a definition cannot address; a version a person stores on the host is tracked under the platform | Manual / import | Manual | Gap: no version read and no sync of Ruckus's security advisories. |
| APC NetBotz Rack Monitor | SNMP `emsIdentFirmwareRev` at discovery (`netbotz`) | Manual / import | Manual | Gap: no sync of the maker's security advisories. A unit that does not answer the object has no version. |
| Printers, Vertiv Geist environmental monitor | Not read over SNMP (platforms `printer-firmware`, `geist-monitor`): a version a person stores on the host is tracked under the platform | Manual / import | Manual | Gap: the standard Printer MIB has no firmware version object and the Geist MIB was not reviewed; no advisory feed of a printer maker or of Vertiv is synced. |
| HPE Aruba AOS-CX / AOS-Switch (HP ProCurve) | SNMP sysDescr; SSH `show version` at inventory discovery / sync (platforms `aos-cx`, `aos-switch`) | Manual / import | Manual | Gap: HPE publishes security bulletins but no version-matched vulnerability API. Candidate: the HPE Aruba Networking security advisory feed, matched by product family. |
| HPE Aruba Instant On | SNMP sysDescr (platform `instant-on`) | Manual / import | Manual | Same gap. No SSH on the switch, so the version comes from SNMP only. |
| Netgear managed switches | SNMP sysDescr; SSH `show version` at inventory discovery / sync (platform `netgear-managed`) | Manual / import | Manual | Gap: Netgear publishes security advisories as web pages, with no version-matched vulnerability API. |
| Netgear smart switches and access points | SNMP sysDescr (platforms `netgear-smart`, `netgear-ap`) | Manual / import | Manual | Same gap. No SSH, so the version comes from SNMP only; an access point's sysDescr seldom carries it (gap: the version is then not tracked). |
| Dell SmartFabric OS10 | The host's stored version (platform `os10`). Gap: discovery stores a version from sysDescr only where it holds the word "Version" and a number, which OS10's form does not, so the version is empty until it is entered on the host | Manual / import | Manual | The definition's own version source (sysDescr, after `OS Version:`) is shown by **Test** and not yet stored at discovery (gap). No SSH driver. Gap: no advisory source is synced; Dell's security advisories are not read, and no version-matched feed of them was looked for. |
| ExtremeXOS | The host's stored version (platform `exos`). Same gap as OS10: its sysDescr form is not one discovery parses | Manual / import | Manual | The definition's version source (sysDescr, after `version`) is not stored at discovery (gap). `extremePrimarySoftwareRev` / `extremeSecondarySoftwareRev` name the two stored images, not the running one. Gap: no advisory source is synced; Extreme's security advisories are not read. |
| HPE Comware | SNMP sysDescr at discovery where it holds "Version" and a number, as Comware's `Software Version` does (platform `comware`); the release that follows it is not part of the version | Manual / import | Manual | Gap: no advisory source is synced; HPE's security bulletins are not read. No SSH driver, so nothing is read from the command line. |
| Ruckus ICX (FastIron) | SNMP sysDescr at discovery where it holds "Version" and a number (platform `fastiron`); else the host's stored version | Manual / import | Manual | The definition's version source (`snAgImgVer`, the running software) is shown by **Test** and not yet stored at discovery (gap). No SSH driver. Gap: no advisory source is synced; Ruckus's security bulletins are not read, and no version-matched feed of them was looked for. |
| Huawei S series (VRP) | SNMP sysDescr at discovery where it holds "Version" and a number (platform `vrp`). Gap: that number is the VRP version (5.170), not the release Huawei's advisories name (V200R019C10...), which the definition's own source cuts from the brackets and **Test** shows; the release has to be entered on the host | Manual / import | Manual | Gap: no advisory source is synced; Huawei's security advisories are not read, and no version-matched feed of them was looked for. No SSH driver. |
| Ubiquiti EdgeSwitch | The host's stored version (platform `edgeswitch`). Gap: discovery stores a version from sysDescr only where it holds the word "Version" and a number; Ubiquiti documents no sysDescr form, so the version may be empty until it is entered on the host | Manual / import | Manual | The definition's version sources (`agentInventorySoftwareVersion`, `ubntVersion`) are shown by **Test** and not yet stored at discovery (gap). Gap: no advisory source is synced; Ubiquiti's security advisory bulletins are not read. |
| MikroTik RouterOS | SNMP sysDescr at discovery where it holds "Version" and a number (platform `routeros`); else the host's stored version. Gap: MikroTik documents no sysDescr form, so the version may be empty until it is entered on the host | Manual / import | Manual | The definition's version source (`mtxrLicVersion`, the running software) is shown by **Test** and not yet stored at discovery (gap). No SSH driver. Gap: no advisory source is synced; MikroTik's security notices are not read, and no version-matched feed of them was looked for. |
| VyOS | The host's stored version (platform `vyos`). Gap: discovery stores a version from sysDescr only where it holds the word "Version" and a number, which the documented form ("VyOS <version>") does not, so the version is empty until it is entered on the host | Manual / import | Manual | The definition's version source (sysDescr, after "VyOS") is shown by **Test** and not yet stored at discovery (gap). Gap: no advisory source is synced; VyOS's security advisories are not read, and no version-matched feed of them was looked for. |
| Ubiquiti EdgeRouter (EdgeOS) | The host's stored version (platform `edgeos`). Same gap as the EdgeSwitch: Ubiquiti documents no sysDescr form | Manual / import | Manual | The definition's version source (`ubntVersion`) is shown by **Test** and not yet stored at discovery (gap). Gap: no advisory source is synced; Ubiquiti's security advisory bulletins are not read. |
| APC Network Management Card and Smart-UPS | Card: sysDescr `PF` firmware at discovery and every poll (platform `apc-nmc`, the host's version); a discovery that identifies the card over SSH with no SNMP answer reads it from the card's `about` instead. UPS: PowerNet-MIB `upsAdvIdentFirmwareRevision` read by the poll (platform `apc-ups`, tracked device `host:<id>:ups`) | Manual / import | Manual | Gap: Schneider Electric publishes security notifications as documents, with no version-matched vulnerability API, and Plexus does not match versions to CVEs through NVD's CPE data (the NVD client only scores the CVE ids an advisory already names, so a manual or imported card advisory with CVE ids gets its CVSS score and KEV flag). Candidate: NVD CPE matching of the card firmware (gap 6 below). An advisory's `product_match` is compared with the host model, which is the UPS model, not the card's. |
| Synology NAS (DSM) | SYNOLOGY-SYSTEM-MIB `version` at discovery and every poll (platform `dsm`, the host's version, tracked as `<version>-<build>[-<update>]`, e.g. `7.2.1-69057-5`); `upgradeAvailable` shown on the device page only | Manual / import | Manual | Gap: Synology publishes its Product Security Advisories as web pages and an RSS feed whose items carry the advisory id, title and CVE ids but no affected or fixed versions, and no CSAF or other version-matched feed; nothing is synced. The format of the MIB's version string is not documented: the parser follows the release-note and advisory forms, unconfirmed on a live NAS. The "update available" state is not a tracker alert. |
| VMware ESXi and vCenter Server (vSphere source) | The latest collection of a vSphere source (`vsphere_devices` in `versions.py`): each host's `summary.config.product` version and build (platform `esxi`, tracked device `vsphere:<source>:<host reference>`) and, for a vCenter, the server's own `about` version and build (platform `vcenter`, `vsphere:<source>:server`), tracked as `<version>-<build>` (`8.0.3-24022510`). A host whose product was not read is left out; the one host of an ESXi source takes the server's own `about`. Virtual machines are not tracked (vSphere holds a guest name, not a patch level) | Manual / import | Manual | Gap, with the reason: Broadcom publishes its VMware security advisories (VMSA) on its support portal, with no documented feed of affected and fixed builds. The portal's JSON list (Broadcom knowledge base article 408302) is reported to carry the advisory id, title, severity and CVE ids; the affected and fixed builds are in a table on each advisory's page. Neither could be read while this was written, so nothing is synced and no parser was written by guess. A manual or imported advisory matches by release and build (`8.0.3.*,<8.0.3-24585383`), and one with CVE ids gets its CVSS score and KEV flag from enrichment. Candidates: that list plus the advisory pages, or NVD CPE matching (gap 4 below). An ESXi host that is only an inventory host is platform `esxi` only when its stored version or model holds "VMware ESXi", which discovery does not store from sysDescr (no "Version" word): gap. Version and build forms are the vendor's documented `AboutInfo`, unconfirmed against a live server. |
| Windows Server on a Hyper-V server (Windows server agent) | The agent's own reports of each server with the Hyper-V role (`hyperv_monitoring.tracked_devices`): the Windows version with its update revision from the posture report (`10.0.20348.2227`), else the base version of the health report (`10.0.20348`); platform `windows-server`, tracked device `hyperv:<inventory host id>`, linked to that host and listed once. A server whose version was not read is left out. Hyper-V has no version apart from Windows; virtual machines are not tracked (what runs in a guest is not read) | Manual / import | Manual | Gap, with the reason: no advisory feed is synced for this platform. Microsoft's security update guide has a documented API, but its product, revision and supersedence mapping to a build and update revision was not validated, so nothing is matched by guess. What covers the server meanwhile is the same agent's posture report: its pending updates and the known vulnerabilities of its Windows build raise the host's own alerts (the Windows Server row of the first table). A manual or imported advisory matches by version (`10.0.20348.*,<10.0.20348.2700`). A base version without its update revision cannot prove a patch level. |
| Home Assistant Core / OS / Supervisor | Application probe (`app`): Core from `GET /api/config` `version` and the Core update entity's `installed_version` (platform `home-assistant`, tracked device `probe:<id>`); on Home Assistant OS / Supervised installs the OS and Supervisor update entities (`home-assistant-os`, `probe:<id>:os`; `home-assistant-supervisor`, `probe:<id>:supervisor`). Update available (installed vs `latest_version`) shown on the probe and the tracked device, not alerted (as OPNsense's pending update) | GitHub repository security advisories of `home-assistant/core` (synced daily when turned on, no token; source `github-ghsa`) | Partial | Only advisories whose `vulnerable_version_range` is a plain operator-and-version range with an upper bound are synced; free-text ranges ("2025.02 to 2026.01") and companion-app advisories are skipped and counted, and stay manual / import. Home Assistant OS and Supervisor advisories are synced where they are filed in `home-assistant/core`; their own repositories are not listed. Not run against GitHub in the tests (invented advisories). |
| Jellyfin Server | Application probe (`app`): `GET /System/Info/Public` `Version` (platform `jellyfin`, tracked device `probe:<id>`). Jellyfin reports no latest version (`HasUpdateAvailable` is deprecated), so no update available is shown | GitHub repository security advisories of `jellyfin/jellyfin` (as Home Assistant) | Partial | Same mapping rule (an advisory without a package name is the server); pre-release ranges (`<= 12.0-RC5`) are skipped. |

### Hardware lifecycle (end of life and support contracts)

The hardware lifecycle (`netcontrol/hardware_lifecycle.py`,
`netcontrol/routes/hardware_lifecycle.py`, [hardware-lifecycle.md](hardware-lifecycle.md))
matches end-of-life notices to inventory hosts by device type, by part
number (device type part number or model) and by DCIM module part number,
and evaluates contract coverage. A scheduled server-side check raises
`monitoring_alerts` (type `hardware_lifecycle`) for a host past or near its
last date of support and for expiring or expired coverage, once per
condition, resolved when it clears, through the notification channels.

| Vendor / platform | Hardware source | Notice source | Status | Notes |
|---|---|---|---|---|
| Every vendor with inventory hosts (Cisco, Juniper, Arista, Fortinet, Palo Alto, HPE Aruba, Netgear...) | Device type from the device model catalogue (discovery links the model), DCIM modules | Manual / API | Manual | Gap for every vendor: no notice import or sync. Candidate: Cisco's Support EoX API (needs a Cisco support API account), matched by product ID. |
| Cisco Meraki | The Dashboard's own end-of-sale / end-of-support status and dates per device (`eox` of `GET /organizations/{organizationId}/inventory/devices`, asked with the `eoxStatuses` filter), read on each collection | The same read, automatic | Partial | Shown as a badge on Software Versions and in the device detail (`docs/software-versions.md#meraki-hardware-end-of-life`), and listed with the dates on Software > Lifecycle (`docs/hardware-lifecycle.md#meraki-devices`; no device type or notice needed). A device that reaches end of support can raise a software alert, off until an administrator turns it on, once per device, not for a device or group that is not monitored (`docs/software-versions.md#meraki-hardware-end-of-life`). Gap: not in the Lifecycle summary counts, stage filter or CSV export. Only devices with a tracked firmware version are listed. Endpoint and fields checked against Meraki's Dashboard API v1 OpenAPI specification 1.77.0 on 2026-12-22, not a live organization. |
| Cato Sockets (inventory, `cato_socket`) | Device type `cato_socket`, set by the import or by hand; no model is read | None | No | A lifecycle notice matched by device type reaches a Socket host, but no notice source exists and no model is read (gap). Their software release series has an end-of-life status: see [Software lifecycle](#software-lifecycle-end-of-life-per-release-series) below. |
| Appgate, OPNsense, Panorama devices (API-collected) | None | None | No | Not inventory hosts, so no device type and no hardware lifecycle status. Gap: a hardware lifecycle status for topology nodes by model. Their software release series has an end-of-life status: see [Software lifecycle](#software-lifecycle-end-of-life-per-release-series) below. |
| AWS, Azure, GCP | Not applicable | Not applicable | Not applicable | Cloud services have no hardware lifecycle; retirements of instance types and engine versions are not tracked (gap). |

### Hardware components (serials and history)

The monitoring poll reads every hardware component with a serial of an
SNMP-polled inventory host (chassis, stack members, modules, power
supplies, fans, transceivers) at most every 6 hours, sooner after a module
or restart syslog message or trap, and stores them with a history of
`baseline`, `installed`, `removed` (still absent once missing for 30 minutes),
`replaced`, `moved` and `changed` events (`netcontrol/hardware_components.py`,
[hardware-inventory.md](hardware-inventory.md)). It raises no alert: it is
an inventory record, not a health check.

| Vendor / platform | Component list | Source | Notes |
|---|---|---|---|
| Cisco IOS / IOS XE / NX-OS / IOS XR / ASA / FTD | Yes | SNMP ENTITY-MIB `entPhysicalTable` (poll); SSH `show inventory` (Fetch serial action only) | Tested with invented rows and output, not a live device. |
| Juniper Junos | Yes | SNMP JUNIPER-MIB `jnxContentsTable` and `jnxBoxSerialNo`, ENTITY-MIB when that lists nothing | Whether Junos answers ENTITY-MIB is not confirmed. No SSH source. |
| Arista EOS, PAN-OS, FortiOS, HPE Aruba AOS-Switch / AOS-CX, Netgear | Yes, where the device lists serials in ENTITY-MIB | SNMP ENTITY-MIB | What each platform lists (transceivers in particular) is not confirmed. No SSH source (gap). |
| APC UPS, Synology NAS, ICMP-only | No | None | No ENTITY-MIB component table. |
| Cato Sockets (`cato_socket`) | No | None | Not read: the type is on the not-read list (`netcontrol/hardware_components.py`); the serial comes from the import or the source match. |
| Meraki, AWS, Azure, GCP and other API sources | No | None | Not SNMP inventory hosts; serials shown by the vendor views only (gap: no component history). |

### Software lifecycle (end of life per release series)

The software lifecycle (`netcontrol/integrations/software/lifecycle.py`,
`netcontrol/routes/software_eol.py`, [software-versions.md](software-versions.md#software-end-of-life))
gives every tracked device the end-of-life status of the release series it
runs (`supported`, `ending` within the warning window, `end_of_life`,
`unknown`), from an administrator's entry per platform and series, for
OPNsense from a built-in estimate, or for Cisco ACI, Cisco Catalyst SD-WAN,
VMware ESXi, vCenter Server and Windows Server
from a built-in list of published dates. A series that is ending or end of life
becomes a generated advisory (source `lifecycle`, `high` once end of life,
`low` while ending), synced on every scheduled refresh, so its devices get
persisted `software_alerts` and notifications through the software
tracker's channels, which resolve when the device is upgraded.

| Vendor / platform | Series source | End-of-life source | Alerting | Notes |
|---|---|---|---|---|
| [Cisco ACI](cisco-aci.md#software-versions-and-support) | First two release numbers, separately for APIC and switches | Partial: Cisco bulletins for APIC 5.0, 5.1 and switch 15.0, 15.1 (security fixes end 2023-03-15, last support 2023-12-31); APIC 5.2, 5.3 and switch 15.2, 15.3 (2025-12-31 and 2026-12-31) | Yes, on security support | Built-in dates, no live feed. Administrator entries override. Other series have no verified built-in date and remain unknown without an entry. No hardware or contract lookup. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#software-versions-and-support) | First two release numbers. Manager, Controller and Validator: 20.6, 20.9, 20.12, 20.15, 20.18; vEdge: 20.6 and 20.9 only; Manager-collected IOS XE: 17.6, 17.9, 17.12, 17.15, 17.18 | Partial: built-in Cisco bulletin dates for the end of security fixes. Last date of support shown separately in the explanation. | Yes | Administrator entries override. No live date feed; no verified mapping for other series or unclassified software, so unknown without an entry. No automatic hardware or contract check. |
| F5 BIG-IP | Version prefix on a component boundary, such as `17.1` | Manual | Yes, once entered | Unknown until a matching release series has a date. |
| OPNsense | The version (`25.1.4_1` is `25.1`; business edition `24.10`) | Yes: built-in estimate by release cadence (a series ends when its successor ships; estimated as the last day of the successor's release month, never early), confirmed by the firewall's own major-upgrade report (`upgrade_major_version`), administrator entry overrides | Yes | The firewall's details show the series status and an end-of-life series is an informational collection warning. |
| VMware ESXi, VMware vCenter Server | The version: the release, its first two numbers (`8.0.3-24022510` is `8.0`); an administrator's entry that matches the version wins | Partial: a built-in list of the end of general support Broadcom published per release (`VSPHERE_GENERAL_SUPPORT`: 6.5 and 6.7 2022-10-15, 7.0 2025-10-02, 8.0 2027-10-11; source `published`), administrator entry overrides | Yes | Gap: the list is not a feed, so a date Broadcom moves or a new release reaches Plexus only with an update or an entry. 9.0 is not in it (no published date was confirmed) and reads `unknown` until an entry exists. End of technical guidance, two years later, is not tracked: no security patches are released in it. |
| Windows Server (Hyper-V servers) | The build, the first three numbers of the version (`10.0.20348.2227` is `10.0.20348`); an administrator's entry that matches the version wins | Partial: a built-in list of the end of extended support Microsoft published per long-term release (`WINDOWS_SERVER_SUPPORT`: 2016 2027-01-12, 2019 2029-01-09, 2022 2031-10-14, 2025 2034-11-14; source `published`), administrator entry overrides | Yes | Gap: the list is not a feed, so a date Microsoft moves or a new release reaches Plexus only with an update or an entry. Annual Channel releases and any other build read `unknown` until an entry exists. The end of mainstream support and paid Extended Security Updates are not tracked. |
| Every other platform (Cisco, Juniper, Arista, Fortinet, Palo Alto, HPE Aruba, Netgear, APC, Meraki, Cato, Appgate) | Administrator entries (a version prefix on a component boundary) | Manual: administrator entries (or the import API) | Yes, once an entry exists | Gap: no automatic end-of-life source. Candidate: a public end-of-life feed such as endoflife.date, or the vendors' end-of-life bulletins (Cisco's EoX API also covers software releases). |
| AWS, Azure, GCP | Not applicable | Not applicable | Not applicable | Managed services carry no tracked software version. |

## Internet egress and cloud ingress (path trace)

How a flow that leaves one vendor to the internet is checked where it lands
in another (`netcontrol/integrations/pathtrace`, see `docs/path-trace.md`,
"Cato network rules and the egress address").

| Vendor | Egress address of a flow to the internet | Public address of a resource as a trace destination | Filtering checked against the post-NAT source | Notes |
|---|---|---|---|---|
| [Cisco ACI](cisco-aci.md#topology-map-and-path-trace) | Unknown | No inbound translation modeled | No | An L3Out contract can block the flow. A permit cannot prove the installed route, handoff or reply beyond the border leaf. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#topology-map-and-path-trace) | Unknown. Centralized policy can select direct internet NAT through VPN 0 with a static route. | No inbound translation modeled | No | The trace stops at the internet boundary. Even if the request can leave, the reply and overall result are unknown. |
| F5 BIG-IP | Virtual server automap or a SNAT pool where configured | Virtual address and port to one available pool member | Listener selection, not packet filters or iRule execution | [Path Mode](f5-big-ip.md#topology-map-and-path-trace) uses the collected forwarding view and reverses translations for replies. Route domain 0 only. |
| Cato Networks | Yes: INTERNET network rules (`policy.wanNetwork`) evaluated at the Cato Cloud; NAT gives the allocated IP (`popLocations.allocatedIpList`, else the allocated IP's name), several candidates checked each; VIA / OPTIMIZED / NONE give an unknown public address (a PoP's shared address is not reported); rules that match only by name are listed | n/a | n/a | Custom category contents are not in the API (reported as not collected); BACKHAUL egress is not traced past the site. |
| Cisco Meraki | Partial: uplink NAT when the deployment mode is collected | Yes: 1:1 NAT, port forwarding | Yes (inbound rules) | |
| OPNsense (inventory host with a config.xml backup) | Yes: automatic, hybrid and manual outbound NAT, source NAT rules and 1:1 NAT to the interface or target address | Yes: port forwards (wan address or a listed address) and 1:1 NAT | Yes: filter rules per interface in pf order (quick first, then last match), floating `out` rules | Read from the stored config.xml (`pathtrace/opnsense_config.py`); routes are the routing table the collection stores as the host's route capture (`pathtrace/opnsense_routes.py`: connected, static, DHCP / PPPoE / router advertisement, FRR, blackhole), whose live interface addresses also resolve a DHCP / PPPoE / DHCPv6 / track6 interface's address and network; before the first capture (or with the routing table option off) the configured static routes and default gateway, so a default-route-only destination is unknown; aliases config.xml cannot resolve (URL tables, GeoIP, ASN, host names, firewall-filled tables) are resolved from the pf tables the collection stores (`firewall/alias_util`, migration 0123: a complete table decides, a truncated one decides only what it holds, a missing one leaves the rule unknown; at most 9,999 entries per table, 30,000 and 30 tables per collection; bogon tables never read); policy-based routing, VPN interface rules, bogons and NPTv6 are notes. Rule views and backup-to-backup rule diffs: `docs/opnsense-topology.md`. |
| AWS | n/a | Yes: EC2 instance public / Elastic IP on its interfaces, delivered to the private address at the internet gateway | Yes: network ACL and security groups; an unknown public source is unknown unless a rule allows every address | Managed services (RDS, load balancers, VPC endpoints and the others with an address) are trace ends, by address or collected DNS name, with their own security groups and the Classic Load Balancer or endpoint port that takes the flow; a public IP on a load balancer's interface (or an NLB's one Elastic IP) is delivered to its private address. ALB / NLB listeners and targets are not collected (gap: the port is not judged, the trace ends at the load balancer). |
| Azure | n/a | Yes: VM public IP on its NIC | Yes: subnet and NIC network security groups | Load balancers (frontends, public IPs, rules), application gateways (frontends, listeners, WAF), private endpoints are trace ends with their subnet's NSG and the rule or listener that takes the port; an Azure Firewall's public address is translated by its DNAT rules (classic or firewall policy) and followed to the translated address. A public load balancer ends the trace at the load balancer: backends are not collected by address (gap). |
| GCP | n/a | Yes: instance external IP | Yes: VPC firewall rules | Load balancers (forwarding rules with their backend services), Private Service Connect endpoints and service attachments, Cloud SQL and Memorystore for Redis instances are trace ends by internal address or collected DNS name, with the forwarding rule's (or endpoint's) ports; an external forwarding rule ends the trace at the load balancer, as backends are not collected by address (gap). |

### Cato egress vs cloud allow-lists (scheduled check)

The same evaluation run on the server after every Cato collection and cloud
discovery, and on demand: cloud filter rules that admit a Cato account's
allocated IPs, checked against the network rule a flow from every Cato site
range and remote user to the protected public address matches. Findings are
persisted (`cato_egress_findings`) and warnings alert (monitoring alert on a
matched inventory host, else the notification channels); see
`docs/path-trace.md`, "The egress check".

| Cloud | Rules read | Resources checked | Status | Notes |
|---|---|---|---|---|
| AWS | Security group inbound rules (CIDR sources); admission through network ACL + security groups | EC2 instances with a public or Elastic IP; load balancers whose public IP is on their interface (or one Elastic IP with one private address), with their security groups | Yes | Public RDS instances and load balancers whose public addresses are not collected are not checked (gap). Prefix-list and security-group sources are not Cato addresses and are skipped. |
| Azure | Subnet and NIC NSG inbound rules (CIDR sources, destination covering the VM) | VMs with a public IP; application gateways with one public and one private frontend (subnet NSG); Azure Firewall DNAT rules (classic and firewall policy) whose sources name an allocated IP | Yes | Public load balancers are not checked: their filters apply at the backends, not collected by address (gap). Service tags are skipped. |
| GCP | VPC firewall ingress rules that target the instance (source ranges) | Instances with an external IP | Yes | Hierarchical / network firewall policies: not collected (an evaluation through them is unknown). External load balancers are not checked: their firewall rules apply at the backends, not collected by address (gap). |

### Cato shared hosts vs Azure (scheduled check)

Whether the hosts a Cato account's Shared Hosts rules name (multi-session
VDI hosts whose Cato Client tunnels each user session to the Cato system
range, `10.254.254.0/24` by default) can reach a Cato Socket: the route from
the host subnet to the system range, the next-hop appliance (IP forwarding,
in a Cato site range), the network security groups for GRE over UDP
(udp/4754) on both sides, and the route back. Run on the server after every
Cato collection and Azure discovery, and on demand; findings are persisted
(`cato_egress_findings`, `check_name` `shared_host`) and warnings alert
(monitoring alert on a matched inventory host, else the notification
channels). See `docs/cato-topology.md`, "Shared Hosts check (Azure)".

| Cloud | Routing read | Filters read | Status | Notes |
|---|---|---|---|---|
| Azure | Effective routes of the host subnet (user routes, system routes, peerings, gateway routes) and of the next hop's subnet for the return | Subnet and NIC NSGs, host side outbound and next-hop side inbound with the system range as the destination; NIC IP forwarding | Yes | The `GREOverUDP` registry value is not visible (reported as an informational note); routes learned over BGP or ExpressRoute are not collected (undetermined). |
| AWS | n/a | n/a | Gap | Not checked: an EC2 host would need its route table's route for the system range to the vSocket's interface, the source/destination check off on that interface and its security groups for the tunnel; not implemented. |
| GCP | n/a | n/a | Gap | Not checked: a Compute Engine host would need a custom static route for the system range to the vSocket instance, IP forwarding on it and VPC firewall rules for the tunnel; not implemented. |

## Vendor alert feeds

Plexus reads the vendor's own alerts separately from the collections that
feed availability. The interval varies by feed. Alerts are
persisted, deduplicated and raised server-side into `monitoring_alerts` (on a
matched inventory host) or the notification channels.

| Vendor / source | Alert feed | Status | Notes |
|---|---|---|---|
| [Cisco ACI](cisco-aci.md#apic-faults) | APIC `faultInst` every 900 s per live source by default | Yes | Current faults only. Acknowledgement, absence and recovery in a collection do not clear them. Recognized outages can share an alert with availability or the linked device. A short fault or clear can be missed. Requires separate fault read access. |
| F5 BIG-IP | None | No | Plexus evaluates collected states, health and expiry. There is no separate event feed. |
| [Cisco Catalyst SD-WAN](cisco-sdwan.md#manager-alarms) | Manager alarm pages and individual alarm details every 300 s per live source by default | Yes | Explicit Manager clears only. Alarms first seen cleared go straight to history. Recognized device and site outages share notifications with availability. Device matching requires recorded system IP ownership at alarm start. Initial 24-hour lookback can miss older active alarms; up to 25 outstanding details rechecked per poll. Requires Alarms read. Fields, timing and rule names not verified on a live fabric. |
| Cisco Meraki | Assurance alerts polled every 60 s (`organizations/{id}/assurance/alerts`); optional webhook receiver (`POST /api/webhooks/meraki`) | Yes | `docs/meraki-alerts.md`. One alert per device and condition across both paths; device-down is not notified twice with the topology availability tracker. Checked end to end on invented data (`docs/meraki-alerts.md#checked-end-to-end`): poll and webhook ingestion, repeated deliveries, the degraded availability alert's message and **What Meraki reports** detail for MR, MS, MX, MG, MV and MT (Systems Manager and unknown types on the Meraki alert's page), unreadable or missing readings, and recovery. Gaps: a Meraki alert other than device-down and the degraded alert of the same device are both notified; no camera, Systems Manager or unknown-type detail beyond what the alert carries (no documented API call); not checked against a live organization. |
| APC Smart-UPS (Network Management Card) | SNMP traps (PowerNet-MIB, v1 / v2c / v3) to the Plexus trap receiver (UDP 10162) | Yes | `docs/apc-ups.md#snmp-traps`. On battery, power restored, low battery, overload, bypass, off / sleep, battery replacement, no batteries and communication lost / established raise or resolve the poll's alerts on the matched `apc_ups` host, and every APC trap re-polls the host within seconds. Accepted only from an inventory host address (listener allowlist) with the host's stored SNMP community (SNMPv3: the host's SNMPv3 poll user), through the receiver's bounded queue. The receiver is turned on in Settings > Syslog & Traps and then starts with Plexus (Docker publishes host 162 to it). |
| Synology NAS (DSM) | None | Not applicable | Synology's MIB guide: "DSM does not support SNMP traps". The NAS state arrives with the poll only; DSM's own notifications (e-mail, push) are not received. |
| Cato Networks | Events feed (`eventsFeed` GraphQL query) polled every 60 s per account from its stored marker, filtered to the mapped sub-types: Disconnected / Connected / Reconnected (a site, or a Socket link when the event names the interface), Alt. WAN Disconnected / Connected, HA Not Ready / Ready, LAN port disconnected / connected (listed only), Socket Fail-Over and Last-Mile Quality (one-shot, closed after 24 h) | Yes | `docs/cato-alerts.md`. Persisted in the vendor-neutral `vendor_alerts` store (migration 0132), one alert per entity and condition, raised server-side into `monitoring_alerts` (Socket serial, else the tracker's host of the site) or the notification channels, cleared by the recovery event or when a later collection shows the site and its links up. A site or link down is not notified twice with the topology availability tracker; topology mutes apply. The account must have the events feed enabled; a refusal is shown per account in the settings (hourly back-off). Not checked against a live account: the sub-types' meaning (read from their names), the record time format, the site ID matching the snapshot's site ID, and the rate limit. They alert; they do not feed the availability history or uptime %. |
| AWS | Polled every 300 s per account with the discovery credentials (no inbound receiver): CloudWatch alarms in `ALARM` (`DescribeAlarms`, metric and composite, per region), AWS Health open / upcoming issues and scheduled changes with their affected resources (`DescribeEvents`, `DescribeAffectedEntities`), impaired EC2 system / instance / attached EBS status checks and scheduled instance events (`DescribeInstanceStatus`, per region) | Yes | `docs/cloud-alerts.md`. Current-state reads through the shared `vendor_alerts` pipeline: an alert resolves when a complete read of its region and part no longer reports it; a failed or partial read resolves nothing and is shown per account without back-off. Raised server-side into `monitoring_alerts` (the tracker's host of the instance or service the alarm names) or the notification channels; topology mutes apply; an impaired status check is not notified twice with the tracker. Each part can be switched off. AWS Health needs a Business support plan or higher: without one the account shows so and Health is re-asked daily. Severity: alarms warning (critical when named so), Health issue critical / warning, status checks critical. Not checked against a live account: the `DescribeInstanceStatus` key names, the region value of a global Health event, the matching of dimensions to managed services. Log alarms, EventBridge events (VPN tunnel state, Direct Connect) are not read. |
| Azure | Polled every 300 s per subscription with the discovery credential over ARM REST (no inbound receiver): fired Azure Monitor alerts (`Microsoft.AlertsManagement/alerts`, api-version 2019-03-01: metric, log, activity log, Service Health and Resource Health alert rules) and Resource Health availability statuses (`Microsoft.ResourceHealth/availabilityStatuses`, api-version 2025-05-01) | Yes | `docs/cloud-alerts.md`. Current-state reads through the shared `vendor_alerts` pipeline: an alert resolves when a complete read no longer reports it (monitor condition `Resolved`, closed, or the resource `Available`); `Unknown` neither opens nor resolves; a failed or partial read resolves nothing. Severity `Sev0` / `Sev1` critical, `Sev2` warning, `Sev3` / `Sev4` info; `Unavailable` critical, `Degraded` warning. Raised server-side into `monitoring_alerts` (the tracker's host of the VM or service) or the notification channels; topology mutes apply; a Resource Health outage is not notified twice with the tracker. Each part can be switched off. Needs Reader or Monitoring Reader. Public cloud only. An alert fired longer than 30 days drops out of the read (`timeRange=30d`) and resolves. Not checked against a live subscription. |
| OPNsense | Syslog forwarded to the Plexus syslog receiver (UDP 1514; Docker publishes 514): gateway alarms (`dpinger`), CARP transitions and demotion (`kernel`), IPsec IKE SA up / down (`charon`), OpenVPN instance up / down, configuration saves (`config`, `audit`), Suricata alerts (`suricata`: a read of the IDS alerts only, see Security events below) | Partial | `docs/opnsense-topology.md#syslog`. Each message starts an immediate collection of the firewall's topology source (5 s after the first message, at most one per source a minute, never two at once), so the availability tracker raises or resolves its gateway, tunnel and CARP alerts within seconds and a configuration change gets its config.xml backup and drift check right away; the messages raise no alert of their own (no duplicate of the tracker's). The source is found by the firewall's inventory host or by its collected addresses (no inventory host needed, but a sending address that is not an inventory host address must be added to the listener allowlist's extra networks, `docs/administration.md#listener-sources`). Gaps: WireGuard logs no peer state; an IPsec child SA (phase 2) coming up is not a trigger (every rekey logs it); a triggered collection is the full one (tens of seconds with the firmware audit on). |
| GCP, Cisco FMC, Palo Alto Panorama, Appgate SDP | None | No | Gap. Their state reaches Plexus only through the scheduled collection (topology availability tracker); none has a push trigger that starts an immediate collection (OPNsense's syslog trigger is the model). |

### Device syslog (inventory hosts)

Syslog sent by an inventory host to the Plexus syslog receiver is matched
on the server against the syslog alert rules (raised and resolved into
`monitoring_alerts` and the notification channels), starts a config
backup and drift check on a configuration change message, and re-polls
the host on an interface-down, module down / back online, reload or
restart message (`netcontrol/syslog_rules.py`, `docs/syslog-rules.md`).
The temperature, HA switchover and device restart rules mirror the trap
rules of the same keys (severity, auto-resolve and re-poll), so an event
alerts the same way by trap or by syslog. Custom rules
(tag, text or RE2 regex) work on any vendor's messages; the cells below
are the built-in rules and triggers. The same intake rules apply to every
vendor: the trap, syslog and flow listeners accept only inventory host
addresses by default, plus the admin's extra networks, with a per-source
rate limit (`netcontrol/listener_sources.py`,
`docs/administration.md#listener-sources`); an SNMPv1 / v2c trap needs the
host's stored community, an SNMPv3 trap the host's SNMPv3 poll user; a syslog message resolves only a `syslog` alert of
its own host, and configuration-change backups have a per-host cooldown.

| Vendor / platform | Built-in alert rules | Config change trigger | Re-poll trigger | Status | Notes |
|---|---|---|---|---|---|
| Cisco IOS / IOS XE | Interface flapping, OSPF and BGP neighbor down, power supply and fan (IOS XE `IOSXE_PEM`, Catalyst 9000 `PLATFORM_FEP` and `PLATFORM_THERMAL` `FRU_FAN_FAILURE` / `FRU_FAN_RECOVERY`), module down (IOS XE `IOSXE_OIR` / `SPA_OIR` card and SPA offline / removed, cleared by `ONLINECARD`; Catalyst 3750 / 2975 `STACKMGR-4-SWITCH_REMOVED` / `SWITCH_READY`; Catalyst 6500 `C6KPWR-SP-4-DISABLED`; Catalyst 4500 `C4K_IOSMODPORTMAN` `MODULEREMOVED` / `MODULEOFFLINE`, cleared by `MODULEONLINE`), temperature (`ENVIRONMENTAL-1-ALERT` Temp sensors, Catalyst 9000 `PLATFORM_THERMAL`, classic `HARDWARE-*-THERMAL_*`, `ENVMON` overtemp, Catalyst 4500 `C4K_IOSMODPORTMAN` temp, each cleared by its normal form), HA switchover (`REDUNDANCY-3-SWITCHOVER` / `STANDBY_LOST`, classic stack `STACKMGR-4-MASTER_ELECTED`), device restarted (the reload / restart forms), login failures | `SYS-5-CONFIG_I` | Link down, module down / online, `SYS-5-RELOAD`, `SYS-5-RESTART`, `SYS-6-BOOTTIME` | Yes | Classic Catalyst fans (`HARDWARE-2-FAN_ERROR`, 3750-X `PLATFORM_ENV-1-FAN` / `FRU_PS_FAN_FAILED`), 3750-X power supply signal (`PLATFORM_ENV-1-FRU_PS_SIGNAL_FAULTY`) and ISR G2 fans (`ENVMON-3-FAN_FAIL` / `FAN_OK`) are built in. Gap: ISR G2 power supply messages (no ISR G2 guide retrievable; the Catalyst guide's `ENVMON-*-POWER_*` forms have a bare text that does not tell failure from recovery); Catalyst 9000 stack member and new active messages (`STACKMGR` is not in the IOS XE system message guides; the classic removed form matches the IOS XE text seen in community logs, unconfirmed); the Catalyst 6500 module power-off has no documented recovery or admin form (resolves after 24 hours). |
| Cisco IOS XR | Interface flapping, OSPF and BGP neighbor down, power supply (`PLATFORM-PWR_MGMT` / `PWRMON` `MODULE_FAILURE`, `PLATFORM-ENVMON` `POWERSUPPLY_NONOP` / `_CLEAR`), fan (`PLATFORM-ENVMON` `FAN_FAIL` / `FANTRAY_FAIL` and their `_CLEAR`), module down (`INVMGR` / `OIRD` `OIROUT`, `SHELFMGR` node reset, shutdown and failed-load forms), temperature (`PLATFORM-ENVMON` `CHASSIS_OVERTEMP` / `CARD_OVERTEMP` and `_CLEAR`), HA switchover (`HA-REDCON-6-GO_ACTIVE`, `STANDBY_CONNECTION_DOWN`, `PLATFORM-REDDRV` `GO_ACTIVE` / `ROLE_CHANGE` to active), device restarted, login failures | `MGBL-CONFIG-6-DB_COMMIT` | Link down, module down, `INSTALL-INSTMGR-4-CALLING_PLATFORM_RELOAD_NODES_ALL`, `PLATFORM-SHELFMGR-6-SYSTEM_COLD_START` | Yes | Forms from the IOS XR System Error Message Reference 5.1.1 (32-bit IOS XR). Gap: the 64-bit IOS XR / XR7 message sets were not retrieved; no recovery message for a module (node state values undocumented, resolves after 24 hours); no reload command message in the reference. |
| Cisco NX-OS | Interface flapping, OSPF and BGP neighbor down, power supply, fan, module down (`MODULE-2-MOD_FAIL` / `MOD_FAILURE` / `MOD_NOT_ALIVE`, `PLATFORM-2-MOD_REMOVE` / `MOD_PWRDN` / `MOD_PWRFAIL` / `MOD_PWRDENY`, fabric `XBAR_REMOVE` / `XBAR_PWRDN` / `XBAR_PWRFAIL`, cleared by `MODULE-5-MOD_OK`, `ACTIVE_SUP_OK` / `STANDBY_SUP_OK`, `XBAR_OK`), temperature (`PLATFORM` `MOD_TEMPMAJALRM` / `MINALRM` / `WARMALRM` / `SHUTDOWN`, `SYS_SHUTDOWN`, cleared by `MOD_TEMPOK` / `MOD_TEMPMAJOR_OK`), HA switchover (`SYSMGR` switchover, standby boot and redundancy heartbeat forms), device restarted, login failures | `VSHD-5-VSHD_SYSLOG_CONFIG_I` | Link down, module down / online, `PLATFORM-2-PFM_SYSTEM_RESET` | Yes | Gap: `MOD_PWRDN` does not tell a CLI power-off apart; diagnostic failures (`MOD_DIAG_FAIL`) and the lower-case `XBAR_FAIL` forms are not built in. |
| Cisco ASA | Interface flapping (`411002`), power supply (`735004`, `735006` redundancy lost, cleared by `735003` / `735005`), fan (`735002`, `735012` power supply fan, cleared by `735001` / `735011`), temperature (`735007` / `735008` / `735015` / `735016` / `735018` / `735019` and the thermal shutdowns, cleared by `735017` / `735020` / `735021` / `735026`), HA failover (`104001` to `104003`, `104500` / `104501`, `103001`, `103004`, `105005`, `105011`, `105032`, `105043`, `105037`), device restarted (`199001`, `199002`), login failures (`113005`, `113015`, `605004`, `611102`) | `111008`, `111010` (not show commands) | Link down, `199001`, `199002` | Partial | Gap: ASA has no routing-neighbor rule here (OSPF / BGP on ASA log in other formats); failover alerts are per firewall and resolve by time (the polled failover state is the backstop); cluster (`747xxx`) messages are not built in. |
| Cisco FTD | The ASA forms under `%FTD-<level>-<id>` (6.3 on): interface flapping (`411002`, FTD's `Interface ..., changed state to down` wording), power supply, fan, temperature, HA failover, device restarted, login failures (`113005`, `113015`, `611102`; `605004` is not in the FTD guide) | `111008`, `111010` (not show commands) | Link down, `199001`, `199002` | Partial | `docs/syslog-rules.md`. Ids from the Cisco Secure Firewall Threat Defense Syslog Messages guide; no parser change (the `%FTD-` tag is read like `%ASA-`). Gap: as ASA; FTD-managed devices also report through FMC, which sends no syslog to Plexus. |
| Arista EOS | Interface flapping, OSPF and BGP neighbor down, power supply (`PWRMGMT-3-PSU_STATUS_FAILED` / `OK`, `INPUT_POWER_LOSS`), fan (`ENVMON-3-FANFAILED` / `FANOK`), module down (`HARDWARE` `CARD_LOST_POWER` / `CARD_LOST_COMMUNICATION` / `CARD_FAIL_TO_POWER_ON`, `FRU` `CARD_REMOVED` / `CARD_FAILURE`, cleared by `CARD_POWERED_ON`), temperature (`ENVMON` card, power supply and system overheat forms, cleared by their temperature-normal forms), HA switchover (`REDUNDANCY` switchover and disabled forms, MLAG inactive / peer link down, cleared by MLAG active), device restarted (`SYS-5-SYSTEM_RESTARTED`, `KERNEL_PANIC`, `WATCHDOG_ERROR`), login failures (`sshd` `Failed password for`) | `SYS-5-CONFIG_I` | Link down, module down / online, `SYS-5-SYSTEM_RESTARTED` and the reboot-reason forms | Partial | Gap: the forms come from the EOS System Message Guide 4.12.10 (2015), the only one retrievable; newer releases are unconfirmed; no message before a reload was found, only the restart after it. |
| Juniper Junos | Interface flapping, OSPF and BGP neighbor down, power supply and fan (`CHASSISD_SNMP_TRAP*`), module down (`CHASSISD_SNMP_TRAP*` `FRU removal` / `power off` / `failed` / `offline` of an FPC, PIC, RE, CB, SIB and other module FRUs, cleared by `FRU online`; not an operator's power off), temperature (`CHASSISD` over-temperature, FRU and Routing Engine temperature forms, `CHASSISD_SNMP_TRAP*` `Over Temperature` / `Temperature back to normal`), HA switchover (`CHASSISD_LOST_MASTERSHIP`, `UI_MASTERSHIP_EVENT`, `JSRPD` redundancy group, SRG, control / fabric link and split brain forms), device restarted, login failures | `UI_COMMIT_COMPLETED` | Link down, module down / online, `UI_REBOOT_EVENT`, `SNMPD_TRAP_COLD_START`, `SNMPD_TRAP_WARM_START` | Yes | Gap: chassisd's own FRU messages (`CHASSISD_FRU_*`) are not built in (their reference entries could not be retrieved); the trap forms cover the same events. |
| Fortinet FortiOS | Interface down (`FGT-0100020099`), OSPF and BGP neighbor down (`FGT-0103020302`, `FGT-0103020300`), power supply (`FGT-0100022105`, `22114` / `22104`, `22115`), fan (`FGT-0100022108` / `22151`), module down (`FGT-0100022111` / `22112`, FPC down / up due to a PSU action), temperature (`FGT-0100022109` / `22152`, cleared by `22153`), HA (`FGT-0108037892`, `37893`, `37898`, `37901`, `35013`, `35016`), device restarted, login failures (`FGT-0100032002`) | `FGT-0100044544` to `FGT-0100044547` (path, object and attribute configured) | Link down, `FGT-0100032138` (Device rebooted), `FGT-0100032200` (Device shutdown), `FGT-0100032545` (Scheduled daily reboot started), `FGT-0100032009` (FortiGate started) | Partial | `docs/syslog-rules.md`. Tagged `FGT-<logid>` from the key=value format (default or RFC 5424). Log ids from the FortiOS Log Message Reference (6.4 to 7.6), not yet checked against a live firewall. Gap: the reference gives no `msg` text, so the OSPF Down / Up and link-monitor wordings are unconfirmed; `20090` (Interface link status changed) is not built in; power supply, fan, temperature and HA alerts are per firewall; the module forms cover only FortiGate 6000 / 7000 FPCs. |
| Palo Alto PAN-OS | Interface down (`link-change`), OSPF and BGP neighbor down (legacy routing engine `routed-OSPF-neighbor-down` / `-full`, `routed-BGP-peer-left-established` / `-enter-established`), power supply (`ps-failure`), fan (`fan-failure`), HA (`state-change` `HA Group <n>: Moved from state ...`, from a Palo Alto knowledge base example), login failures (`auth-fail`) | A CONFIG log `commit` with result `Succeeded` (not candidate edits) | Link down | Partial | `docs/syslog-rules.md`. Tagged `PAN-SYSTEM-<event id>` / `PAN-CONFIG` / `PAN-<type>` from the default CSV format. Written from the PAN-OS syslog field descriptions and system log reference, not yet checked against a live firewall. Gap: Advanced Routing Engine events and reload / restart (the system log reference lists none), administrator logins not told apart from VPN / portal logins in `auth-fail`, custom log formats, module / slot and temperature events (the reference has only messages without an event id for them). |
| HPE Aruba AOS-CX | Interface down (`AOSCX-404`), OSPF neighbor down (`AOSCX-2401`, `AOSCX-2404`), BGP neighbor down (`AOSCX-2902` / `2901`), power supply (`AOSCX-304`), fan (`AOSCX-214`), module down (`AOSCX-3202` removed, `3207` failed, VSF `9913` lost member), temperature (`AOSCX-803`), HA (VSX `AOSCX-7001` ISL down, `7005` keepalive failed), device restarted, login failures (`AOSCX-5210`, `AOSCX-5216`) | None | Link down, module down, `AOSCX-706` / `707` (system reboot), `AOSCX-1206` / `1236` (module rebooted) | Partial | `docs/syslog-rules.md`. Tagged `AOSCX-<event id>` from the `Event\|<id>\|...` format. Ids from the AOS-CX 10.17 Event Log Message Reference; the module, VSF, VSX and temperature forms from search excerpts of the 10.13 to 10.15 references (the pages refuse automated reading). Gap: no configuration change event in the reference; power supply, fan, module, temperature and VSX faults have no recovery message with known text (resolve after 24 hours / 60 minutes). |
| HPE Aruba AOS-Switch | Interface down (`AOSS-00077`), OSPF neighbor down (`AOSS-02703`), BGP neighbor down (`AOSS-03073` / `03072`, per switch), power supply (`AOSS-00071`, `AOSS-02797`), fan (`AOSS-00070`), module down (`AOSS-00402` stack member lost), temperature (`AOSS-00424` over-temperature, 16.10), HA (`AOSS-03278` commander elected), device restarted, login failures (`AOSS-00419`, `AOSS-03345`) | `AOSS-03125` (startup configuration saved) | Link down, module down, `AOSS-00063` (SYSTEM went down), `AOSS-00066` (System Booted), `AOSS-00064` (crash reason) | Partial | `docs/syslog-rules.md`. Tagged `AOSS-<event id>` from the `<event id> <facility>:` format. Ids from the ArubaOS-Switch 16.09 Event Log Message Reference; the stack, commander and temperature forms from search excerpts of the 16.10 / 16.11 references. Gap: an unsaved running configuration change logs nothing the reference lists; an administratively disabled port logs the same off-line message as a link failure; slot module events and the temperature-normal message were not retrieved with their text; ids differ between 16.08 and 16.10. |
| Netgear, APC (inventory) | None | None | None | No | Gap: their syslog formats have no built-in rule or trigger; custom rules only. Netgear publishes no log message reference; APC documents event texts (`UPS: On battery due to an input power problem`, `System: Coldstart`) but not the syslog line that carries them. APC UPS state changes arrive as SNMP traps instead (row above). |
| Synology NAS (inventory) | None | None | None | No | Gap: DSM's syslog formats have no built-in rule or trigger; custom rules only. |
| OPNsense (topology source; inventory host or not) | Login failures (`audit` `could not authenticate for`: web GUI, SSH) | Re-collection of the source (`config-event: new_config`, `changed configuration to`): config.xml backup and drift | Re-collection of the source on a gateway alarm, CARP transition or VPN up / down (the availability tracker raises the alerts) | Yes | `docs/opnsense-topology.md#syslog`, `docs/syslog-rules.md`. Matched by program (RFC 5424 APP-NAME / RFC 3164 tag); no other built-in alert, so gateway, tunnel and CARP alerts are not duplicated. Gap: WireGuard and IPsec phase 2 establishment. |
| Cato, AWS, Azure, GCP, Cisco Meraki, Cisco FMC, Panorama, Appgate (API-collected) | Not applicable | Not applicable | Not applicable | No | API-polled platforms send no syslog to Plexus; their state comes from the scheduled collections (and Meraki's alert feed above). |

#### Syslog event rule packs

The layer 2, routing / tunnel neighbor and device health rules
(`docs/syslog-rules.md#event-rule-packs`), raised and resolved on the
server like the rules above.

| Vendor / platform | Layer 2 | Routing and tunnel neighbors | Device health | Status | Gaps |
|---|---|---|---|---|---|
| Cisco IOS / IOS XE | STP root change, topology changes (5 in 10 min), root / loop guard and Bridge Assurance blocking, err-disabled port (every cause: BPDU guard, UDLD, port security, storm control ...), port security violation, traffic storm, MAC flapping (3 in 10 min), CDP duplex mismatch | HSRP failover, EIGRP neighbor down, IS-IS adjacency down, IPsec (crypto session) down, IP SLA tracked probe down | PoE fault, optic Rx / Tx power threshold, RADIUS server dead, NTP sync lost, Smart Licensing expiry, PKI certificate expiry / renewal failure, memory allocation failure and crash | Partial | TACACS+ dead (no form in the guide), tracebacks (appended to other messages), a confirmed RADIUS alive text on IOS XE 17; checked against invented samples only. |
| Cisco NX-OS | None | EIGRP neighbor down, IS-IS adjacency down | Service crash (`SYSMGR-2-SERVICE_CRASHED`) | Partial | Gap: layer 2, HSRP, IP SLA, PoE, optics, AAA, NTP, license and certificate messages (not confirmed in the NX-OS references read). |
| Cisco IOS XR, ASA / FTD | None | None | None | No | Gap: no message reference for these events was retrieved. |
| Juniper Junos, Arista EOS, HPE Aruba AOS-CX / AOS-Switch | None | None | None | No | Gap: the system log references could not be retrieved; custom rules work on their messages. |
| Fortinet FortiOS | None | None (IPsec through the `fgTrapVpnTunDown` / `Up` traps) | None | No | Gap: log id `37138` (IPsec connection status changed) documents no values for its `action` field. |
| Palo Alto PAN-OS | None | None | None | No | Gap: no IPsec tunnel or Advanced Routing Engine event id in the system log reference. |

### SNMP traps (inventory hosts)

An SNMPv1 / v2c trap (or v2c inform, acknowledged with a Response), or
an SNMPv3 trap from an inventory host authenticated and decrypted with that
host's SNMPv3 poll user (`netcontrol/snmpv3_traps.py`: exact security
level, RFC 3414 time window and replay check, MD5 / SHA-1 / SHA-256 /
SHA-512, DES / AES-128 / AES-192 / AES-256), is decoded and named from the
trap registry (`netcontrol/snmp_traps/`, built
from the vendors' MIB texts) and stored with its name and decoded varbinds
(Monitoring > Events). A trap from an inventory host that carries the
host's stored community (SNMPv3: passes those checks; one that fails them
is dropped and counted as `trap_dropped_v3`) is matched on the server against the built-in
trap rules and the operator's custom trap rules (by trap OID, OID prefix or
name, with varbind conditions, an instance varbind and a clearing trap;
unnamed traps included) (`netcontrol/trap_rules.py`, the syslog rule
engine with a second source), raised and resolved into `monitoring_alerts`
and the notification channels as their own family (type `trap`, metric
`trap_<rule>` / `trap_custom_<id>`: independent of the syslog and polled
alerts), starts the syslog config backup and drift trigger (same debounce
and cooldown) and re-polls the host on a state change. A Cisco
`clogMessageGenerated` trap is also run through the syslog rules and
triggers as the syslog line it carries (syslog alerts, the syslog dedup
key). The threshold counters are rebuilt from the stored traps at startup
(SNMPv1 / v2c only). A trap from a source admitted only by
an extra network or the `any` policy is stored, never acted on. SNMPv3
informs from inventory hosts are authenticated against the trap receiver's
own SNMPv3 engine and answered (engine ID discovery, time window Report,
Response); not yet checked against a live device. See `docs/snmp-traps.md`. None of the
forms below has been run against a live device: the samples in
`tests/test_snmp_traps.py` are built from the MIB definitions.

| Vendor / platform | Traps named (MIB) | Built-in alert rules | Config change trigger | Re-poll trigger | Status | Gaps |
|---|---|---|---|---|---|---|
| Every platform (standard MIBs) | SNMPv2-MIB `coldStart`, `warmStart`, `authenticationFailure`; IF-MIB `linkDown` / `linkUp`; ENTITY-MIB `entConfigChange`; ENTITY-STATE-MIB; BGP4-MIB; OSPF-TRAP-MIB neighbor / interface state, errors; BRIDGE-MIB `newRoot` / `topologyChange`; VRRP-MIB, VRRPV3-MIB; RMON-MIB alarms | Interface down, BGP and OSPF neighbor down, VRRP master change (HA), device or agent restarted, SNMP authentication failures (5 within 5 min, one alert per device) | None | Link down, BGP / OSPF state, restart | Yes | ENTITY-STATE-MIB and ENTITY-MIB traps are named but raise nothing (no entity class in the varbinds). |
| Cisco IOS / IOS XE / IOS XR / NX-OS | CISCO-ENTITY-FRU-CONTROL-MIB (module status, FRU inserted / removed, power status, fan tray), CISCO-ENVMON-MIB (supply, fan, temperature, voltage, shutdown), CISCO-CONFIG-MAN-MIB, CISCO-STACKWISE-MIB, CISCO-RF-MIB, CISCO-BGP4-MIB (`cbgp*`, `cbgpPeer2*`), CISCO-ENTITY-SENSOR-MIB, CISCO-SYSLOG-MIB `clogMessageGenerated` | Module down, power supply, fan, temperature, BGP neighbor down, HA switchover (`ciscoRFSwactNotif`, `cswStackNewMaster`), plus the standard rules | `ciscoConfigManEvent` (destination running), `ccmCLIRunningConfigChanged` | Module, power, fan, temperature, BGP, switchover | Yes | `cefcPowerStatusChange`, voltage and `entSensorThreshold*` (no sensor type in the varbinds) are named only. `clogMessageGenerated` goes through the syslog rules and triggers as the syslog line it carries (`%FACILITY-SEVERITY-MNEMONIC: text`, built from the CISCO-SYSLOG-MIB definitions, not checked against a live device). |
| Cisco ASA / FTD | The standard and Cisco MIB traps above that the platform sends | As above | As above | As above | Partial | Gap: no ASA failover notification in the Cisco MIBs retrieved (CISCO-FIREWALL-MIB has none); failover reaches Plexus as syslog, and the poll reads the failover state ([HA and redundancy state](#ha-and-redundancy-state)). |
| Juniper Junos | JUNIPER-MIB chassis traps and their OK forms (power supply, input, fan, temperature, FRU removal / insertion / power / failed / offline / online / check, redundancy switchover, hard disk, dying gasp), BGP4-V2-MIB-JUNIPER, JUNIPER-CFGMGMT-MIB, JUNIPER-CHASSIS-CLUSTER-MIB switchover, JUNIPER-VIRTUALCHASSIS-MIB member / port | Power supply, fan, temperature, module down (module FRU types; operator offline left out; Virtual Chassis member), BGP neighbor down, HA switchover, device restarted (dying gasp) | `jnxCmCfgChange` | Module, power, fan, temperature, BGP, switchover, reload | Yes | A v1 trap of a `jnxChassisTraps` notification arrives as `enterprise.0.specific` and is matched to its notification. |
| Arista EOS | ARISTA-BGP4V2-MIB, ARISTA-ENTITY-SENSOR-MIB `aristaEntSensorAlarm`, and the standard MIBs | BGP neighbor down, plus the standard rules | None | BGP and the standard ones | Partial | `aristaEntSensorAlarm` is named only (no sensor type in the varbinds); no configuration change trap in the MIBs retrieved. |
| Fortinet FortiOS | FORTINET-CORE-MIB (`fnTrap*`: CPU, memory, log disk, temperature, voltage, power supply, fan, IP change), FORTINET-FORTIGATE-MIB (`fgTrap*`: VPN tunnel, HA switch / state / heartbeat / member, FortiAnalyzer, per-CPU, load balancer, FortiSwitch, AP; `fgFmTrapConfChange`) | Fan (per device), temperature (per device), HA switchover and member down / up | `fgFmTrapConfChange` | Fan, temperature, HA | Partial | `fnTrapPowerSupply` reports a failure or a restore with the same OID and an undocumented message text: named only. Fan and temperature have no OK trap (resolve after 24 h). |
| Palo Alto PAN-OS | PAN-TRAPS: system start / shutdown, auth fail, `panConfigTrap`, HA (state change, preempt, dataplane, path / link monitor, split brain, HA1 / HA2 link), hardware (slot, power supply, fan tray, disk, insufficient power), port link change, legacy routing-engine BGP / OSPF | Module down (slot), power supply, fan, BGP and OSPF neighbor down (legacy routing engine), HA switchover (`panHAStateChangeTrap`), device restarted | `panConfigTrap` of a `commit` that `Succeeded` | Module, power, fan, BGP, OSPF, HA, restart | Partial | PAN-TRAPS names one trap per system log event (more than 600): the others are stored under their OID with their varbinds named. OSPF alerts are per firewall (no neighbor in the varbinds); the Advanced Routing Engine has no traps in the MIB. |
| HPE Aruba AOS-CX | ARUBAWIRED power supply, fan, fan tray, temperature sensor, module, VSF / VSFv2 member and fragment, VSX ISL / keepalive, configuration change | Module down (VSF member `not_present` / `communication_failure` / `in_other_fragment`, cleared by `ready`; module removed / inserted), HA (VSX ISL and keepalive) | `arubaWiredConfigurationChangeNotification` | Module, HA | Partial | Power supply, fan, fan tray, temperature and module state are free text the MIB does not enumerate: named and stored, no rule. |
| HPE Aruba AOS-Switch | HP-ICF-CHASSIS `hpicfSensorTrap`, `hpicfPowerSupplyStatusTrap`; HP-ICF-BASIC `hpicfSelfTestTrap`; HP-ICF-FAULT-FINDER-MIB | Power supply (faulted / removed, cleared by ok) | None | Power supply | Partial | `hpicfSensorTrap` names no sensor type (fan or temperature): named only. No configuration change trap (CONFIG-MIB could not be compiled from the retrieved text). |
| Aruba Instant On | The standard MIBs only | The standard rules | None | Standard | Partial | Gap: no Instant On MIB was found; only standard traps are named. |
| Netgear | NETGEAR-SWITCHING-MIB (link failure, fan, power supply, failed login, lockout, STP), NETGEAR-BOXSERVICES-PRIVATE-MIB (fan, power supply, temperature, thermal shutdown) | Fan, power supply, temperature | None | Fan, power, temperature | Partial | `powerSupplyStatusChangeTrap` and `linkFailureTrap` carry no varbinds: named only. NETGEAR-SMART-SWITCHING-MIB (smart switches, other OIDs) is not named. |
| OPNsense | NET-SNMP-AGENT-MIB `nsNotifyStart` / `Shutdown` / `Restart`, UCD-SNMP-MIB `ucdStart` / `ucdShutdown`, and the standard MIBs | Device or agent restarted, plus the standard rules | None | Restart | Partial | The OPNsense re-collect trigger reacts to syslog only. |
| APC UPS | PowerNet-MIB (its own handler, [apc-ups.md](apc-ups.md#snmp-traps)) | The UPS alerts, under the poll's keys | Not applicable | Yes | Yes | PowerNet-MIB traps are not part of the trap registry or the trap rules; the card's standard traps (`coldStart` ...) are. |
| Synology NAS | None | None | Not applicable | Not applicable | Not applicable | DSM sends no traps (Synology's MIB guide). The poll is the only source. |
| Cato, AWS, Azure, GCP, Cisco Meraki, Cisco FMC, Panorama, Appgate (API-collected) | Not applicable | Not applicable | Not applicable | Not applicable | No | API-polled platforms send no traps to Plexus. |

#### Trap event rule packs

The trap side of the event rule packs (`docs/snmp-traps.md#built-in-rules`).

| Vendor / platform | Traps with a rule | Status | Gaps |
|---|---|---|---|
| Every platform (standard MIBs) | BRIDGE-MIB `newRoot` (root change) and `topologyChange` (5 in 10 min), per device; POWER-ETHERNET-MIB `pethPsePortOnOffNotification` (PoE fault / delivering power); ISIS-MIB `isisAdjacencyChange` (down / failed, cleared by up) | Yes | BRIDGE-MIB names no VLAN; a PoE port is named by its PSE group and port index. |
| Cisco IOS / IOS XE / NX-OS | CISCO-ERR-DISABLE-MIB (err-disabled port), CISCO-PORT-SECURITY-MIB (violation), CISCO-MAC-NOTIFICATION-MIB `cmnMacMoveNotification` (3 in 10 min per VLAN), CISCO-HSRP-MIB `cHsrpStateChange`, CISCO-EIGRP-MIB `cEigrpNbrDownEvent`, CISCO-IETF-ISIS-MIB `ciiAdjacencyChange`, CISCO-IPSEC-FLOW-MONITOR-MIB `cikeTunnelStop` / `Start`, CISCO-RTTMON-MIB `rttMonNotification` (timeout, connection loss, verify error) | Partial | EIGRP has no up trap (24 h auto-resolve); IPsec SA traps are not used (one per rekey); no trap rule for optics, AAA, NTP, license, certificate or crash (syslog only). |
| Fortinet FortiOS | `fgTrapVpnTunDown` / `fgTrapVpnTunUp` (IPsec tunnel) | Partial | Layer 2 and the other events have no FortiGate trap with a rule. |
| Netgear | `stpInstanceNewRootTrap`, `stpInstanceTopologyChangeTrap` (per MST instance) | Partial | Other layer 2 traps are not named. |
| Juniper Junos, Arista EOS, HPE Aruba, Palo Alto PAN-OS | The standard MIB traps above | Partial | Their vendor MIBs were not searched for layer 2, IS-IS, VPN or PoE notifications. |

### Security events (IDS / IPS)

The intrusion detection or prevention alerts a device or cloud service
reports, kept as security events in one vendor-neutral store
(`security_events`, migration 0126: source, optional inventory host, kind,
signature, severity, action, flow; retention with the monitoring retention,
at most 50,000 per source) and alerted server-side: one alert per source and
signature for critical and warning events, counted on repeat while open,
resolved after an hour without a new event, covered by the mutes of the
source's device (`netcontrol/routes/security_events.py`). Listed under
Monitoring > Events > Security (IDS) (`GET /api/monitoring/security-events`).

| Vendor / source | Security event feed | Status | Notes |
|---|---|---|---|
| OPNsense | Suricata alerts over the API (`ids/service/status`, `POST ids/service/query_alerts`, `ids/settings/get_rule_info/<sid>`; privilege "Services: Intrusion Detection"): every collection and, for an inventory host, every monitoring poll; a forwarded Suricata syslog alert reads them within seconds | Yes | `docs/opnsense-topology.md#ids-alerts`. Only the alerts newer than the newest stored, at most 5 pages of 200 a read. Severity from the rule's classtype and Suricata's default `classification.config` (the alert search drops the logged severity): priority 1 critical, 2 warning, 3+ info (stored only). The alert says whether the traffic was blocked (IPS) or only detected. Gaps: rotated alert logs and bursts past one read's limit are not read; a custom classification file is not honoured; answer shapes checked against the OPNsense source, not a live firewall. |
| Cisco FTD (via FMC), Cisco ASA | None | No | Gap. Candidates: the intrusion events of FMC (eStreamer) or the FTD's intrusion event syslog. |
| Palo Alto (Panorama, PAN-OS) | None | No | Gap. Candidates: threat logs over the PAN-OS XML API (`type=log&log-type=threat`) or syslog. |
| Fortinet FortiOS | None | No | Gap. Candidates: IPS / UTM logs over syslog or the FortiOS REST log API. |
| Cisco Meraki | None | No | Gap. Candidates: the security events of MX appliances (`organizations/{id}/appliance/security/events`). |
| Cato Networks | IPS events (sub-type `IPS`) of the events feed, read by the same poll as the Cato alert feed (every 60 s) | Yes | `docs/cato-alerts.md#ips-events`. Stored per site with the site's inventory host (Socket serial) and its own mute (a site mute covers its IPS events, not the whole account). Severity from `risk_level` (High critical, Medium warning, Low info), else the rule's `severity`; blocked when `action` is block / prevent / drop / deny / reject; the signature is `signature_id` (a non-numeric id is grouped by a stable number derived from it). An account's sites with no inventory host share one notification per signature while it stays active. Can be turned off (`security_events` setting). Not checked against a live account: the `action` and `risk_level` values. |
| AWS | None | No | Gap. Candidates: GuardDuty and Network Firewall alert logs; AWS Inspector / Security Hub findings are the software item below. |
| Azure | None | No | Gap. Candidates: Azure Firewall IDPS logs and Defender for Cloud alerts. |
| GCP, Appgate SDP, Juniper, Arista | None | No | Gap: no IDS / IPS alert source read. |

## Known gaps, priority order

1. Latency / jitter / loss for more topology entities: OPNsense gateways,
   Meraki uplinks (no jitter: Meraki reports none), Meraki AutoVPN tunnels,
   Cisco Catalyst SD-WAN directional tunnels and Cato Socket WAN links
   report measurements today. Still open: Cato
   IPsec site tunnels (`accountMetrics` traffic is stored; whether Cato
   reports an RTT for them is not known), the second Socket of a Cato HA
   pair (Cato aggregates the pair), Meraki third-party IPsec tunnels (no
   statistics in the API), FMC and Panorama (SD-WAN path metrics have no
   confirmed API read). Cisco ACI collects connection states but no latency,
   jitter or loss. Not exposed by the vendor, so documented gaps with
   synthetic probes (`docs/service-monitoring.md`) as the alternative: AWS
   VPN and Direct Connect, Azure gateway connections and ExpressRoute,
   GCP HA VPN and Interconnect, Appgate. Tunnel traffic still missing for
   FMC, Panorama, Appgate, GCP, AWS transit gateway attachments and Direct
   Connect virtual interfaces (see Tunnel traffic above).
2. Cloud security findings: AWS Inspector / Security Hub and Azure Defender
   for Cloud mapped onto the advisory and alert model.
3. Cato Socket release-note import as a `cato-socket` advisory source.
4. NVD CPE matching: finding the CVEs that affect a tracked version from
   NVD's CPE configurations (for platforms with no version-matched advisory
   source, such as the APC card firmware). Enrichment by CVE id is done:
   every advisory with CVE ids gets its CVSS score, a severity from it and
   the CISA KEV known-exploited flag (`software_cve`).
5. Public endpoints that are not instances (AWS RDS and load balancers,
   now collected with their security groups, Azure load balancers,
   application gateways and firewall DNAT rules, now collected too, GCP
   load balancers and Private Service Connect endpoints, now collected as
   well) as path trace destinations
   and egress check targets, so a Cato egress address is checked against
   their security groups too.
6. Vendor alert feeds: Meraki, Cato (events feed), Cisco ACI (APIC faults), Cisco Catalyst SD-WAN (Manager alarms), AWS (CloudWatch alarms,
   AWS Health, EC2 status) and Azure (Azure Monitor alerts, Resource
   Health) are ingested between collections. Remaining: signals AWS only
   sends through EventBridge (VPN tunnel state, Direct Connect),
   CloudWatch log alarms, the sovereign clouds (AWS GovCloud and China,
   Azure Government and China), GCP, and the other vendors, which are seen
   at their next collection. The Meraki feed still keeps its own table
   beside the vendor-neutral `vendor_alerts` store.
7. The Cato Shared Hosts check for AWS and GCP hosts (route to the system
   range, the vSocket's source/destination check or IP forwarding, the
   security groups or firewall rules for the tunnel); Azure only today.
8. Security events (IDS / IPS alerts) from the other vendors into the
   `security_events` store (OPNsense Suricata and Cato IPS events today):
   Cisco FTD intrusion events first, then AWS (GuardDuty, Network
   Firewall) and Azure (Firewall IDPS, Defender for Cloud alerts).
9. Checks against live accounts: the Meraki uplink history and AutoVPN
   statistics, the Cato link metrics (traffic and IPsec tunnel matching
   too) and events feed, the AWS and Azure alert feeds and the AWS
   CloudWatch and Azure Monitor tunnel traffic were built
   from the vendors' API references and sample answers; each page lists
   what was not checked against a live organization, account or
   subscription. The [BIG-IP limits](f5-big-ip.md#limits) list the unverified
    role, release, collection and forwarding assumptions for physical and virtual appliances.
   [Cisco Catalyst SD-WAN](cisco-sdwan.md#what-has-not-been-verified) uses
   invented Manager responses. Account rights, readings, alarms, forwarding
   decisions and model mappings have not been verified on a live fabric.
   [Cisco ACI](cisco-aci.md#what-has-not-been-verified) also uses invented
   responses. No live qualification of APIC access, collection, faults,
   audit attribution, path decisions or advisory responses.
10. Polled routing and optics gaps: OSPFv3 neighbors, Cisco IPsec
    tunnels on NX-OS and IOS XR (no crypto MIB) and an on-demand crypto
    map tunnel that fails after its traffic had stopped (reads as idle), optics on FortiOS, AOS-CX and Netgear (no light-level table
    in the MIBs retrieved), Juniper multi-lane optic alarms
    (`jnxDomCurrentLaneTable`), and the PoE port of an interface (not in
    POWER-ETHERNET-MIB).
11. Event rule packs beyond Cisco: layer 2, routing / tunnel neighbor and
    device health syslog rules for NX-OS (beyond EIGRP, IS-IS and service
    crashes), IOS XR, ASA / FTD, Juniper, Arista, HPE Aruba, FortiOS and
    PAN-OS, which need each vendor's system log reference; the matching
    vendor trap MIBs (Juniper, Arista, HPE Aruba, PAN-OS). See the Known
    gaps of `docs/syslog-rules.md` and `docs/snmp-traps.md`.
12. Down root cause beyond inventory hosts: manual "depends on" parents
    (host and group), the vendor hierarchies of the collected entities,
    the inventory host matched to an entity and the correlation of the
    neighbor alerts are done. Remaining: cloud resources behind a VPN /
    Direct Connect / ExpressRoute connection (no relation in the cloud
    snapshots), the OPNsense gateway a tunnel uses, FMC / Panorama devices
    behind their manager, an inventory host depending on a collected
    entity, and classifying collected entities between their collections
    (see Host down and unreachable hosts above).
13. Layer 2 beyond the standard tables: MSTP instances other than the
    CIST (IEEE8021-MSTP-MIB), per-VLAN trees on NX-OS, Arista Rapid-PVST
    and Juniper VSTP, the PVST+ VLANs beyond the cap, the poll checking the
    topology scan's intended-root policies, LACP on ASA / FTD and PAN-OS,
    FortiSwitch (no device type), and Meraki switch STP / port-channel
    state (the API's settings only are stored). Nothing was checked
    against a live device.
14. Certificates beyond the TLS handshake to an inventory host's
    management address: VPN PKI (IKE) and RADIUS (EAP) certificates, cloud
    certificate stores (AWS Certificate Manager, Azure Key Vault) and FMC /
    FDM internal certificates are manual entries only; a device speaking
    only TLS 1.0 or ciphers the server's OpenSSL refuses has no
    certificate read.
15. Wireless beyond AP state, clients and channel utilization: rogue AP
    detection, interference alerts (Meraki non-Wi-Fi utilization is read,
    not alerted), an AP map overlay on the topology, Aruba Instant and
    Aruba Central, other wireless vendors (Mist, FortiAP), Ruckus
    ZoneDirector, channel utilization of Ruckus and UniFi radios, Meraki
    connection failure statistics, AP software versions in the version
    tracker, and a check against a live controller (the 9800's AIRESPACE
    table support above all). See Wireless access points above.
16. QoS class statistics beyond Cisco IOS / IOS XE: Juniper
    (`jnxCosQstatTable` with the forwarding class names), NX-OS and IOS XR
    (once their support of the class-based QoS tables is confirmed),
    Arista and the other vendors; control plane (CoPP) policies; DSCP
    marking validation (traffic arriving with the marking its class
    expects); per-class user alert rules (built-in thresholds only, plus
    the whole-host `qos_drop_pct_max` and `qos_priority_drop_bps` rule
    metrics); and a check against a live device. See QoS class statistics
    above.
17. DHCP pool usage for Fortinet and Juniper DHCP servers, Meraki switch
    DHCP servers and DHCP lease churn (see DHCP pool utilization above).
    Cato pool usage is derived from the hosts a collection reads, not a
    Cato counter.
18. Route table history beyond the SSH captures of inventory hosts: a
    PAN-OS route parser, SNMP `inetCidrRouteTable` for hosts with no SSH
    read, IPv6 tables on the Cisco family, AS paths (hijack and AS-path
    anomaly detection), and the route tables of API sources (AWS and Azure
    route tables first, then Meraki, Cato and GCP) with alerts not keyed to
    an inventory host. See Route tables above.
