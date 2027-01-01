# Device definitions

A **device definition** is a YAML file that tells Plexus how to recognise
one kind of SNMP device and what to read from it: its name, model, serial
number and software version at discovery, and at each poll its CPU, memory
and uptime, the state of its power supplies, fans and temperature sensors,
and readings special to it.

Plexus ships a definition for each kind of device in the list below. You
can add your own for a kind Plexus does not know, test it against a real
device before it reads anything for good, and export it to use on another
installation or to offer for inclusion in Plexus.

This guide lists what is recognised and says how to add, test and share a
definition. How the values are charted, alerted on and sent to remote
pollers is in [Monitoring](monitoring.md#device-definitions).

## Where it is and what you need

Open **Monitoring > Configure > Device definitions**. The list shows every
built-in definition and every one added on this installation, whether it is
enabled, and under **Used by** the devices of its type that you can access.

You need the **Monitoring** feature to see the list and export a definition.
Adding, testing, changing, enabling and deleting a definition, and making a
support file, need an administrator.

## What Plexus recognises

Plexus has 27 built-in device definitions. This list is made from the definition files themselves (`python tools/device_definitions_guide.py`), and a check fails when the two differ, so do not edit it by hand.

| Maker | Kind of device | Device type | Recognised by | Read at discovery | Read at each poll | No source for |
|---|---|---|---|---|---|---|
| APC | APC NetBotz Rack Monitor | `apc_netbotz` | the maker's number (`1.3.6.1.4.1.318.1.3.8`) and an object it answers (`1.3.6.1.4.1.318.1.1.10.4.2.2.0`) | name, model, serial number, software version | uptime; state of temperature sensors; readings: Temperature scale, Sensor temperature (highest), Sensor humidity (highest), Sensor connection, Contact input state, Contact input alarm (worst) | CPU; memory; state of power supplies, fans |
| Check Point | Check Point Gaia Security Gateway | `checkpoint_gaia` | the maker's number (`1.3.6.1.4.1.2620.1`) and an object it answers (`1.3.6.1.4.1.2620.1.1.25.3.0`) | name, model, serial number, software version | CPU; memory; uptime; state of power supplies, fans, temperature sensors, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Concurrent firewall connections, Cluster member state, Cluster member health, VPN tunnel state by peer, Temperature (degrees C), Voltage sensor status, RAID volume state, RAID disk state | nothing |
| Dell | Dell SmartFabric OS10 | `dell_os10` | the maker's number (`1.3.6.1.4.1.674.11000.5000.100.2`) | name, model, serial number, software version | CPU (standard objects); memory (standard objects); uptime; state of power supplies, fans, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Chassis temperature (degrees C) | state of temperature sensors |
| Eaton | Eaton UPS (network card) | `eaton_ups` | the maker's number (`1.3.6.1.4.1.534`) and an object it answers (`1.3.6.1.2.1.33.1.2.1.0`) | name, model, software version | uptime; UPS or power strip state | serial number; CPU; memory; state of power supplies, fans, temperature sensors |
| Extreme | Extreme wireless controller | `extreme_wireless` | the maker's number (`1.3.6.1.4.1.4329.15.1.1`) | name, serial number, software version | CPU (standard objects); memory (standard objects); uptime; wireless access points and clients; readings: Active access points, Configured access points, Associated clients | model; state of power supplies, fans, temperature sensors |
| Extreme Networks | ExtremeXOS | `extreme_exos` | the maker's number (`1.3.6.1.4.1.1916.2`) and its description (`extremexos`) | name, model, serial number, software version | CPU; memory; uptime; state of power supplies, fans, temperature sensors, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Enclosure temperature (degrees C) | nothing |
| Fortinet | Fortinet FortiGate | `fortinet` | the maker's number (`1.3.6.1.4.1.12356.101.1`) | name, model, serial number | CPU; memory; uptime; state of power supplies, fans, temperature sensors, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE, high availability | software version |
| Generic | Printer (standard Printer MIB) | `printer` | an object it answers (`1.3.6.1.2.1.43.5.1.1.1.1`) | name, model, serial number | CPU (standard objects); memory (standard objects); uptime; readings: Printer device status, Printer activity, Lifetime count of the first marker, Supply level (lowest), Supply capacity, Paper tray level (lowest), Paper tray capacity, Printer alert | software version; state of power supplies, fans, temperature sensors |
| HPE | HPE Comware | `hp_comware` | the maker's number (`1.3.6.1.4.1.25506.11.1`) | name, model, serial number, software version | CPU; memory; uptime; state of power supplies, fans, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE | state of temperature sensors |
| Huawei | Huawei S series switch (VRP) | `huawei_vrp` | the maker's number (`1.3.6.1.4.1.2011.2.23`) | name, model, serial number, software version | CPU; memory; uptime; state of power supplies, fans, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE | state of temperature sensors |
| MikroTik | MikroTik RouterOS | `mikrotik_routeros` | the maker's number (`1.3.6.1.4.1.14988`) and an object it answers (`1.3.6.1.4.1.14988.1.1.4.4.0`) | name, model, serial number, software version | CPU (standard objects); memory (standard objects); uptime; state of power supplies, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Backup power supply state OK (1 yes, 0 no), Temperature, Processor temperature, Fan 1 speed (RPM), Fan 2 speed (RPM) | state of fans, temperature sensors |
| NetApp | NetApp ONTAP | `netapp_ontap` | the maker's number (`1.3.6.1.4.1.789`) | name | uptime; storage state | model; serial number; software version; CPU; memory; state of power supplies, fans, temperature sensors |
| QNAP | QNAP NAS | `qnap_nas` | the maker's number (`1.3.6.1.4.1.24681`, `1.3.6.1.4.1.55062`) | name | CPU (standard objects); memory (standard objects); uptime | model; serial number; software version; state of power supplies, fans, temperature sensors |
| Raritan | Raritan PX power strip | `raritan_pdu` | the maker's number (`1.3.6.1.4.1.13742`) and an object it answers (`1.3.6.1.4.1.13742.6.3.2.1.1.3.1`) | name, model, serial number, software version | uptime; UPS or power strip state | CPU; memory; state of power supplies, fans, temperature sensors |
| Ruckus | Ruckus ICX (FastIron) | `ruckus_fastiron` | the maker's number (`1.3.6.1.4.1.1991.1.3.48`, `1.3.6.1.4.1.1991.1.3.56`, `1.3.6.1.4.1.1991.1.3.57` and 12 more) | name, model, serial number, software version | CPU; memory; uptime; state of power supplies, fans, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Chassis temperature (degrees C) | state of temperature sensors |
| Ruckus | Ruckus SmartZone controller | `ruckus_smartzone` | an object it answers (`1.3.6.1.4.1.25053.1.4.1.1.1.15.1.0`) | name, serial number | CPU (standard objects); memory; uptime; wireless access points and clients; readings: Access points, Associated clients | model; software version; state of power supplies, fans, temperature sensors |
| Server Technology | Server Technology PRO power strip | `servertech_pdu` | the maker's number (`1.3.6.1.4.1.1718`) and an object it answers (`1.3.6.1.4.1.1718.4.1.1.1.3.0`) | name, model, serial number, software version | uptime; state of power supplies, fans, temperature sensors; UPS or power strip state | CPU; memory |
| SonicWall | SonicWall SonicOS firewall | `sonicwall_sonicos` | the maker's number (`1.3.6.1.4.1.8741`) and an object it answers (`1.3.6.1.4.1.8741.1.3.1.4.0`) | name, model, serial number, software version | CPU; memory; uptime; state of BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Active connection cache entries, IPsec phase 2 associations by policy, Hardware sensor value, Hardware sensor unit | state of power supplies, fans, temperature sensors |
| Supermicro | Supermicro server BMC | `supermicro_bmc` | an object it answers (`1.3.6.1.4.1.21317.1.5.1.0`) | name, model, serial number, software version | uptime; state of power supplies; readings: Server power, Sensor reading, Disk state (RAID controller), Disk predicted failure count (highest), RAID volume state, Slowest power supply fan (RPM) | CPU; memory; state of fans, temperature sensors |
| TrueNAS | TrueNAS | `truenas` | an object it answers (`1.3.6.1.4.1.50536.1.3.1.0`) | name | CPU (standard objects); memory (standard objects); uptime; storage state | model; serial number; software version; state of power supplies, fans, temperature sensors |
| Ubiquiti | Ubiquiti EdgeRouter (EdgeOS) | `ubiquiti_edgerouter` | its description (`edgeos`) and an object it answers (`1.3.6.1.4.1.41112.1.5.1.1.0`) | name, model, serial number, software version | CPU (standard objects); memory (standard objects); uptime; state of power supplies, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Hottest thermometer (degrees C), Slowest fan (RPM) | state of fans, temperature sensors |
| Ubiquiti | Ubiquiti EdgeSwitch | `ubiquiti_edgeswitch` | its description (`edgeswitch`) and an object it answers (`1.3.6.1.4.1.4413.1.1.1.1.1.3.0`) | name, model, serial number, software version | CPU (standard objects); memory; uptime; state of power supplies, BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Hottest thermometer (degrees C), Slowest fan (RPM) | state of fans, temperature sensors |
| Ubiquiti | Ubiquiti UniFi access point | `ubiquiti_unifi_ap` | an object it answers (`1.3.6.1.4.1.41112.1.6.3.3.0`) | name, model, software version | CPU (standard objects); memory (standard objects); uptime; wireless access points and clients; readings: Wireless clients, Radio channel use, highest (unit not documented) | serial number; state of power supplies, fans, temperature sensors |
| Vertiv | Vertiv Geist environmental monitor | `geist_watchdog` | the maker's number (`1.3.6.1.4.1.21239`) | name | uptime | model; serial number; software version; CPU; memory; state of power supplies, fans, temperature sensors |
| Vertiv | Vertiv Liebert UPS | `vertiv_ups` | the maker's number (`1.3.6.1.4.1.476`) and an object it answers (`1.3.6.1.2.1.33.1.2.1.0`) | name, model, software version | uptime; UPS or power strip state | serial number; CPU; memory; state of power supplies, fans, temperature sensors |
| VyOS | VyOS | `vyos` | the maker's number (`1.3.6.1.4.1.44641`) | name, software version | CPU (standard objects); memory (standard objects); uptime; state of BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE | model; serial number; state of power supplies, fans, temperature sensors |
| WatchGuard | WatchGuard Firebox | `watchguard_firebox` | the maker's number (`1.3.6.1.4.1.3097.1.4`, `1.3.6.1.4.1.3097.1.5`) | name, model, software version | CPU; memory; uptime; state of BGP peers, OSPF neighbours, IS-IS adjacencies, gateway redundancy groups, LACP bundles, PoE; readings: Active connections, Current IPsec tunnels, FireCluster, First member role, First member system health, First member hardware health, First member monitored port health, Second member role, Second member system health, Second member hardware health, Second member monitored port health, Current IPsec tunnel age (seconds) | serial number; state of power supplies, fans, temperature sensors |

## How to read the list

- **Recognised by** says what a device must show for discovery to take it
  for this kind. Every part named has to hold. The **maker's number** is the
  start of the device's `sysObjectID`; **its description** means the words
  shown appear in its `sysDescr`; **an object it answers** is an object only
  this kind of device has. See
  [How a device is recognised](monitoring.md#how-a-device-is-recognised)
  for how sure Plexus is in each case and what it does with the device type.
- **Read at discovery** is what Plexus stores about the device when it finds
  it. A value the device does not answer stays empty.
- **Read at each poll** is what the monitoring poll asks for. *Standard
  objects* means the definition names no object of the maker for the value,
  so Plexus asks for the standard host resources objects; a device that does
  not answer them has no value. *State of* lists the tables read for alerts:
  a device that does not have one of them, such as a switch without PoE,
  simply shows nothing for it. *Readings* are the values shown under
  **Readings** on the device page, named as they are there.
- **No source for** lists what the definition names no object for: the
  model, serial number or software version, CPU, memory or uptime, or the
  state of power supplies, fans or temperature sensors. None of these is
  read through the definition, and Plexus never guesses a value. In most
  cases the maker publishes no object for it. Discovery also reads the
  device's description by its own rules, so a model or software version can
  still be stored for some makers.

Reachability, and the interfaces of a device that answers the standard
interface table, are read from every monitored SNMP device and are not
repeated in the list.

The list says what a definition asks for, not that a maker's every model
answers it. Each definition has **notes** that name the published MIB object
behind every number and state what the maker does not document. To read
them, open the definition in the app or choose **Export**. The built-in
definitions were written from the makers' published MIBs and checked against
invented walks, not against live devices.

What Plexus reads through vendor APIs and its other built-in readers is in
[Vendor monitoring coverage](vendor-monitoring-coverage.md).

## Add a definition

1. Find out what the device is. A device no definition fits keeps the type
   `unknown`. On its page an administrator can choose **Make support file**:
   Plexus reads a limited part of what the device reports over SNMP and
   replaces private values by invented ones. The file shows which objects
   the device answers. See
   [A support file for a device no definition fits](monitoring.md#a-support-file-for-a-device-no-definition-fits).
2. Look up each object in the MIB the maker publishes: its number, its unit
   and what each state value means. Write down where each number comes from;
   it goes in the definition's `notes`.
3. In **Monitoring > Configure > Device definitions**, choose **Add
   definition** to start from the example, **Import YAML** to open a UTF-8
   file of at most 64 KB, or **Customise** to start from a copy of a
   built-in definition.
4. Write the definition. Use numeric OIDs. A custom definition that keeps
   the `key` of a built-in one replaces it; a new `key` makes a separate
   definition.
5. [Test it](#test-it), then choose **Save disabled**. Plexus checks the
   file by the same format and limits as a built-in one and shows each
   problem with its line.
6. Choose **Enable**. Plexus asks you to confirm the number of devices that
   have the definition's device type or one of its other types. From then
   on those devices are polled by it, and discovery gives the type to new
   devices that match.

A definition is visible to everyone with Monitoring access. Never put a
community string or password in one: credentials belong in the device's
SNMP profile.

### What a definition holds

This example describes an invented gateway. Its numbers are under
`1.3.6.1.4.1.99999`, which stands for the maker's own subtree.

```yaml
schema: 1
key: acme_gateway
revision: 1
title: Acme Gateway
vendor: Acme
device_type: acme_gateway
category: firewall

match:
  sys_object_id: ["1.3.6.1.4.1.99999.1"]
  sys_descr_any: [acme]

identity:
  version:
    - oid: "1.3.6.1.4.1.99999.1.9.0"
      after: "v"
      until: ","

cpu:
  oid: "1.3.6.1.4.1.99999.1.1.1"
  walk: true
memory:
  used: "1.3.6.1.4.1.99999.1.2.1"
  total: "1.3.6.1.4.1.99999.1.2.2"

health:
  - use: standard
  - table: psu
    kinds: [power]
    state_oid: "1.3.6.1.4.1.99999.2.1.3"
    name_oid: "1.3.6.1.4.1.99999.2.1.2"
    states: {1: [ok, ok], 2: [failed, down], 3: [not present, absent]}

readings:
  - metric_name: acme_sessions
    label: Active sessions
    oid: "1.3.6.1.4.1.99999.4.1.0"
    type: gauge

notes: |
  ACME-GATEWAY-MIB::acmeCpuLoad 1.3.6.1.4.1.99999.1.1.1
```

| Part | What it says |
|---|---|
| `schema` | The format of the file. This version of Plexus reads `1` |
| `key` | The definition's own name: lower-case letters, digits and underscores. A built-in file is named after it |
| `revision` | A whole number you raise each time you change the file |
| `title`, `vendor` | The kind of device and its maker, as shown in the app |
| `device_type`, `also_device_types` | The device type the definition gives and serves, and other types it serves as well. One type is served by one definition |
| `os`, `category` | Optional: the operating system name and the device category given to a device of the kind |
| `match` | How a device is recognised: `sys_object_id` (number prefixes), `sys_descr_any`, `sys_descr_all` and `sys_descr_none` (words of the description), `answers` (up to two objects only this kind has). `sys_descr_none` alone is not enough, and every part given has to hold |
| `identity` | Where `name`, `model`, `serial` and `version` are read. Each is a list of sources tried in order; `after`, `until`, `word` and `strip` cut the value out of a longer text |
| `cpu`, `memory`, `uptime` | The objects of the three ordinary metrics. Leave a section out to ask for the standard objects; give an empty OID to ask for nothing |
| `health` | State tables for alerts: `use` names a reader Plexus already has (`standard` is the usual routing, redundancy, PoE and LACP tables), `table` declares a table of power supplies, fans or temperature sensors with what each state value means |
| `readings` | Values special to the device, with the fields of a [custom OID profile](monitoring.md#custom-oid-profiles) entry |
| `notes` | Free text of at most 4,000 characters: the source of each number, and what is not read and why |

A part the format does not know is an error, and the format has no pattern
or script field: matching is by number prefix and by word only.

## Test it

A test reads one device and shows what the definition would give, without
saving the definition and without touching the device's stored data.

1. Open the definition, or the draft you are writing, in the editor.
2. Select a **Test device** you can access and choose **Test**.
3. Check the result: whether the device matches, each identity value, CPU,
   memory and uptime, the rows of each state table and each reading.
   Counters show raw counts. Readers that need the history of earlier polls
   are listed separately.

The server reads the device directly with the device's own SNMP profile,
also when a remote poller normally polls it. A test saves no samples and
changes no device and no alert.

Test on every model and software version you have of the kind: a maker's
models do not all answer the same objects. Save the definition disabled,
test, and enable it once the values are right.

After you enable it, open one of the devices after its next poll and check
its charts, its state under **Readings** and its alerts.

## Share it

**Export** downloads the YAML of any definition, built-in or your own.

- **To another installation:** choose **Import YAML** there, test it against
  a device of that installation, save it and enable it. A file written for a
  newer version of Plexus than the one that imports it is not used.
- **To the Plexus project:** a definition that serves a kind of device
  others have is welcome as a built-in one. Send the exported YAML with
  notes that name, for each number, the MIB module, the object and its
  number, and that say what the maker does not document. See
  [CONTRIBUTING.md](../CONTRIBUTING.md) for how to send a change. A built-in
  definition also needs an invented walk to be tested against; the
  [guide for built-in definitions](../agent-index/backend/device-definitions.md)
  says how one is written.

Before you share anything, read it. A definition should hold object numbers
and words only. A support file has its private values replaced, but Plexus
cannot recognise every one: read the whole file before you send it to
anyone, and never send an unedited capture of a device.

When an upgrade brings a built-in definition for a kind you had defined
yourself, your copy stays in use. **Compare with built-in** shows the
differences; **Disable** or **Delete** your copy to use the built-in one.

## Who can do what

| Action | Needs |
|---|---|
| See the list and the devices that use a definition | Monitoring; only devices you can access are shown |
| Export a definition, compare a copy with the built-in one | Monitoring |
| Add, import, edit, enable, disable or delete a definition | Administrator |
| Test a definition against a device | Administrator, and access to the device |
| Make a support file | Administrator, and access to the device |

## API

```text
GET    /api/device-definitions
GET    /api/device-definitions/{source}/{key}
GET    /api/device-definitions/compare/{key}
POST   /api/device-definitions
POST   /api/device-definitions/test
POST   /api/device-definitions/support-file
PUT    /api/device-definitions/{key}
DELETE /api/device-definitions/{key}
POST   /api/device-definitions/{key}/enabled
```

`{source}` is `builtin` or `custom`. See the
[API reference](api-reference.md) and the route table in
[Monitoring](monitoring.md#device-definitions).

## Limits

- A definition reads SNMP only. An identity value is read from a fixed
  instance: a table whose rows are indexed by a text cannot be an identity
  source.
- A definition that is not valid is not used at all: it never loads in part.
  The device type then reads what it read without it.
- One definition is at most 64 KB. Plexus allows 200 custom definitions and
  500 definitions in total.
- A built-in definition cannot be changed or deleted, only replaced by a
  custom copy with the same `key`.
- Two enabled custom definitions cannot serve the same device type.
- After a change, other server processes can take up to five minutes to use
  it.
- The built-in definitions are checked against invented walks, not live
  devices. Tell the project when a device does not read as the list says.
