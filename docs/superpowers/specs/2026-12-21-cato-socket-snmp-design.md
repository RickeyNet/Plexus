# Cato Socket SNMP polling

Status: design (calls made by the assistant under the "fewer questions, just
build" rule; not yet reviewed by the owner).

## Scope

Poll Cato Sockets, vSockets and App Connectors over SNMP, as inventory hosts
of device type `cato_socket`, to give them CPU, memory, interface traffic and
a few Cato-specific health values. The Cato API source (`accountSnapshot`)
stays the source of sites, WAN links and tunnels; SNMP adds the box's own
numbers.

What Cato's "Configuring SNMP monitoring for Sockets and App Connectors"
article states (fetched 2026-12-21):

- SNMPv3 only, security level `authPriv`, SHA-256 authentication, AES-128
  privacy. The profile's level and protocols cannot be changed. Auth and
  privacy passwords are at least eight characters.
- Read-only: GET, GETNEXT, GETBULK and walks. No SET.
- No traps and no informs: the monitoring platform must poll.
- UDP/161, allowed along the whole path. Socket version v28.0.25303 or later
  (only such Sockets can be selected under Network > SNMP > SNMP Enabled
  Sites).
- Poll each Socket on **its own LAN IP**, never the WAN IP or another
  Socket's LAN IP (a cross-site Socket is reached through the Cato Cloud).
- In an HA site both Sockets answer as separate appliances. Each is polled on
  its own management IP (Primary and Secondary Management IP, Socket page,
  High Availability Configurations) and is its own monitored host.
- Counters can reset after a reboot, upgrade or HA failover.
- MIB areas offered: System, Interfaces, IPv4 Addresses, Host Resources,
  IF-MIB Extensions, Cato Private MIB.

**Not fetched.** The page "SNMP MIB files and supported OIDs"
(`https://knowledge.catonetworks.com/v1/docs/snmp-mib-files-and-supported-oids`)
first returned HTTP 404; on 2026-12-21 a recheck (with and without `/v1`)
redirects to a Cato sign-in page (HTTP 200), so the content needs a signed-in
Cato account, not a retry. So the list of which
OIDs Cato supports, the Cato private enterprise number and the private MIB's
object names are **unconfirmed**. Every row marked *unconfirmed* below is a
placeholder to settle by reading that page, or by walking a real Socket once;
none is to be coded from this file. The standard MIB OIDs (RFC 1213, 2790,
2863) are fixed by their RFCs; whether Cato's agent answers each of them is
also unconfirmed until that page is read.

Out of scope: traps (Cato sends none), SET, changing the SNMP profile in the
Cato Management Application, a "cross-source SNMP discovery" of Sockets.

## OIDs

Which Plexus code reads each one.

| OID | Object | Read by | Status |
|---|---|---|---|
| `1.3.6.1.2.1.1.1` | sysDescr | the poll's identity read; reads the model/version text | standard; Cato answer unconfirmed |
| `1.3.6.1.2.1.1.3` | sysUpTime | `uptime_oid` of the profile, `routes/metrics_engine.py` | standard; Cato answer unconfirmed |
| `1.3.6.1.2.1.25.3.3.1.2` | hrProcessorLoad | `netcontrol/cpu_memory.py` `read_cpu` (`HR_PROCESSOR_LOAD`), the profile's `cpu_oid` | standard; "Host Resources" is a listed MIB area |
| `1.3.6.1.2.1.25.2.3.1.2` / `.4` / `.5` / `.6` | hrStorageType, Units, Size, Used | `cpu_memory.read_memory` (`HR_STORAGE_*`; RAM row `1.3.6.1.2.1.25.2.1.2`), the profile's `mem_used_oid` / `mem_total_oid` | standard; "Host Resources" is a listed MIB area |
| `1.3.6.1.2.1.2.2.1.*` | ifTable (descr, oper status, in/out octets, errors, discards) | the generic interface poll in `routes/monitoring.py` | standard; "Interfaces" is a listed area |
| `1.3.6.1.2.1.31.1.1.1.6` / `.10` | ifHCInOctets / ifHCOutOctets | the same poll (`if_hc_in_oid`), deltas by `metrics_engine._counter_delta` with `bits=64` | "IF-MIB Extensions" is a listed area; exact columns unconfirmed |
| `1.3.6.1.2.1.4.20` | ipAddrTable | address-to-interface binding of the generic poll | "IPv4 Addresses" is a listed area |
| Cato private subtree under `1.3.6.1.4.1.<enterprise>` | Cato private MIB | the new reader below | **unconfirmed**: enterprise number, object names, types and units unknown |

Private fields worth keeping (all unconfirmed until the OID page is read):
the Socket's software version, serial number, HA role and state, the
tunnel-to-Cato-Cloud state, and per-WAN-link state and counters. Each is kept
only if the page lists it with a stable OID; anything the API source already
collects better (site, link names) is not read twice.

Credentials: SNMPv3 `authPriv` with `sha256` and `aes128`. `routes/snmp.py`
already offers these protocols (`DEFAULT_SNMP_PRIV_PROTOCOL = "aes128"`, the
`usmHMAC192SHA256AuthProtocol` map entry). To check against a real Socket:
that constant is the RFC 7860 SHA-256 with a 192-bit digest; confirm Cato's
"SHA-256" is that variant.

## Device type and profile

- A new device type `cato_socket`, like `apc_ups` and `synology_dsm`
  (`netcontrol/drivers/apc.py`, `drivers/synology.py`): monitored by SNMP,
  never by SSH, so it joins `NOT_READ` in `netcontrol/health_checks.py` and
  gets a driver stub that offers no commands.
- `device_categories.DEVICE_TYPE_CATEGORIES["cato_socket"] = "firewall"`: a
  Socket is drawn as a security gateway (a router would also be defensible;
  the choice only picks the icon and map tier).
- A `metrics_engine` profile `cato_socket`: `cpu_oid` hrProcessorLoad,
  `cpu_walk` 1, `mem_used_oid` / `mem_total_oid` hrStorageUsed / hrStorageSize,
  `uptime_oid` sysUpTime, copied from the `arista_eos` entry's
  HOST-RESOURCES shape. No new CPU or memory code; `cpu_memory.read_cpu` and
  `read_memory` already pick the RAM row.
- SNMP discovery (`routes/snmp.py` type detection) recognises a Socket from
  its sysDescr only once that text is known; until then the type is set when
  the host is created from a source device (Inventory linking).

## Private MIB reader

`netcontrol/integrations/cato/snmp.py`, modelled on
`netcontrol/integrations/apc/snmp.py` and wired like `synology_snmp`:

- `STATUS_KIND = "cato_socket"`, `RESULT_KEY`, the OID table as a documented
  dict (the module docstring lists each OID with type and unit, as the APC
  one does, and only OIDs confirmed from Cato's page or a live walk).
- `parse_socket_status(values, sys_descr) -> dict`: pure, tolerant of missing
  values (an old Socket answers fewer objects); `read_socket_status(get,
  walk)`: GET the scalars in requests of a few OIDs, return `{}` when the
  first GET gets no answer, as `read_ups_status` does.
- `socket_metric_samples`, `metric_value`, `alert_checks`, `cleared_alerts`,
  `alert_dedup_key`, `host_identity`: the same six functions the poll expects
  of a vendor module (`_VENDOR_STATES`, the alert tuple at
  `routes/monitoring.py` ~1096, the metric lookup ~1129). `host_identity`
  returns (model, software version, serial) so the host shows them.
- The poll stores the result with `db.set_host_vendor_status(host_id,
  "cato_socket", status)`, shown on the device page like the UPS state.
- Alerts: only on values the page defines as a state (for example a Cloud
  tunnel not connected); thresholds come with the confirmed object list. None
  is raised on an unconfirmed field.
- TODO: `netcontrol/integrations/cato/snmp.py` is written and wired into the poll
  but its OID tables (`SCALAR_OIDS`, `WAN_LINK_ENTRY_OID`, `WAN_LINK_COLUMNS`) are
  empty, because no private OID is confirmed. Fill them from Cato's OID page or
  a live walk; then add `socket_metric_samples`, `metric_value`, `alert_checks`,
  `cleared_alerts`, `alert_dedup_key` and the alert/metric lookups.
- Tests: parse fixtures with invented values, a reader test with fake
  `get` / `walk`, and the "no answer returns `{}`" case.

## Inventory linking

A Socket becomes an inventory host of type `cato_socket` in one of two ways,
the existing ones, with no new matching code:

1. **Added by hand or by the Sources "import devices" flow**, with its LAN IP
   (an HA member: its own management IP) as `ip_address`, the SNMPv3 profile
   and device type `cato_socket`.
2. **Matched to the Cato source device.** The Cato collection links a Socket
   node to an existing host: `normalize.py` calls
   `InventoryIndex.match(serial=..., ips=[device.internalIP])` and stores the
   result as the node's `inventory` reference (`_inventory_ref`). The serial
   from the Cato `accountSnapshot` Socket and the serial the SNMP poll
   writes back (`update_host_serial`, via `host_identity`) make the match
   exact once the first poll ran; before that, the LAN IP matches. A Socket's
   WAN IP is never an inventory address.

Each HA member is its own host and its own node: the primary matches on the
primary's serial, the secondary on the secondary's.

**No double availability.** Today an entity matched to an inventory host is
"behind" that host while the host is reported down
(`docs/vendor-monitoring-coverage.md`, "Inventory host <-> collected
entity"), and the `host_down` message counts them; the Cato Socket is
therefore not alerted twice as a down device, once by the topology
availability tracker and once by the host. The rule for this change:

- SNMP polling adds **metrics and vendor status only**. The Socket's up/down
  state keeps coming from one place per path: the host's reachability for the
  inventory host (SNMP, then ping), and the Cato `connectivity` status for
  the source entity. Because the entity is already behind its host, a Socket
  whose host is down raises one `host_down`, not two alerts.
- The Cato Cloud-connected state read from the private MIB (if confirmed) is
  shown on the device page but raises no availability alert of its own: the
  API's Socket status already feeds the tracker.
- SLA targets for the Socket keep being keyed to the tracker entity or to the
  host, never both; the coverage table notes the host is the polled one.

## Counter resets

Cato says counters reset on reboot, upgrade or HA failover. The interface
poll already treats a drop of a 64-bit counter as a reset and discards the
interval (`metrics_engine._counter_delta`, `bits=64`), so no traffic spike
appears; this design adds no second handling. Two rules for the new reader:

- Cumulative private counters (if any are confirmed) are stored as raw values
  and rated only through `_counter_delta`, never subtracted directly.
- A `sysUpTime` smaller than the last sample marks the poll as after a
  restart; a reset interval is skipped, not charted as zero. HA failover
  resets the standby's counters, which are polled on its own host, so each
  member's history is independent.

## Docs

- `docs/vendor-monitoring-coverage.md`: Cato rows (SNMP health, interfaces,
  CPU and memory, software version, availability notes) change from "API
  only" to "API plus SNMP on Sockets"; the "not inventory hosts" rows for
  hardware lifecycle and components are re-read for Sockets.
- `docs/cato-topology.md`: a section "Polling Sockets over SNMP": enable SNMP
  in the Cato Management Application, the three requirements above, the
  LAN-IP and HA management-IP rule, no traps.
- `docs/monitoring.md`: the `cato_socket` device type in the list of types.
- `CHANGELOG.md`: one Unreleased entry for the feature, in user terms.
- Rebuild the agent index (`python tools/verify.py --strict`).
- Open item: read "SNMP MIB files and supported OIDs" (a signed-in Cato
  account is needed; the public URL redirects to a sign-in page) or walk a real
  Socket once, and
  fill the *unconfirmed* rows before the reader is coded.
