# Design checks: how several devices should fit together

Status: proposed, partly built. Built: the three tables, the settings of
every kind, selections, and the API that creates, reads, changes, copies,
switches off and deletes checks, shows the devices a selection covers, and
grants, changes and ends exceptions; and running by hand the kinds that
compare the two ends of a link, the kinds that say what routing should
look like, the kinds that say what redundancy should look like and the kinds
that say which traffic must pass and which must never pass, with their
results (see "Built so far", "Routing", "Redundancy" and "Traffic"); the
schedule with its claim, the history of results, the alert of a failed
check (see "The alert" under "Built so far"), and the checks suggested from
the network as it is read now (see "Suggestions").
Not built: the confirmation round, and the evaluation
of `link_subnet`, `gateway_group` and `same_value`. The decisions
below were made by the assistant from the code as it stands and have not
been reviewed by the owner. "Today" marks what the code does now;
everything else is proposed.

## Built so far

`netcontrol/design_checks.py`, `netcontrol/design_links.py` (pure: the
links, the readings and the comparison of two link ends),
`netcontrol/design_routing.py` (pure: the routing kinds, see "Routing"),
`netcontrol/design_redundancy.py` (pure: the redundancy kinds, see
"Redundancy"), `netcontrol/design_traffic.py` (pure: the traffic kinds, see
"Traffic"),
`netcontrol/design_suggestions.py` (pure: what is suggested, see
"Suggestions"), `netcontrol/routes/design_checks.py`,
`netcontrol/routes/design_suggestions.py`, `routes/db/design_checks.py`,
migrations 0273, 0274, 0282, 0283, 0284 and 0285. Where the build settles something this document
left open:

- **Link ends are compared by a run by hand.** `POST .../{id}/run`
  evaluates `link_speed_duplex`, `link_mtu`, `link_vlans`,
  `link_native_vlan`, `link_port_channel` and `link_ospf` on the stored
  data and replaces the check's results in one transaction; `GET
  .../{id}/results` reads them. Every result holds both ends: device, port,
  value, when it was read and, for an end not read, why. The routing, the
  redundancy and the traffic kinds run the same way ("Routing",
  "Redundancy", "Traffic"). Any other kind answers 409 to a run.
- **`link_native_vlan`** is a twelfth kind, apart from `link_vlans`, so
  that a platform whose native VLAN is not read still has its allowed
  VLANs compared. It compares two trunks; a link with an access port on
  either end is left out.
- **`link_ospf` also compares the neighbor**: each end must list the other
  (by the address of the other end's interface, where it is read) on the
  port of the link, in the state FULL or 2WAY.
- **MTU and native VLAN are collected** (migration 0274: `mtu` and
  `native_vlan` in `interface_inventory`, 0 for not read). The device
  collection reads the MTU on Cisco IOS, IOS-XE and NX-OS and Arista EOS
  (one more command, `show interfaces` or `show interface`) and Aruba
  AOS-CX, and a trunk's native VLAN on Cisco IOS, IOS-XE and NX-OS and
  Aruba AOS-CX. The SNMP collector reads neither, and no other platform is
  read: their links are *not read* for these two kinds.
- **A port with two stored rows** (one by SNMP, one by SSH, spelled
  differently) gives each value from the newest row that holds it.
- **Left for the next steps:** a run stores no *to be confirmed* mark, so
  the confirmation round is still to come: a failure alerts at the run
  that finds it; a subject that passed or was never read and is no longer
  reported loses its result at the next run (one that differed is kept,
  see "The alert"); with
  **Also require the VLAN to be defined**, the age of the VLAN table is
  not judged. The network audit report still has its own comparison of
  speed, duplex and trunk VLANs (`netcontrol/routes/audit.py`): moving it
  onto `netcontrol/design_links.py` is not done.
- **The schedule.** `design_check_loop` looks every minute, while
  monitoring is on, for the checks whose `interval_minutes` have passed
  since `last_run_at`, and evaluates them one after the other on the stored
  data. A run opens no session to a device: it adds no load to one, so the
  limits of the collections are the only ones that apply, and a reading is
  used as long as it is not older than **Oldest reading accepted**. A
  device that stopped answering its collection has a reading that grows
  old: its subjects become *not read*.
- **One evaluation of a check at a time.** An evaluation, scheduled or by
  hand, first takes the check's claim (`run_claim`, `run_claimed_at`,
  migration 0283) in one statement with the due test, and renews it every
  minute while it goes on. Two servers on one database therefore run a
  check once per interval and never together; **Run now** during a run
  answers the stored results with `running` and a warning. A claim not
  renewed for 5 minutes (its server stopped) is anyone's to take. Only
  stored results move `last_run_at`, so a server that stops partway leaves
  the check due and no half result. An evaluation that fails stores
  nothing, gives the claim up and is tried again by that server after 15
  minutes. A scheduled check whose selection names something deleted
  keeps its results and is looked at again after its interval.
- **The history.** `design_check_history` (migration 0283) holds one row
  per stretch of time a subject held one result with one difference,
  written in the transaction that stores the results; `GET
  .../{id}/history` lists them, the newest first, for one device with
  `host_id`. A result also holds `differing_since`: since when its subject
  differs (*fail* or *excepted*). It is kept while the subject is *not
  read* and cleared by a pass, so an outage of a collection does not move
  the time a device began to differ; the history answer lists that time
  per device (`devices`). A limited user gets only the rows and devices
  of subjects whose devices are all theirs to read. Switching a check off
  or changing what it asks ends its open stretches; the rows stay. Ended
  stretches are deleted by the monitoring retention pass once they ended
  longer ago than `retention_days` (default 30); the stretch a subject is
  in now is kept, and the history goes with its check.
- **The alert.** A check has **one** alert, not one per subject as first
  proposed: metric `design_check_<id>`, dedup key `design_check:<id>`,
  subject kind `design_check`, no inventory host, the check's severity. Its
  text names the check and the devices of the subjects that fail ("Design
  check "Core trunks" failed on 3 devices: ..."; ten names, the others
  counted). `raise_alerts` decides it from the stored results after **Run
  now** and at every look of the schedule, so a restart between storing and
  alerting is repaired, and the end of a suppression or of a maintenance
  window is caught up with without a run. Nothing about it is kept in
  memory; one open alert per key makes two servers raise one.
  - *Updated:* when the devices change, the open alert's text and count
    follow, with no notice.
  - *Resolved:* when no subject fails any more. With the recovery notice
    when a subject was read and passes; with none when what differed is
    accepted by an exception, is no longer compared (the selection
    changed, the device was deleted) or was forgotten. Switching off,
    changing the question and deleting resolve with none, as before; an
    alert such a change left open is resolved by the next pass.
  - *Suppressions and maintenance windows:* a subject one of whose devices
    is under a suppression of the check's metric (its own, its group's or a
    global one) or in a window that silences alerts is left out of the
    alert and raises none alone. While the alert is open such a subject
    does not resolve it: it still differs.
  - *Acknowledged:* held until the check agrees; not raised again.
  - *An exception* takes effect at the next run, which stores the result
    as *excepted*.
  - *Missing data:* a subject that is *not read* raises nothing, unless the
    check has `alert_not_read` (**Also alert on missing data**, off by
    default; changing it keeps results and exceptions): then its devices
    are named after "Not read:". A result keeps in `last_read` what it was
    when last read; one that failed and is not read now keeps the alert
    open. A subject that differed when last read and that a run no longer
    finds is kept as *not read*, "No longer reported", with `absent_since`,
    while its devices are all in the inventory and the check still covers
    one of them (a traffic check: while they are in the inventory), and
    dropped after 7 days or at the first run after the selection or the
    oldest reading accepted was changed.
- **Routes.** As under "Where it lives", with `GET .../{id}`, `GET .../{id}/devices` (the devices
  covered now) and `POST .../{id}/copy` (a copy, switched off, without
  results or exceptions). An exception is changed and ended at
  `.../{id}/exceptions/{exception id}`.
- **Fields.** `selection` and, for the kinds that have one (`linked_to`,
  `root_in_set`, `routing_neighbors`, `route_path`, `gateway_active`,
  `traffic_allowed`, `traffic_denied`),
  `second_selection` (the devices to be linked to; the devices whose
  spanning tree is read; the devices meant to be standby; the devices that
  hold the networks the traffic goes to). **One end is enough** is `one_end` in `params`.
  **Oldest reading accepted** is `max_age_hours`; the schedule is
  `interval_minutes`.
- **The preview** shows the devices of each selection and warns when there
  is nothing to compare. Subjects and readings are counted once a kind is
  evaluated.
- **`revision`** counts every change of a check, not only a change of what
  is checked, so that the second of two users always gets the 409.
- **A change of the kind or its settings** on a check with exceptions that
  hold answers 409 with their number, and is made when sent again with
  `end_exceptions`. The answer says how many were ended.
- **Switching a check off or on** drops its results and resolves its
  alert; its exceptions stay.
- **A changed selection** makes the check due at once; the run drops the
  subjects no longer covered.
- **A limited user sees an exception** only when a stored result of its
  subject names devices that are all theirs to read.
- **`traffic_allowed` and `traffic_denied`** are two more kinds
  ("Traffic"): they make twenty-two.
- **Every kind can be saved.** `link_subnet`, `gateway_group` and
  `same_value` are not evaluated yet.
- **A single named device** is a selection whose only way to match is a
  search for one whole name (`^name$`).
- **The screen.** Kind **Design checks** on **Configure > Rules**
  (`DesignChecksTab.tsx` with `DesignCheckModal.tsx`,
  `DesignCheckResultsModal.tsx` and `DesignSuggestionsModal.tsx` in
  `netcontrol/static/frontend/src/pages/Monitoring/`; pure parts in
  `designChecks.ts`, hooks in `src/api/designChecks.ts`): the list with the
  counts of each check (`counts` and `evaluated` in the list answer), the
  form with the preview of each selection, the results with every device
  side by side and links to the device page and the map, the history, the
  exceptions (grant and end; the reason and the end date are changed by the
  API only) and the suggestions. The selection's criteria are the dynamic
  group builder (`components/DynamicGroupFilterBuilder.tsx`). An edit sends
  only the fields changed, so a stored selection the form cannot show in
  full is not sent back altered. The user guide is `docs/design-checks.md`.

## Why

A [running state check](../../monitoring.md#running-state-checks) looks at
one device: this router has at least two BGP neighbors up. It cannot say
that the two ends of a link allow the same VLANs, that exactly one of two
gateways is active, or that every access switch has two uplinks. Each device
can pass its own checks while the network is built wrong.

A design check states a relation between several devices and tests it
against what Plexus has already collected from each of them.

## The one rule

**A design check has no expected value for a single device. Its answer is
always about how two or more devices compare.** If the right answer can be
written down for one device alone, it belongs elsewhere (see "Staying apart
from the features beside it").

Three consequences hold everywhere below:

1. **Stored data only.** A design check reads what the collections have
   stored. It opens no session to a device and sends no command. So it needs
   no credential and no `jobs` right, and its answer is as old as its oldest
   reading, which every result shows.
2. **A pass needs every reading.** A subject passes only when every device
   it involves has a reading that is recent enough. A failure may be decided
   from fewer readings only when no value of the missing ones could make it
   pass (see "A missing reading is not a failure").
3. **A design check changes nothing.** No fix commands, no remediation, no
   deployment. It raises an alert and shows the difference.

## Words

| Word | Meaning |
|---|---|
| **Check** | One saved design check: a kind, its settings, a selection of devices, a severity and a schedule. |
| **Subject** | The thing one result is about: a link (two interfaces), a pair or group of devices that share something (a virtual address, a BGP session), a set of devices (every device of a role at a site), or one device together with its neighbors. A check has many subjects. |
| **Reading** | One stored fact about one device, with the time it was last confirmed. |
| **Result** | `pass`, `fail`, `not_read` or `excepted`, per check and subject. |

## The check kinds

Twelve kinds in three families. "Read on" names the platforms that have the
data today; a device of another platform gives *not read*, never *fail*.

### Both ends of a link

A link is a row of `topology_links` whose `target_host_id` is set: both ends
are inventory devices, and the neighbor table (CDP or LLDP) names the
interface on each side. Interface names are compared after the usual
abbreviations (`normalize_interface_name` in `netcontrol/interface_rules.py`).
A link reported from both sides is one subject, not two.

| Kind | Passes when | Example | Data source |
|---|---|---|---|
| `link_speed_duplex` | Both interfaces report the same speed and the same duplex | `dist-01 Te1/0/1` reads 10000 Mb/s full, `access-07 Te1/1/1` reads 1000 Mb/s full: **fail**, "Speed differs: 10000 and 1000 Mb/s" | `interface_inventory.speed_mbps`, `.duplex`, filled by the device collection (`netcontrol/routes/inventory_collection.py`). An empty duplex or a speed of 0 is no reading. |
| `link_vlans` | Both ends are trunks that allow the same VLANs, or both are access ports in the same VLAN. Option **Also require the VLAN to be defined on both devices**. | `dist-01` allows 10,20,30 and `access-07` allows 10,30: **fail**, "VLAN 20 is allowed on dist-01 only" | `interface_inventory.access_vlan`, `.trunk_vlans` (ranges read with `parse_vlan_ranges`); with the option, `vlan_definitions`: a VLAN the link carries must be defined on both devices or on neither. The native VLAN is `link_native_vlan`'s. |
| `link_native_vlan` | Both ends are trunks with the same native VLAN | `dist-01 Te1/0/1` has native VLAN 99, `access-07 Te1/1/1` has 1: **fail**, "Native VLAN differs: 99 and 1" | `interface_inventory.native_vlan`, read by the device collection on Cisco IOS, IOS-XE and NX-OS and Aruba AOS-CX. 0 is no reading. A link with an access port on either end is left out. |
| `link_subnet` | The addresses of the two interfaces are in the same network with the same prefix length and the same VRF name, and are not the same address | `core-01 Gi0/1` has `192.0.2.1/30`, `core-02 Gi0/1` has `192.0.2.2/31`: **fail**, "Prefix length differs: /30 and /31" | `interface_addresses` (`address`, `prefix_length`, `network`, `vrf_name`; see `docs/vrfs-and-vlans.md`). A link with no address on either end is left out, not failed: it is a switched link. An address on one end only is a failure. |
| `link_ospf` | Both interfaces are in OSPF, in the same area; with the option **Same cost both ways**, the costs are equal | `core-01 Gi0/1` is in area 0 at cost 10, `core-02 Gi0/1` in area 0 at cost 100: with the option, **fail**, "Cost differs: 10 and 100" | The `ospf` routing state capture (`routing_state_captures`, parsed by `netcontrol/routing_state.py`): its interfaces with area and cost. Read on Cisco IOS and IOS-XE and Fortinet FortiOS. Timers, network type and authentication are not collected and not compared. A link where neither end runs OSPF is left out. |
| `link_port_channel` | Both interfaces are members of a port channel or neither is, both are bundled, and the two port channels have the same number of bundled members | `dist-01 Po1` has 2 bundled members, `dist-02 Po1` has 2 members of which 1 is bundled: **fail**, "Te1/0/2 on dist-02 is not bundled" | The `port_channel` routing state capture: members and whether each is bundled. Read on Cisco IOS, IOS-XE and NX-OS, Arista EOS, Aruba AOS-CX and Juniper Junos; members without the bundled state on Cisco IOS-XR and Aruba AOS-Switch, where only membership is compared. |
| `link_mtu` | Both interfaces report the same MTU | `core-01 Gi0/1` reads 9000, `core-02 Gi0/1` reads 1500: **fail** | `interface_inventory.mtu`, read by the device collection on Cisco IOS, IOS-XE and NX-OS, Arista EOS and Aruba AOS-CX. 0 is no reading. |

### Devices that share something

The subject is found from the data: devices that name the same virtual
address, or two devices that name each other as BGP peers.

| Kind | Passes when | Example | Data source |
|---|---|---|---|
| `gateway_group` | For each virtual address held by two or more of the chosen devices: exactly one device is active, the others are standby or backup, and, where priorities are read, no two are equal. Option **At least two devices** fails a virtual address only one chosen device holds. | `dist-01` and `dist-02` both read Active for `192.0.2.254`: **fail**, "Two active gateways for 192.0.2.254" | The `gateway` routing state capture: protocol, group, state, virtual address and, where printed, priority and preempt. State and address on Cisco IOS, IOS-XE, NX-OS and IOS-XR, Arista EOS, Juniper Junos, Aruba AOS-CX and AOS-Switch; priority on IOS, IOS-XE and AOS-CX only, so equal priorities are judged only there. |
| `bgp_session` | For each BGP session between two chosen devices: each lists the other, both read Established, and the AS each expects of the other is the other's own AS | `edge-01` lists `192.0.2.10` in AS 64512, Established; `192.0.2.10` is an address of `core-01`, whose own AS is 64513: **fail**, "edge-01 expects AS 64512, core-01 is AS 64513" | The `bgp` routing state capture: `local_as`, and per session the peer, `remote_as`, state and local address. A peer address is tied to a device through `interface_addresses`. Read on Cisco IOS and IOS-XE and Fortinet FortiOS. A peer that is no inventory device is no subject. |

### Every device of a selection

The subject is a set of devices. **Split by** (nothing, site, platform,
model or role) cuts the selection into one set per value, so "the same
version on every access switch of a site" is one check, with one subject a
site.

| Kind | Passes when | Example | Data source |
|---|---|---|---|
| `same_value` | Every device of the set has the same value of one chosen reading (the table below) | Split by site, value **Software version**: at the site Example North, 11 switches read 17.9.4 and `access-07` reads 17.6.5: **fail**, "access-07 differs from the other 11" | See the table of values below |
| `root_in_set` | For each VLAN (or the VLANs named), the spanning tree root that the devices of the set report is one of the chosen devices | Selection: role Distribution. `access-07` reports itself as root of VLAN 20: **fail**, "The root of VLAN 20 is access-07, which is not in the selection" | `stp_port_states.root_bridge_id` and `.is_root_bridge`, read from the devices of the **Read from** selection. A root bridge id that belongs to no inventory device is a failure that says so. |
| `linked_to` | Every device of the selection has links to at least N different devices of a second selection | Selection: role Access; second selection: role Distribution; N = 2. `access-07` has links to `dist-01` only: **fail**, "1 of 2 uplinks to Distribution" | `topology_links` and the two selections. This kind's subject is the device, with its neighbors. |

Values a `same_value` check can compare:

| Value | Data source |
|---|---|
| Software version | `hosts.software_version` |
| Model | `hosts.model` |
| Defined VLANs (as a set) | `vlan_definitions` |
| Spanning tree mode | The `spanning_tree` routing state capture (Cisco IOS and IOS-XE) |
| OSPF areas (as a set) | The `ospf` routing state capture |
| A value taken from the configuration | The newest successful `config_backups` row: a regular expression with one capture group, run on RE2 as compliance patterns are; every match's captured text, as a set. Example: `^ntp server (\S+)` gives each device's set of NTP servers. |

The last row reads configuration, which is compliance's ground. It is here
only because the question differs: compliance asks "does this device name
the server `192.0.2.53`", this asks "do these devices name the same
servers", with no server written in the check. The form says so, and a
check of this value whose selection can only ever hold one device (a single
device picked by name) is refused.

**Which device is the odd one.** A set fails as soon as two of its readings
differ. Which devices are named as differing is decided by the majority:
the value held by more than half of **all** devices of the set, read or
not. With no such value the result names no device: "4 read 17.9.4, 4 read
17.6.5".

### Routing

What routing should look like, judged by `netcontrol/design_routing.py` on
the `ospf` and `bgp` routing state captures (read on Cisco IOS and IOS-XE
and Fortinet FortiOS; every other platform is *not read* with the reason),
the stored route table (`route_snapshots`, every platform whose table the
path trace parses) and `interface_addresses`. A neighbor, a BGP peer or a
next hop is an address: it is tied to a device through the interface
addresses, the addresses the captures themselves name (an OSPF interface,
the local end of a BGP session) and the address a device is managed at; an
OSPF neighbor also through its router ID.

| Kind | Passes when | Example | Subject |
|---|---|---|---|
| `routing_neighbors` | Every device of the selection holds a neighbor of `protocol` (`ospf`: FULL or 2WAY; `bgp`: Established) with every device of the second selection, or with at least `min_neighbors` of them (0, the default: every one) | Selection: role Edge; second selection: role Core. `edge-01` lists `core-02` in state INIT: **fail**, "edge-01 holds no OSPF neighbor with core-02 (core-02 is held in state INIT)" | The device |
| `unique_router_id` | No two devices of the selection use the same router ID of `protocol` | `edge-01` and `fw-01` both print 192.0.2.1: **fail**, "edge-01 and fw-01 both use OSPF router ID 192.0.2.1" | The selection |
| `bgp_session` | As under "Devices that share something": each lists the other, both Established, and the AS each expects is the other's own | "edge-01 expects AS 64999, fw-01 is AS 64500" | The pair of devices |
| `ospf_area` | The OSPF interfaces that two or more chosen devices have in one network are in one area (`0` and `0.0.0.0` are one area) | "On 198.51.100.0/24, edge-01 Gi0/0/0 is in area 0.0.0.0, fw-01 port1 is in area 0.0.0.1" | The network |
| `route_path` | Every device of the selection has a route to exactly `network` (a prefix, or `default`) in its global table whose next hops all belong to devices of the second selection, the preferred path; with `backup_via` (a selection, kept in `params`), its BGP table also holds a valid path through a next hop not in use that belongs to a device of that selection | "edge-01 reaches 203.0.113.0/24 through core-02 (198.51.100.4), which is not a device of the preferred path"; "edge-01 holds no second path to 203.0.113.0/24" | The device |
| `default_route` | Every device of the selection has an IPv4 default route in its global table; with `learned` (`static`, `ospf` or `bgp`), learned that way | "fw-01 has no default route"; "edge-01 learns its default route from Static route, not from BGP" | The device |

Where the build settles something:

- **A reading that is missing never passes**, as for links. A failure is
  decided from part of the readings only when it is certain: two devices
  already read the same router ID whatever a third reads; a session one
  end holds in Idle fails whatever the other end says. A neighbor or next
  hop that can be tied to no device decides nothing while the addresses of
  a device it could be were never collected.
- **A device that could not be read has a result of its own** for
  `bgp_session` and `ospf_area` (*not read*, with the reason), since its
  sessions and networks are not known: no subject is silently absent.
- **A device that does not run the protocol** fails `routing_neighbors`
  ("does not run OSPF") and is left out of `unique_router_id`.
- **The backup path is read from the BGP table only.** A network the BGP
  table does not hold (learned from OSPF or a static route, or a public
  prefix the capture does not keep) is *not read* for its backup; the
  second OSPF path is not worked out here.
- **The age of a route table** is the last read that found it unchanged:
  `route_snapshots.checked_at` (migration 0282), set by every read whose
  text equals the stored one, since a row is written only on a change. A
  row never confirmed is as old as its `captured_at`. A table past the
  capture limit that does not hold the route is *not read*.
- **A device of the preferred path** in the selection is not judged on
  reaching itself. A device in both selections of `routing_neighbors` is
  not its own neighbor.
- **Not judged:** VRFs other than the global table, IPv6 sessions, the age
  of the interface addresses, and OSPF timers or authentication.

### Redundancy

What redundancy should look like, judged by
`netcontrol/design_redundancy.py` on the `gateway` and `pair` routing state
captures, the spanning tree roots (`stp_port_states`), the neighbor tables
(`topology_links`) and the VLAN tables (`vlan_definitions`). An intention is
always said by choosing devices, never by a name or a value in the settings.

| Kind | Passes when | Example | Subject |
|---|---|---|---|
| `gateway_active` | For each virtual address (HSRP, VRRP) the chosen devices hold: a device of the selection (meant to be active) reads Active or Master, and the devices of the second selection (meant to be standby) that hold it read Standby or Backup | "dist-01 is meant to be active for 192.0.2.254 and reads Standby; dist-02 is meant to be standby for 192.0.2.254 and reads Active" | The virtual address |
| `root_in_set` | For each VLAN (or the VLANs named), the root that the devices of the second selection report is a device of the selection: the intended root. One check per root states a different root for different VLANs | "The root of VLAN 20 is access-07, which is not in the selection" | The VLAN |
| `pair_health` | Every device of the selection is one of a pair whose other unit is ready, and every interface the pair watches is up | "fw-01 has no partner: it runs standalone"; "port1 of fw-01b is down" | The device |
| `pair_alike` | Both members of a pair are configured alike. Two chosen devices that hold one virtual address are a pair, compared on `compare`: `gateways` (the virtual addresses each holds), `vlans` (the VLANs defined), `version`, `model`; the default is the first two. A device that reports a pair of its own is judged on its units being in sync | "192.0.2.126 is held by dist-01 only; VLAN 30 is defined on dist-01 only"; "The units of fw-01's pair are not in sync: fw-01b" | The pair |
| `linked_to` | Every device of the selection has links to at least `min_links` different devices of the second selection | "access-07 has links to 1 of the 2 devices needed (dist-01 only)" | The device |

Where the build settles something:

- **Read on.** Gateway groups on the platforms of the `gateway` capture
  (see `gateway_group` above); the pair on Fortinet FortiOS only (the `pair`
  capture), so `pair_health` is *not read* on every other platform;
  spanning tree roots wherever the SNMP spanning tree collection reads
  them.
- **A reading that is missing never passes.** A failure is decided from
  part of the readings only when it is certain: a device meant to be
  standby that reads Active fails whatever an unread device holds. "No
  device meant to be standby holds the address" is a failure only once
  every device of that selection was read; a root that is no device read is
  a failure only once every intended root was read, since an unread one
  could be it.
- **A device that could not be read has a result of its own** (*not
  read*, with the reason) when it is in no other result, for
  `gateway_active`, `root_in_set` and `pair_alike`: the addresses, VLANs or
  pair it is part of are not known.
- **A third device of a gateway group that listens** is accepted as
  standby while another device reads Standby. An address every switch
  answers for (a virtual router with no election) is left out of
  `gateway_active`. A device in both selections is meant to be active.
- **The root of a VLAN is tied to a device** by the device that says of
  itself that it is the root with the same bridge identifier. With **Split
  by**, the devices read are cut by the value and the root must be an
  intended root with the same value.
- **Links are counted from either side** and only when seen within the
  oldest reading accepted. Too few links is a failure only when the
  device's own neighbor table was read within that time; a device with no
  row of its own is *not read*, which is also what a device that reports no
  neighbor at all gives.
- **Not judged:** the age of the VLAN tables, the software version and
  the model; gateway priorities and preempt (they differ by design); pairs
  of switches that share no virtual address (a stack, a multi-chassis
  pair): no collection reads their state.

### Traffic

Which traffic must pass and which must never pass, judged by
`netcontrol/design_traffic.py` with the [path trace](../../path-trace.md)
over the whole map, on the stored route tables, configurations and source
collections. A check adds no finding of its own: every verdict is the
trace's.

| Kind | Passes when | Example | Subject |
|---|---|---|---|
| `traffic_allowed` | The traffic passes from every network of the first side to every network of the second side, and its replies come back | "tcp/443 from 192.0.2.0/25 on edge-01 to 198.51.100.0/24 on core-01 does not pass: fw-01 blocks it (ACL inside_in: Rule 9 (deny ip any any) denies it)" | The pair of networks |
| `traffic_denied` | The traffic never passes from a network of the first side to a network of the second side: a rule blocks it, or no route carries it | "tcp/23 from 192.0.2.128/25 on edge-01 to 198.51.100.0/24 on core-01 passes: edge-01 → fw-01 → core-01; allowed by fw-01 (ACL guest_in)" | The pair of networks |

- **A side** is the networks that the devices of a selection hold on their
  own interfaces: the selection is the first side, the second selection
  the second. So a side is chosen by tag, role, group or any other
  criterion of a selection. `from_zone` and `to_zone` keep the networks on
  an interface of that zone (the zone or nameif of a firewall; on a
  platform without zones, the interface's own name), whatever its case;
  `from_networks` and `to_networks` (at most 50 prefixes each) keep the
  networks inside a prefix typed, and trace a typed prefix itself where it
  is inside a network of a device. Both may be given. Networks behind a
  static route, loopbacks and management interfaces are no network of a
  side.
- **The traffic** is `protocol` (`tcp`, `udp`, `icmp`; empty for any
  traffic) and, for tcp and udp, `port`.
- **One result per pair of networks**, traced from the whole source network
  at its device to the whole destination network at its device. Networks of
  different IP families, or that share an address, are no pair. At most
  2,000 pairs are traced; beyond that the run says it was cut short.
- **A result names the path and the device that decides.** Its summary
  names the devices the request crosses and the device whose rules allow
  it, or the device that blocks it with the rule set and the rule. `path`
  and `reply_path` of a result list each device crossed, with the
  interfaces in and out and what decided there. The source, the
  destination and every inventory device crossed are the devices of the
  subject, each with when it was read.
- **Must never pass is judged on the request alone.** Traffic that arrives
  is a failure even when its replies are blocked. Must pass needs the
  replies as well.
- **Part of the traffic** allowed and part blocked (some addresses of a
  network, some equal-cost paths) fails both kinds: it does not all pass,
  and it does not all stay out.
- **A trace that cannot be decided is *not read*, never a pass**, for both
  kinds: a rule set that was not collected or not read in full, an end the
  trace could not place, replies that were not traced, more equal-cost
  paths than were followed and, for `traffic_denied`, a path that stops at
  a link that is down now (nothing forbids the traffic; for
  `traffic_allowed` that is a failure, since it does not pass now).
- **The age of what a trace rests on.** The route table and the
  configuration backup of every inventory device on the path (the last
  read that found each unchanged) and the collection of every other
  device's source must be within **Oldest reading accepted**. One that is
  older makes the result *not read*, a failure as much as a pass: a
  failure here is never decided from part of the readings. A device with
  neither a route table nor a backup has no age; the trace itself says
  what is not known there.
- **A chosen device with no collected network** has a result of its own
  (*not read*): which networks it holds is not known.
- **A path over a device that is no inventory device** (one known only from
  a source) gives a result that an account limited to some inventory
  groups does not see, since its summary names that device.
- **Not judged:** traffic from a named user, applications and domains,
  networks that only a source or a cloud holds (they can be on the path,
  not an end), and the ports a rule set leaves open when any traffic is
  asked about.

## Choosing devices

A check holds one selection (two for the kinds named under "Fields"). A
selection is one of:

| Selection | Stored as | Follows changes |
|---|---|---|
| Every device | `{"all": true}` | Yes |
| Inventory groups, with or without sub-groups | The dynamic group filter keys `groups`, `include_subgroups` | A device moved into the group is covered at the next run |
| Tags, all or any of them | `tag_ids`, `tag_match` | A tag added to a device covers it at the next run |
| Roles, optionally with sites | `role_id`, `site_id` | As above |
| A saved dynamic group | The id of the `dynamic_groups` row | The group is resolved at every run, so editing it changes what the check covers |

The first four are the filter of a [dynamic group](../../dynamic-groups.md)
written into the check, checked by `validate_filter` and resolved by
`resolve_hosts` (`netcontrol/dynamic_groups.py`); the last is resolved by
`resolve_group`. No second way of matching devices is written. Criteria may
be combined as in a dynamic group (a role **and** a tag). An empty
selection is refused, as an empty dynamic group filter is; "every device"
must be chosen in so many words.

- **A link is covered** when both ends are in the selection; with the
  option **One end is enough**, when either is. The other end must still be
  an inventory device.
- **The run resolves the selection without object scope**: a check is the
  installation's, not its author's. Who may see what is under "Who may".
- **Resolved at every run.** A device that left the selection loses its
  results, and alerts about subjects that no longer exist are resolved with
  no notice, as `prune_running_check_results` does for a running state check
  today.
- **A deleted dynamic group, tag, role, site or inventory group** matches
  no device, so deleting one never widens a check. The check is listed as
  **Selection deleted**, its results are dropped and its alerts resolved,
  and it does not run until someone picks a selection again.
- **Fewer than two devices** in a set, or no subject at all: the result is
  *not read*, "Nothing to compare", never a pass.
- **The form shows the selection as it resolves now**: how many devices,
  how many subjects, and how many of them have the readings the kind needs.
  A selection that resolves to no readable subject is saved with a warning,
  not refused: the devices may come later.

## Results

One row per check and subject holds the newest result. Proposed: alerts
are the history, as for running state checks. Today: a history of results
is kept as well ("Built so far").

| Result | Meaning | Alert |
|---|---|---|
| `pass` | Every reading is there and recent, and the relation holds | Resolves the subject's alert |
| `fail` | The relation does not hold, for certain | Raises one |
| `not_read` | It could not be decided | Raises nothing and resolves nothing |
| `excepted` | It fails, and an exception covers exactly this failure | Raises nothing; an open alert is closed with no notice |

Each result stores the values compared, per device, the time of each
reading, a one-line summary, and since when the subject has this result.

### A missing reading is not a failure

A reading is missing when:

- the device has no row for it (never collected, or collected before the
  data existed);
- the capture's status is `unknown` (the platform has no reader, the device
  refused the command, the answer was not recognised) or it is marked
  `truncated`;
- the value is empty (a duplex of `''`, a speed of 0);
- it is too old: its last confirmation (`checked_at` of a routing state
  capture, `collected_at` elsewhere, `captured_at` or `checked_at` of a
  backup) is older than the check's **Oldest reading accepted** (default 48
  hours, 1 to 720).

The reason is stored with the device it concerns: "dist-02: port channels
are not read on this platform", "access-07: last read 3 days ago".

What a missing reading does:

1. **It never makes a pass.** One missing reading in a subject and the
   subject cannot pass.
2. **It makes a failure only when nothing could save the subject.** Two
   devices already read Active for one virtual address: a third, unread
   device cannot undo that, so the result is *fail*. Two of twelve switches
   read different versions: the set fails, whatever the other ten run. One
   end of a link read and the other not: nothing can be compared, so *not
   read*. "Exactly one active" with one device read Standby and one unread:
   *not read*.
3. **It leaves alerts and exceptions as they are.** A subject that goes
   from *fail* to *not read* keeps its open alert. One that goes from
   *excepted* to *not read* keeps its exception. One that goes from *pass*
   to *not read* raises nothing. An outage of the collection, of a poller
   or of Plexus's own network therefore neither clears a real alert nor
   raises a false one.
4. **A missing subject is not a passing subject.** A link that is no longer
   in the neighbor table, a virtual address no device reports any more, a
   BGP session neither end lists: the subject keeps its last result and its
   alert, shown as *not read*, "No longer reported". After 7 days without
   it, it is forgotten and its alert closed with no notice (the rule the
   single point watch uses for an element that left the list). A device
   deleted from the inventory is the exception: its subjects go with it at
   once.

### Readings taken at different times

The two ends of a link are collected at different moments. A change made to
both ends between the two collections looks like a difference for one
round. So:

- **A new failure is confirmed before it alerts.** The result is *fail* at
  once and is marked **to be confirmed**. The alert is raised when the
  subject still fails after every device it involves has a reading newer
  than the ones the failure was first seen with. A device that is not read
  again keeps the failure unconfirmed; it does not confirm it.
- **A failure decided from readings taken within 10 minutes of each other**
  needs no confirmation.
- **A pass resolves at once**: it already needs every reading to be recent.

This delays a real alert by up to one collection round. The result on
screen is not delayed.

## Exceptions

An exception says: this failure is known and accepted until a date.

- **What it names:** one check, one subject, and **the difference
  accepted**: a stable key of the values that differ ("VLAN 20 on dist-01
  only"). A different or wider difference on the same subject is not
  covered and alerts.
- **A reason and an end date are required.** The end date is at most 365
  days ahead. There is no exception without an end.
- **While it holds**, the result is *excepted*: listed and counted apart,
  with the reason, who granted it and the date. It is never shown as a pass.
- **When it ends**, the next run treats the subject as any other. If it
  still fails, the alert is raised then, with no confirmation round: the
  failure is not new. Exceptions that end within 14 days are marked in the
  list.
- **A pass does not end it.** If the subject is fixed and breaks again the
  same way before the end date, the exception still covers it. The holder
  may end it early.
- **Not read does not end it and does not extend it.**
- **Changing it:** the end date and the reason may be changed; the subject
  and the difference may not (that is a new exception). Every grant, change
  and early end goes to the audit log with the old and new values.
- **Ended exceptions are kept** for 365 days, as the record of who accepted
  what.

An alert suppression (`alert_suppressions`) also has an end date, and still
works on a design check's alert metric. It hides notifications for a device
or group; it does not record that a difference was accepted, and the result
stays *fail*. The form points at exceptions for that.

The network audit report has overrides with an expiry of its own
(`netcontrol/routes/audit.py`). They are per rule and device and are not
reused: an exception here is per subject and difference.

## Suggestions

Built. Plexus proposes checks from what the network shows now, so that a
person starts from the patterns already there instead of an empty form.
`GET /api/monitoring/design-suggestions` works them out anew at every call
from the stored data, with no session to any device and nothing kept
between calls.

- **The sets.** Devices are taken as already sorted into sets: each device
  role and each inventory group (its own devices, without sub-groups) that
  holds a device, at most 40, the largest first. Two sets of the same
  devices are one. A suggestion names a set by the selection that covers it,
  so it follows the set as a check does. No set is invented from names.
- **The majority decides.** A suggestion never holds an expected value for
  one device, and no number is typed: a set is asked for what more than half
  of its devices already do, so the devices that do not are shown at once.

| Family | Suggested when | The check |
|---|---|---|
| Roots | The devices of a set are the spanning tree root of more than half of the VLANs whose root is an inventory device | `root_in_set`: that set as the intended roots, read from every device |
| Pairs | More than half of the devices of a set report a partner; and always, for the pairs the check finds itself | `pair_health` on that set; `pair_alike` on every device |
| Link settings | Always, for each kind that compares two link ends and is evaluated | The kind, on every device |
| Neighbors | More than half of the devices of a set (of two or more) have links to at least N devices of a set, or hold settled OSPF neighbors or BGP sessions with N of them | `linked_to` or `routing_neighbors` with that N, the largest more than half reach |

- **Only what holds somewhere is offered.** Every proposal is evaluated as
  the check it would be, by the evaluation a saved check runs through, with
  48 hours as the oldest reading accepted. One with no subject that passes
  is dropped: nothing shows the network is meant to be so. At most 60 are
  evaluated in one call; more is said (`truncated`), never cut silently.
- **Where the network disagrees with itself.** Each suggestion holds how
  many subjects pass, fail and were not read, a sentence that says so, and
  the first 20 failing subjects with their devices and what differs
  (`differs`; `consistent` is false, and the list counts such suggestions
  as `inconsistent`). A difference is shown, not judged: the person decides
  whether the majority or the odd device is the design.
- **Nothing is active until accepted.** A suggestion is not a check: it is
  not stored, not run on the schedule and raises no alert. `POST .../accept`
  with the keys of one or several suggestions creates their checks in one
  transaction, every one or none, as ordinary checks (switched on, warning,
  every 60 minutes) named after the suggestion; they are changed and deleted
  like any other. A check accepted while subjects differ fails at its first
  run, as it would have if typed by hand.
- **The key.** A suggestion is named by a hash of its kind, settings and
  selections, with the counted number (`min_links`, `min_neighbors`) left
  out. A suggestion whose key a saved check already has, however it was
  made, is not offered.
- **Rejected.** `POST .../reject` records the keys sent in
  `design_check_suggestions`; a rejected suggestion is not offered again,
  also when the counted number changes, until `DELETE .../rejected/{key}`.
  `GET .../rejected` lists them with who rejected each. The rows are few
  and are kept until then.
- **Two users.** The key is the primary key of the decisions, so two users
  accepting one suggestion create one check and the second is answered
  that it was decided meanwhile; the same for one accepting and one
  rejecting. A key that is no longer suggested when it is sent (the network
  changed) is answered as skipped with the reason and creates nothing. The
  decision of an accepted suggestion goes with its check, so deleting the
  check lets the suggestion be offered again.
- **Who may.** Reading needs `monitoring`, accepting and rejecting
  **Modify** on it. A user limited to some inventory groups is refused on
  every route: a suggestion is worked out over every device.
- **Not suggested:** the traffic kinds, paths and default routes (they need
  a network or a zone a person names), `gateway_active` (which device is
  meant to be active is an intention the state does not show), and sets by
  tag, site or platform.

## Staying apart from the features beside it

| Feature | Its question | What a design check never does |
|---|---|---|
| [Compliance](../../compliance.md) | Does this device's configuration follow a rule whose answer is written in the rule? It signs in, grades one device, and can carry fix commands. | Grade one device against a written value; hold a pattern that passes or fails a device alone; carry fix commands; appear on the Compliance page or in its scores. |
| [Intended configuration](../../intended-config.md) | What should this device's configuration be? It renders a template per device, compares it with the backup, and remediates. | Render anything; hold or produce configuration text; open a deployment. A design check reads state where state exists, and configuration only to compare devices with each other. |
| Running state checks | What does one device report now, against a number? They sign in. | Sign in; take an expected value for one device. |
| Spanning tree root policies | Is the root of this VLAN the bridge named for this group? | Name a bridge. `root_in_set` asks whether the root is among devices chosen by role or tag; the policies stay as they are. |
| The network audit report | A report run over the whole estate, with findings to read. Its port hygiene and VLAN consistency rules compare link ends. | Replace it. The audit is a report with no alerts and no selection. The comparison of two link ends is moved into one shared pure function that both call (step 2), so the two cannot disagree; the audit's findings do not change. |
| Single points of failure | Would traffic survive a loss? Worked out by simulation. | Simulate. `linked_to` counts links; it does not say traffic would survive. |
| [Data validation rules](../../validation-rules.md) | Do the records typed into Plexus follow conventions? | Check Plexus's own records. |

Kept apart in the code as well: its own tables, its own pure module, its
own alert metric prefix, its own Kind on the rules page. It imports the
readers of collected data and the dynamic group resolver, and nothing from
`compliance` or `intended_config`.

## Where it lives

- **Screen:** **Configure > Rules**, Kind **Design checks**
  (`?kind=design`), beside **Running state checks**. The list shows each
  check's kind and selection, when it last ran, how many subjects fail,
  pass, were not read or are excepted, and its open alerts. The counts open
  the results, where each row shows the values side by side and their ages.
  **Run now** evaluates the check on the stored data; it collects nothing,
  and says so.
- **Schedule:** every N minutes (default 60, at least 15, 0 for only by
  hand). Evaluating more often than the data is collected gives nothing new.
- **Alerts:** proposed: one per check and subject, metric
  `design_check_<id>`, dedup key `design_check:<id>:<subject key>`, with
  the check's severity. Today: one per check ("The alert"). An
  alert about a link or a pair is attached to the device with the lower id
  and names the others; an alert about a set has the subject kind
  `design_check` and no device, as a single point alert has its own subject
  kind today. Cooldown, acknowledgement and suppression work as for other
  alerts.
- **API:** `GET/POST /api/monitoring/design-checks`,
  `PUT/DELETE /api/monitoring/design-checks/{id}`, `GET .../{id}/results`,
  `POST .../{id}/run`, `POST .../preview` (a selection and kind not yet
  saved), and `GET/POST/PUT/DELETE .../{id}/exceptions`; the suggestions
  are `GET /api/monitoring/design-suggestions`, `POST .../accept`,
  `POST .../reject`, `GET .../rejected` and `DELETE .../rejected/{key}`.
- **Code:** `netcontrol/design_checks.py` (pure: subjects, comparison,
  verdict), `netcontrol/routes/design_checks.py` (API, loop),
  `routes/db/design_checks.py`.
- **Tables:** `design_checks` (as `running_checks`, with `kind`,
  `params_json`, `selection_json`, `revision`), `design_check_results`
  (check, subject key, subject kind, the device ids, result, values,
  summary, `to_confirm`, `checked_at`, `status_since`, `absent_since`),
  `design_check_exceptions` (check, subject key, difference key, reason,
  `ends_at`, who and when, `ended_at`, `ended_by`).

### Who may

- Reading needs `monitoring`; adding, changing, running and deleting a
  check, and granting or ending an exception, need **Modify** on it.
- **A user limited to some inventory groups** cannot add, change, run or
  delete a check, nor grant an exception: a check covers devices by a
  filter, as a dynamic group does, and the same reason applies. Such a user
  sees the checks, and a result only when **every** device of its subject
  is one they may read. A result with a hidden device is not listed and not
  counted, and no hidden device is named or counted in a summary.
- A design check sends nothing to a device, so it needs no `jobs` right.

## Runs, restarts and several users

- **A restart partway.** One evaluation reads the stored data, decides
  every subject in memory, and writes the check's results in one
  transaction. Interrupted before that, it stored nothing and the check is
  due again; no half result exists. Alerts are raised from the stored
  results by a pass that compares results with open alerts, so a restart
  between storing and alerting is repaired at the next pass.
- **A check changed while it runs.** `revision` counts the changes of what
  is checked (as `running_checks.revision` does today): a run that started
  before a change stores nothing.
- **Changing a choice.** Changing the kind or its settings asks a different
  question: results are dropped, alerts resolved, and the exceptions of
  that check are ended, which the confirmation names ("This ends 3
  exceptions"). Changing the selection drops only the subjects no longer
  covered; exceptions of subjects still covered survive. Changing the name,
  severity or schedule keeps everything; a new severity applies to alerts
  raised from then on.
- **Two users on one check.** A change sends the `revision` it was made
  from; one made from an older revision answers 409 with the present
  check, so the second user sees what the first did. An exception granted
  on a check that was deleted meanwhile answers 404.
- **Run now during a run.** One evaluation a check at a time, claimed in
  the database. A second request answers that a run is under way and
  returns the stored results.
- **Two exceptions on one subject and difference.** Refused with 409, which
  shows the one that holds.
- **Several processes or checkouts.** The claim is a database row, so two
  servers on one database do not evaluate the same check together. Nothing
  is cached between runs.
- **A missing program.** Nothing new is installed: pure Python over stored
  data, and RE2, which compliance and dynamic groups already use.
- **Old data.** The migration adds tables and changes none. A device
  collected before a reading existed has none: *not read*, "Collect this
  device again". Existing running state checks, compliance profiles, audit
  overrides and spanning tree root policies are untouched.
- **A large network.** Readings are loaded in bulk per kind (for example
  `get_latest_routing_state_for_hosts`), the comparison runs in a worker
  thread, and a check stores at most 20,000 subjects: beyond that the check
  is marked **cut short** and the subjects left out are not judged. Nothing
  is cut silently.

## Not in this design

- Collecting on demand before a run ("collect, then check").
- OSPF timers, network type and authentication, BFD, LACP mode: not
  collected today.
- Devices that exist only in a vendor or cloud collection and are not
  inventory hosts.
- Links from cabling records (`cables`): only links the devices report.
- Fixing what a check finds.
- A history of results other than the alerts (built since: "Built so
  far").
- Design checks over MCP, GraphQL or ChatOps.

## Steps

Each step ships alone. From step 1 on, a kind that is not built cannot be
chosen, and no later step turns a decided result into another one.

| # | Step | Done when |
|---|---|---|
| 1 | **The frame.** Tables, the pure module with subjects and the four results, selections through the dynamic group resolver, the loop with its claim and `revision`, the alert pass, the missing-reading rules, the API, object scope. One kind: `linked_to`, which needs only links and selections. | A device with too few uplinks fails; a device whose neighbors were not collected is *not read* and keeps its alert; a restart mid-run leaves no half result; a limited user sees no result with a hidden device. |
| 2 | **Link ends: speed, duplex, VLANs.** `link_speed_duplex`, `link_vlans`; one subject per link reported from both sides; the shared comparison that the audit's two rules also call. | The two examples; an end with no reading is *not read*; the audit's findings for the same data are unchanged. |
| 3 | **Readings at different times.** The confirmation round and the 10 minute rule. | A difference seen with one new and one old reading raises no alert until both are newer; the result shows *fail, to be confirmed* at once. |
| 4 | **Exceptions.** Grant, change, end, the difference key, the end date, the audit log entries, kept for 365 days. | An excepted failure raises nothing; a wider difference alerts; at the end date the alert is raised; *not read* changes nothing. |
| 5 | **Link ends: addresses, OSPF, port channels.** `link_subnet`, `link_ospf`, `link_port_channel`. | The three examples; a platform without the capture is *not read* with the reason. |
| 6 | **Shared things.** `gateway_group`, `bgp_session`; a failure decided from part of the readings only when certain. | Two active gateways fail even with a third device unread; one standby and one unread is *not read*. |
| 7 | **Sets.** `same_value` with its values and **Split by**, the majority rule, `root_in_set`. | The examples; a set of one is *not read*; a configuration value check on a single named device is refused. |
| 8 | **MTU.** The `mtu` column, read in the device collection per platform, `link_mtu`. | The example; a platform whose MTU is not read is *not read*. |
| 9 | **The screen and the guide.** Kind **Design checks** on the rules page, the form with its live preview, results side by side, exceptions; the user guide with the table of what each platform is read for, and the per-vendor state in `docs/vendor-monitoring-coverage.md`. | Every result and reason in this document can be reached and read on the screen. |

Until step 9 the checks were API only; the screen and the guide are built
("Built so far"). The per-vendor state in
`docs/vendor-monitoring-coverage.md` is not written.

## Decisions taken without the owner

- Design checks read stored data and never sign in to a device.
- A failure is decided from part of the readings only when it is certain;
  everything else with a reading missing is *not read*.
- *Not read* holds alerts and exceptions where they are.
- A new failure waits for a second reading of each device before it alerts.
- An exception is pinned to the difference it accepted, needs an end date
  of at most 365 days, and is not ended by a pass.
- Selections reuse the dynamic group filter; the run ignores object scope,
  and limited users cannot change checks or grant exceptions.
- A configuration value may be compared between devices, never graded on
  one device.
- The network audit report stays, sharing the link comparison.
- MTU and native VLAN are collected with the link checks that compare
  them; timers and LACP mode are left out.
