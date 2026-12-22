# NetFlow / sFlow / IPFIX

Plexus includes a UDP flow collector that ingests NetFlow v5, NetFlow v9,
IPFIX, and sFlow v5 records from switches and routers, then aggregates them
into top-talkers / top-applications / top-conversations / timeline views
under `Traffic Analysis` (also visible per-device on the Device Detail page's
`Flow` tab).

### Ports

| Protocol             | Default UDP port | Setting                |
|----------------------|------------------|------------------------|
| NetFlow v5/v9/IPFIX  | `2055`           | `APP_NETFLOW_PORT`     |
| sFlow v5             | `6343`           | `APP_SFLOW_PORT`       |

Both listeners bind to `0.0.0.0` so any device on the management network can
export to them. The collector is **off by default**; turn it on via
`APP_NETFLOW_ENABLED=true` in `.env` (first boot only - after that the toggle
lives in `Settings > NetFlow` in the UI).

### Enabling the collector

In the UI: `Settings > NetFlow`. Toggle `Enabled`, optionally change the
ports/retention, and click `Save`. Changes apply immediately - the UDP
listeners are rebound in-process, no restart required.

From the API:

```bash
# read current config
curl http://localhost:8080/api/admin/flows/config

# update - rebinds listeners only when enabled/ports actually change
curl -X PUT http://localhost:8080/api/admin/flows/config \
  -H "Content-Type: application/json" \
  -d '{
        "enabled": true,
        "netflow_port": 2055,
        "sflow_port": 6343,
        "retention_hours": 48
      }'

# status / who's exporting
curl http://localhost:8080/api/flows/status
curl http://localhost:8080/api/flows/exporters
# the exporters' interfaces by traffic (index, name when known, bytes in/out)
curl "http://localhost:8080/api/flows/top-interfaces?hours=1&host_id=12"
```

### What is decoded

One listener takes NetFlow v5, NetFlow v9 and IPFIX (told apart by the
version in each packet). Each record keeps the source and destination
address (IPv4 or IPv6), ports, protocol, bytes, packets, type of service
(DSCP), TCP flags, AS numbers, input and output interface and the
application ID the exporter assigned. A record without one of these is
stored with it empty. Other fields are read past and not kept.

- **NetFlow v9**: templates come in set 0, options templates in set 1.
- **IPFIX**: templates come in set 2, options templates in set 3. A flow
  template and an options template never share an ID: the newer one
  replaces the other. Variable-length fields (length
  65535 in the template, the length in each record) are decoded, so a
  template that carries an interface name or another text field still
  gives flow records. Enterprise (vendor-specific) fields are read past
  and not kept: a vendor field never stands in for a standard one of the
  same number. IPFIX records are listed with type `ipfix`.
- A data set that arrives before its template is skipped. Exporters
  resend their templates every few minutes, so after a collector restart
  flows appear once the next templates arrive.
- **IPv6**: the IPv6 source and destination (fields 27 and 28) are
  stored as the record's addresses; sFlow samples of IPv6 packets too, with
  the traffic class as their DSCP.
- **DSCP**: the type of service byte (field 5), or the DSCP field (195)
  when only that is sent; sFlow reads it from the sampled header.
- Each record's time is the time Plexus received it, not the exporter's
  flow start and end.

#### Sampled flows

A sampling exporter counts one packet in N. Plexus multiplies each
record's bytes and packets by N, so the views and flow alerts show the
traffic on the wire, as they do for sFlow (which carries the rate in every
sample). N comes from:

- the record's own sampling interval (field 34 or 305) when it has one;
- else the sampler it names (field 48 or 302), from the options data that
  gave that sampler's interval (fields 34, 305 or the v9 random interval
  50);
- else the exporter's rate from options data that named no sampler, or its
  only sampler;
- NetFlow v5: the sampling field of the packet header (its low 14 bits).

The **Exporters** tab shows the rate as `1:N`. An exporter that samples
but sends no sampler options data is stored unscaled: configure it to
export its sampler table (on Cisco IOS XE, `option sampler-table` under
the flow exporter).

#### Application names

An exporter that classifies traffic (Cisco NBAR and similar) puts an
application ID (field 95) in each record and sends the names in options
data (field 95 with the name, 96, and description, 94). Plexus keeps the
names per exporter and shows them in **Top Applications** (named by
**Exporter**). On Cisco IOS XE, add `match application name` to the flow
record and `option application-table` to the exporter.

Traffic without an application ID can be named by a **custom
application**: under **Top Applications**, an admin gives a name, a
protocol (TCP, UDP or any) and a port or port range (at most 200
definitions). A definition names the records and hourly summaries already
kept as well as new ones; the lowest-numbered definition that matches
wins. The rest is named by its destination port.

API: `GET /api/flows/applications/definitions`; admins:
`POST /api/admin/flows/applications/definitions` (`name`, `protocol`,
`port_low`, `port_high`), `PUT` and `DELETE .../definitions/{id}`. An
application row carries `app_key` (`a:<engine>:<selector>` for an
exporter's ID, `d:<id>` for a definition, `p:<port>/<protocol>` for a
port), `service_name`, `application_source` (`exporter`, `custom` or
`port`) and `description`.

### Exporters and inventory hosts

Each exporter is matched to an inventory host by the source address of its
packets: the host's primary address, else an interface address recorded
for a host (by the SNMP discovery, a collected configuration, or an
OPNsense collection). A device often exports from the interface that
routes to the collector rather than from its inventory address; once that
interface's address is recorded, its flows land on the device. A primary
address always wins over a recorded interface address of another host.
The match is cached in memory (no database read per packet) and refreshed
when hosts change, after an OPNsense collection and every aggregation
cycle (hourly); exporters already listed are relinked then. Each writer
replaces a host's recorded interface addresses as a whole, so a discovery
sync or configuration collection of a host an OPNsense collection also
records can drop the collection's addresses until the next collection
(hourly by default) writes them again.

### Which exporters are accepted

The collector shares the listener source allowlist of the syslog and trap
receivers ([administration.md](administration.md#listener-sources)). By
default a packet is decoded only when its source is an inventory host
address (the same in-memory map as above), and each exporter is limited to
5000 packets per second (`flow_rate_limit`). Dropped packets are counted in
`dropped_source` and `dropped_rate` of `GET /api/flows/status` and
`/api/admin/flows/config`.

Byte and packet counts, AS numbers and interface indexes are stored as
64-bit integers, so a flow over 2 GB or a 4-byte AS number is kept as
sent. A record with a number that fits no column (a v9 or IPFIX template
sets each field's width) is dropped by itself, and the server log counts
it (`flows: dropped N of M flow records ...`); the records flushed with it
are stored.

An exporter that is not (yet) an inventory host is still supported, in one
of two ways:

- add its address or network to **Extra networks** on **Settings >
  Listener Sources** (`extra_cidrs`): its flows are stored with no host
  and it is listed under the exporters unlinked, as before; once its
  address becomes a host's primary or recorded interface address, the next
  refresh links the exporter to the host; or
- set **Accept datagrams from** to **Any source** (`policy: any`) to
  accept every source (the behaviour before the allowlist).

**Upgrading:** an exporter whose source address is not an inventory host
address was accepted before and is dropped now until one of the above is
done.

### Interface names

Flow records name interfaces by number (`input_if`, `output_if`: the SNMP
ifIndex on most devices, the kernel interface index on OPNsense). The
**Interfaces** tab of a device's **Flow** view and
`GET /api/flows/top-interfaces` rank the device's interfaces by the
traffic that entered (`in_bytes`) and left (`out_bytes`) on them, with the
index and its name (`if_name`, `if_device`) when Plexus knows it: from the
interfaces SNMP polling records for the host, or from an OPNsense
collection. Without a name the index is shown alone. Index 0 is no
interface: traffic the device itself sent, or a flow it had no route for.
The AI tool `get_top_talkers` ranks the same with kind `interfaces`.

### Configuring exporters on devices

The `Enable NetFlow Export` playbook (`templates/playbooks/netflow_enable.py`)
pushes platform-appropriate exporter config to selected hosts:

- **Cisco IOS** (`cisco_ios`) - classic `ip flow-export destination` plus
  per-interface `ip flow ingress/egress`.
- **Cisco IOS-XE** (`cisco_xe`) - Flexible NetFlow (`flow record` / `flow
  exporter` / `flow monitor`) with an optional `sampler` block.
- **Cisco NX-OS** (`cisco_nxos`, `cisco_nxos_ssh`) - same Flex shape with
  NX-OS syntax plus a leading `feature netflow`.

The collector destination IP resolves in priority order:

1. The job parameters `collector_ip` / `collector_port`.
2. The `PLEXUS_COLLECTOR_IP` env var + `APP_NETFLOW_PORT` env var.

If no collector IP is found the playbook fails fast with an error rather than
silently pointing devices at the wrong address. Run with `dry_run=true` first
to see the exact config lines that would be applied; live mode runs `show
running-config | include flow|ip flow-export` to capture state, applies via
`send_config_set`, verifies, and `save_config`s on success.

If you're running Plexus in Docker, devices need to reach the **host** IP on
UDP 2055/6343 - not the container IP. Make sure the host firewall allows
inbound UDP on those ports; see `deploy/FIREWALL.md`.

### OPNsense firewalls

OPNsense exports NetFlow from **Reporting > NetFlow** (the kernel's
`ng_netflow`, forwarded by `samplicate`). Set:

- **Listening interfaces**: the interfaces to account (usually all of them).
- **NAT interfaces** (egress only): the WAN interfaces that do source NAT,
  so their traffic is recorded from the inside (before source NAT, after
  destination NAT) and keeps the internal host addresses. Without it a
  flow through NAT is counted on both sides.
- **Version**: `v9` (v5 has no IPv6).
- **Destinations**: the Plexus collector, `<collector address>:2055` (the
  NetFlow port of `Settings > NetFlow`), and press Enter to add it.
- **Capture local** is only for OPNsense's own Insight graphs and does not
  matter to Plexus.

Allow UDP 2055 from the firewall to Plexus. The firewall sends from the
address of the interface that routes to the collector. Import the firewall
into the inventory and collect it as a topology source (see
[OPNsense in the Topology Map](opnsense-topology.md#netflow)): the
collection records its interface addresses, so those flows are attributed
to it, and its interface index names, so the **Interfaces** view shows
`WAN (igb0)` or `LAN (igb1)`. Only interfaces with an address get a name
(the index is read from the connected route of the interface); the
firewall's **Flow export** section says whether flows arrive. Traffic the
firewall itself sends has input interface 0.

### Limits on what exporters send

The listeners accept UDP from any source, so the NetFlow v9 / IPFIX decoder
caps what one packet can cost:

- A template is ignored when it has a zero-length field, more than 128
  fields, a record shorter than 4 bytes or is cut short. Real exporters send
  templates of tens of fields. A variable-length field counts as one byte
  toward the record (its shortest form), and a record cut short ends its
  set.
- At most 32 templates per exporter and 1024 exporters are kept (the least
  recently used are dropped; an exporter resends its templates periodically).
  The sFlow sampling rates kept are bounded the same way (1024 sources per
  exporter).
- At most 1024 flow records are decoded from one packet; exporters send
  MTU-sized packets of a few dozen records.

### Decode queue

Packets are not decoded on the thread that serves the web UI and the API.
An admitted packet waits in a queue of its listener (NetFlow or sFlow), and
one background thread decodes the queued packets, 64 at a time. A flood of
flow packets therefore slows flow collection, not the rest of Plexus.

Each queue holds at most 4096 packets or 16 MB. A packet that arrives
when its queue is full is dropped and counted in `dropped_queue` of
`GET /api/flows/status` and `/api/admin/flows/config` (the count since
Plexus started). A rising `dropped_queue` means exporters send more than
the collector decodes: lower the export rate or the sampling ratio on the
devices.

When the collector stops (or its settings change the ports), the packets
already queued are decoded and stored first. Packets that arrive while it
is stopping are dropped and counted the same way.

### Retention

- Raw flow records: 48 hours (configurable via `retention_hours`).
- Hourly summaries: 90 days (`summary_retention_days`, **Settings >
  NetFlow > Summary retention (days)**, 1 to 3650). Each hour, once it has
  ended, every view (talkers, applications, conversations, DSCP, AS,
  interfaces and the total) is summarized per exporter, keeping the 50
  busiest groups of each. A window longer than the raw retention (7 or 30
  days in the time bar, or any `hours` up to 9600 on the API) is read from
  them: whole hours, a one-hour timeline, and only the groups that made an
  hour's top 50 (their totals are exact; traffic of a group that never
  did is left out). The first pass after an upgrade summarizes the hours
  the raw records still hold.
- `flow_summaries`: the table an older release wrote, no longer written.
  Its rows are deleted at `summary_retention_days` too.

The upkeep cycle runs hourly. See `DATA_RETENTION.md` for details.

### Flow alerts

**Traffic Analysis > Alerts** lists the flow alert rules with the rate each
read last. An admin adds a rule that watches:

- a **talker**: an IP address as source, destination or either;
- an **application**: one seen in **Top Applications** (an exporter's
  name, a custom application or a port);
- an **interface**: an exporter's interface index, traffic entering,
  leaving or both.

A talker or application rule can be kept to one exporter. Every minute
(while the collector is enabled) each rule adds up the bytes of its
matching raw records over its window (1 to 1440 minutes, default 5) and
compares the rate in Mbps with its threshold. Above it, the rule raises
one alert (type `flow`, metric `flow_traffic`, severity info, warning or
critical) that goes to **Monitoring > Alerts** and the notification
channels; at or below it the alert resolves. An alert suppression of the
exporter host (or a global one, for a rule with no exporter) holds the
alert back. An alert with no exporter host links to this tab. Deleting or
disabling a rule closes its alert without a recovery notice.

API: `GET /api/flows/alert-rules`; admins: `POST /api/admin/flows/alert-rules`
(`name`, `kind` `talker` / `application` / `interface`, `match_value` (the
address or the application's `app_key`), `direction` (`src` / `dst` / `any`
for a talker, `in` / `out` / `any` for an interface), `host_id`,
`if_index`, `threshold_mbps`, `window_minutes`, `severity`, `channel_ids`,
`enabled`), `PUT` and `DELETE /api/admin/flows/alert-rules/{id}`, and
`POST /api/admin/flows/alert-rules/evaluate` to run a pass now.

### Who is using an interface

A device's **Flow** tab keeps its view, window and interface in the URL:
`/devices/<id>/flow?view=talkers&window=24h&if=GigabitEthernet0/1`
(`view`: `talkers`, `applications`, `conversations`, `interfaces` or
`timeline`; `window`: `1h`, `6h`, `24h`, `7d` or `30d`, else the page's
range (at most 30 days); `if`: an interface name, or `if_index`: the number the flow records
carry, for an interface with no name). With an interface, every view shows
only the flows that entered or left on it, and a line above them names it
with **Show all interfaces** to go back to the whole device. In the
**Interfaces** view, select an interface for its top talkers.

Three places link there in one click:

- an interface's detail on the **Interfaces** tab: **Top talkers on**
  *interface name*;
- the alert page of a utilization or traffic alert on one interface (an
  alert rule on `if_utilization_pct`, `if_in_rate_bps` or
  `if_out_rate_bps`): **Top talkers on** *interface name*, over the alert's
  chart window;
- **Monitoring > Capacity**, **Top Dropping QoS Classes**: **Top talkers**
  under each interface.

The links show only to users who may open Traffic Analysis.

The name is matched as the alert rules match interface names (case,
spaces and short forms: `Gi0/1` finds `GigabitEthernet0/1`) against the
names SNMP polling read or the device's OPNsense collection gave (see
[Interface names](#interface-names)); the flows need the exporter to
record the same index the device's interface table uses, which SNMP
devices do. A name the device has no interface for says so. The hourly
summaries keep no interface per talker, so an interface's flows are read
from the raw records only: a window longer than they are kept (48 hours by
default) is cut to them, and the page says so.

API: `GET /api/flows/overview?host_id=&if_name=` (or `&if_index=`) answers
with `interface` (`{if_index, if_name}`) and `hours` (the window read);
`404` for a name the host does not have, `400` without `host_id`.

### How the views read the records

The Traffic Analysis page, a device's **Flow** tab and the cloud flow tab
read overview endpoints that take every aggregate a tab shows from one pass
over the raw records (`GROUPING SETS`), instead of one query per aggregate:

- `GET /api/flows/overview?parts=&hours=&limit=&bucket_minutes=&host_id=`
  returns `top_src`, `top_dst`, `top_applications`, `top_conversations`,
  `top_dscp` (with `dscp_name`: EF, AF41, ...), `top_src_as`, `top_dst_as`
  (the AS numbers the exporter recorded; 0: none), `top_interfaces` and
  `timeline`, each as the endpoint of that name returns it for the same
  arguments, plus `hours`, `bucket_minutes` and `source` (`raw`, or
  `hourly` past the raw retention, with `bucket_minutes` 60). `parts`
  (comma-separated names; empty: all) limits it to what a tab shows: the
  talkers tab asks for `top_src,top_dst`, so both directions come from one
  scan. The object scope and `host_id` apply to every part. `if_name` or
  `if_index` (with `host_id`) cuts every part to one interface; see
  [Who is using an interface](#who-is-using-an-interface).
- `GET /api/cloud/flow-logs/overview?hours=&limit=&bucket_minutes=&provider=&account_id=`
  returns `summary`, `top_src`, `top_dst` (the talkers of each direction)
  and `timeline`.

The single endpoints (`/api/flows/top-talkers` and the others) stay; the
Dashboard's top talkers panel reads `top-talkers`. Ties in a ranked list
are broken by the address, port or interface, so a list is the same on
every read.
