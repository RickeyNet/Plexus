# Virtualization

Plexus models the virtual machines you run and the clusters that run them,
next to the physical devices of the inventory. Open **Assets >
Virtualization**.

| Record | What it is | Example |
|---|---|---|
| **Cluster type** | What runs a cluster | VMware vSphere, Proxmox, AWS EC2 |
| **Cluster group** | A free grouping of clusters | Production, Lab |
| **Cluster** | A pool of compute, optionally at a site and of a tenant | `cl-east`, vSphere, site HQ |
| **Cluster host** | A physical hypervisor (an inventory host) in a cluster | `esx-01.example.com` |
| **Virtual machine** | A VM in a cluster | `web-01`, 4 vCPU, 8 GB, `192.0.2.10` |
| **VM interface** | A VM's interface with its MAC, MTU, VLAN, VRF and addresses | `eth0`, `192.0.2.10/24` |

The page has six tabs: **Virtual machines**, **Hosts**, **Clusters**,
**Datastores**, **Cluster types** and **Cluster groups**. What a VMware
vSphere source or a Hyper-V server reports shows its state, load and open
alerts (see
[State, load and alerts on this page](#state-load-and-alerts-on-this-page)).
A VM's detail panel lists its interfaces
and addresses, links to its cluster and to the cloud resource it mirrors,
and shows its change log; a cluster's lists its hypervisor hosts and VMs.
The device page of a host that is a cluster member says which clusters it
is a hypervisor of.

## Who can use it

| Action | Needs |
|---|---|
| See clusters, VMs, hosts, datastores, types and groups, with their state, load and alert counts | The `virtualization` feature |
| Open a record's history page and its alerts | Also the `monitoring` feature |
| Add, change or delete them, add or remove cluster hosts | `virtualization` and `virtualization.write` (admins have both) |
| Run the cloud sync by hand | An admin |

Grant the features to an access group in Settings. Accounts limited to
selected inventory groups see the clusters of their tenants, sites and
devices and the virtual machines in them; cluster types and groups are read
only for them (see [object-level permissions](object-permissions.md)).

Every change is written to the audit log under the `virtualization`
category and to the change log (`cluster_type`, `cluster_group`, `cluster`,
`virtual_machine`, `vm_interface`), and is sent to event webhooks that
subscribe to those types.

## Rules

- Names of cluster types, cluster groups and clusters are unique, ignoring
  case. A VM name is unique within its cluster; an interface name within
  its VM.
- A cluster needs a type. A VM needs a cluster.
- A cluster type or group that a cluster uses, and a cluster that holds
  VMs, cannot be deleted (409 naming the count). Deleting a cluster
  removes its host memberships, never the hosts. Deleting a VM deletes its
  interfaces and their addresses.
- VM status is one of `active`, `offline`, `planned`, `staged`, `failed`,
  `decommissioning`. Role is a device role (the same list hosts use).
- Primary IPv4 / IPv6 are single addresses of that family. Interface
  addresses are in CIDR form (`192.0.2.10/24`, `2001:db8::10/64`); a bare
  address is stored with the host length. An address appears once per
  interface.
- A MAC address is accepted as `aa:bb:cc:dd:ee:ff`, `aa-bb-cc-dd-ee-ff`,
  `aabb.ccdd.eeff` or 12 hex digits and stored as `aa:bb:cc:dd:ee:ff`. MTU
  is 68 to 65536. Mode is `access`, `tagged` or none; an untagged VLAN
  needs a mode.
- A refused value answers 422 with `detail = {message, fields}`; the
  dialogs show each message under its field.

## State, load and alerts on this page

What a VMware vSphere source or a Hyper-V server reports is shown on this
page with its health, so you need not look it up under Monitoring:

| Tab | Lists | With |
|---|---|---|
| **Virtual machines** | Every VM record | State, load (CPU and memory used; for a vSphere machine also the space its files take), open alerts |
| **Hosts** | Every host of a vSphere source and every Hyper-V server that reports, also one that is not in the inventory | State, load (CPU, memory and, for vSphere, storage used in %; for Hyper-V the number of running machines), open alerts, the source and the cluster |
| **Clusters** | Every cluster record | State, load (the mean CPU and memory of its hosts that gave a value), open alerts |
| **Datastores** | vSphere datastores, Hyper-V Cluster Shared Volumes and local VM volumes on standalone Hyper-V servers | State, capacity, space used in %, free space and open alerts |

- **State** is **Up**, **Degraded**, **Down** or **Unknown**, as worked out
  under [Availability of a vSphere source](#availability-of-a-vsphere-source)
  and [Availability of Hyper-V servers](#availability-of-hyper-v-servers).
  Hover over it for the source's own words. A powered-off machine has
  **Status** offline in both systems. Its availability **State** is **Down**
  for Hyper-V and **Unknown** for vSphere.
- **Load** is what the last collection or report read. A value that was not
  read shows **Not read**, never 0. It turns amber from 75% and red from
  90% of CPU, memory or storage.
- **Alerts** counts the alerts about it that are not resolved: its state
  alert, the built-in alerts on its values and those of your alert rules.
- The Hosts and Datastores tabs list what needs attention first: down, then
  degraded.
- A cluster's or a virtual machine's detail panel has a **Health** section
  with the same values, since when it is in its state and what reports it.
  A cluster's hosts are listed with their own state and load.

Links, each shown only where it leads somewhere:

| Link | Opens | Shown when |
|---|---|---|
| **History** (and the alert count) | The record's own page under **Monitoring > Availability & SLA > Integrations**: state changes, outages, uptime, SLA targets, its alerts and a chart per value | You have the `monitoring` feature |
| The host's name, **Device** | The inventory device | The host is an inventory device |
| **Map** | The **Topology** map zoomed in on the host and its neighbors | The host is an inventory device and you have the `topology` feature |

On a phone the lists show the state, load and alerts under each name
instead of in columns of their own, and the Hosts and Datastores tabs show
one block per record.

**Records typed by hand work as before.** A cluster or virtual machine no
source reports (one you added yourself, or one mirrored from a cloud
account) shows **Not monitored** in place of a state and has no load, no
alerts and no History link. Every other value, the detail panel and editing
are unchanged. A discovered machine you edited is still reported by its
source, so it keeps its health. A host you added to a cluster by hand shows
its **Device** and **Map** links, and a state only when a source reports
that host.

**Setup.** There is nothing to turn on for this page:

1. Add the source: a vCenter or ESXi host under **Topology > Sources**
   ([VMware vSphere sources](#vmware-vsphere-sources)), or enroll the
   Windows agent of each Hyper-V server
   ([Microsoft Hyper-V servers](#microsoft-hyper-v-servers)).
2. Wait for the first collection or report. The state follows at once, the
   load with the same collection.
3. For the **Device** and **Map** links of a vSphere host, add the ESXi
   host under **Inventory** with the name vSphere gives it; the next
   collection links it. A Hyper-V server is always an inventory device.

**Rights needed.**

| To | Needs |
|---|---|
| See state, load and alert counts on this page | The `virtualization` feature |
| Open **History** and the alerts | Also the `monitoring` feature |
| Open **Map** | Also the `topology` feature |
| Add the vSphere source | An administrator with the `topology` feature; on the vCenter, an account with the built-in **Read-only** role at the top of the inventory |
| Let a Hyper-V server report | An administrator who enrolls its agent; on the server, local WMI read access ([what the agent needs](#what-the-agent-needs-on-the-server)) |

An account limited to selected inventory groups sees the health of the
clusters and virtual machines it may read and of the hosts that are
inventory devices of its groups. It sees no datastore and no host that is
not in the inventory, and a cluster's load counts only the hosts it may see.

**Gaps.**

- The values are as old as the last collection (hourly by default for
  vSphere) or report (5 minutes for Hyper-V); the page reads them again
  every minute. It shows the latest values only: the charts are on the
  History page.
- A host that is not an inventory device has no **Device** and no **Map**
  link, although the map draws it.
- A stand-alone vSphere host and a Hyper-V server in no failover cluster
  are not tracked as clusters: their cluster record shows the state, load
  and alerts of its one host, and says so. That needs the host to be an
  inventory device in the cluster; otherwise the record shows **Not
  monitored**.
- A cluster has no values of its own: its load is the mean of its hosts,
  matched to the cluster by the name the source gives.
- Hyper-V reports storage per volume, with no server-wide total and no
  space, latency or traffic of a machine; a failover cluster's servers
  give its load.
- Cloud instances have no state here: follow them under **Cloud
  Visibility**.
- The virtual machine list is not filtered or sorted by state, and a
  datastore does not list the hosts that mount it or the machines on it.
- The host name under **Cluster** and in a vSphere machine's **Health**
  section is not a link.
- Two vSphere machines that report the same instance UUID are not tracked,
  so both show **Not monitored**.

`GET /api/virtualization/health` returns all of it in one read.

## Cloud instances as virtual machines

Plexus mirrors the compute instances Cloud Visibility discovers as
virtual machines. The sync runs after every stored discovery (manual,
scheduled, live or sample) and from **Sync cloud instances** on the
Virtual machines tab (admins; `POST /api/virtualization/sync-cloud`).
A failed sync is logged and never fails the discovery.

| Provider | Resource type mirrored | Cluster type | Cluster | Interfaces |
|---|---|---|---|---|
| AWS | `instance` (EC2) | AWS EC2 | one per account and region | one per network interface, named by its ENI id |
| Azure | `vm` | Azure | one per subscription and region | one per NIC, by NIC name |
| GCP | `instance` (Compute Engine) | GCP | one per project and region | one per network interface (`nic0`...) |

For each instance the sync stores:

- **Name** from the instance (an AWS instance without a Name tag is named
  by its id). Two instances with one name in one cluster: the second gets
  its instance id appended.
- **Status** from the provider state: running is `active`; pending,
  provisioning and starting are `staged`; stopping, stopped, terminated,
  suspended and deallocated are `offline`; failed is `failed`. Azure's
  network API reports no power state, so an Azure VM found by the
  discovery is `active`.
- **Platform** (AWS `PlatformDetails`), **primary IPv4 / IPv6** (the
  primary private address), a **description** naming the instance size and
  zone (or the Azure resource group).
- **Interfaces** with their MAC when the provider reports one, and their
  private addresses with the prefix length of their subnet, public
  addresses as host addresses (/32). GCP alias ranges are not stored.
- The **link to the cloud resource** (shown on the VM, linked to Cloud
  Visibility).

vCPUs, memory and disk are not reported by the network discovery APIs and
stay empty for cloud VMs (gap).

How the sync treats existing VMs:

- A sync with nothing new changes nothing (no changes, no change log
  entries).
- **A VM a person edited is never overwritten.** Saving a discovered VM,
  or adding, changing or removing one of its interfaces, makes it `manual`;
  from then on the sync only refreshes its link to the cloud resource.
- A discovered VM whose instance is no longer in the account's snapshot is
  set to `offline`, never deleted; it becomes active again if the instance
  comes back. When the cloud account is deleted, its discovered VMs are
  set offline at the next full sync.
- Deleting a discovered VM whose instance still exists brings it back at
  the next sync.
- A cluster the sync created can be renamed, given a group, site or tenant;
  the sync finds it by its key, not its name.

## VMware vSphere sources

An administrator can connect a VMware vCenter, or one ESXi host on its own,
as a source. Plexus signs in with a read-only account and reads the data
centers, clusters, hosts, virtual machines (templates are left out),
datastores and virtual switches. It never changes anything on the server.

Each collection stores what it read with the source, and its clusters,
hosts and virtual machines appear on this page (see
[What a collection puts on this page](#what-a-collection-puts-on-this-page)).
Its hosts, clusters, datastores and virtual machines are tracked for
availability and SLA (see
[Availability of a vSphere source](#availability-of-a-vsphere-source)).
Its ESXi hosts and, for a vCenter, the vCenter itself are on **Software
Versions** with their version and build, their end of general support and
the advisories you enter for them (see
[VMware ESXi and vCenter Server](software-versions.md#vmware-esxi-and-vcenter-server)).
Its hosts are on the map with the switch ports they use (see
[Hosts on the topology map](#hosts-on-the-topology-map)).

### Where it is and what you need

**Topology > Sources > Add Source > VMware vCenter or ESXi host**
(administrators, with the `topology` feature).

| Field | What to enter |
|---|---|
| **Name** | Your name for the source, unique among sources |
| **vCenter or ESXi address** | `https://vcenter.example.com`: https only, the host and an optional port, no path |
| **Username**, **Password** | A dedicated account with the built-in **Read-only** role at the top of the inventory, applied to everything below. The password is stored encrypted and never shown again; leave it blank on an edit to keep it |
| **CA certificate (optional)** | Only when the server's certificate is signed by your own CA: that CA's certificate in PEM form. A private key is refused |
| **vCenter instance ID** | Leave empty. Plexus fills it in when the vCenter first answers and from then on refuses any other server at this address. Clear it after you replace the vCenter. It stays empty for an ESXi host |
| **Auto-collect**, **Interval** | Whether the schedule of the Sources dialog collects it, and its own interval (0 uses the default) |

Plexus always checks the server's certificate against the trusted CAs of
the Plexus host, or against the CA certificate you gave. There is no
option that turns the check off.

Saving another address or another CA certificate needs the password again:
both decide which server receives it. Another address also empties the
instance ID.

### Test, collect, remove

After **Add**, Plexus tests the source and runs the first collection.
**Test Login** on its row repeats the test at any time: it signs in and
reads the names of the hosts and virtual machines, since a sign-in alone
does not show that the account may read the inventory.

| The test says | What to do |
|---|---|
| vSphere rejected the user name or password | Correct them on the source. Plexus tries once, so a wrong password does not lock the account |
| Plexus does not trust the server's TLS certificate | Paste the CA certificate that signed it, or install a certificate for this host name from a trusted CA. The password was not sent |
| The account signed in but lacks a right, or can see no host and no virtual machine | Give the account the Read-only role at the top of the inventory, applied to everything below |
| A different server answers at this address | The vCenter was replaced: clear **vCenter instance ID** if that is expected |

**Collect Now** reads the inventory now; the schedule reads it when its
interval has passed since the last collection, successful or not. A part
the account may not read is a warning on the collection (**partial**), and
the other parts are kept. A collection that cannot sign in, or meets an
untrusted certificate, fails with the same messages as the test.

**Delete** removes the source, its stored password and its collection
history. Its clusters and virtual machines stay on this page; the
discovered machines are set to `offline`. Nothing changes on the server.

**Load Sample > VMware vSphere** adds an invented vCenter with a few
hosts and virtual machines, which appear on this page like those of a real
source. It has no password, so it is never collected.

### What a collection puts on this page

After every stored collection (by hand, on the schedule, or the sample)
Plexus mirrors what it read. A failed sync is logged and never fails the
collection.

| vSphere | Record on this page |
|---|---|
| A cluster, or a standalone host's compute resource | A **cluster** of type `VMware vSphere` (created when missing), named after it, origin `discovered`. When another cluster has the name, the source's name is added in brackets |
| A host that is also an inventory host | A **cluster host** of its cluster |
| A virtual machine (templates are left out) | A **virtual machine**, origin `discovered`, in the cluster of the host it runs on |
| A virtual network adapter | A **VM interface** `vnic-<device key>` with its MAC address and the addresses the guest reports |

For each virtual machine the sync stores:

| Value | From |
|---|---|
| Name | The machine's name. If another machine in the cluster has that name, Plexus adds the first 8 characters of the instance UUID in parentheses. If that name is also taken, Plexus uses the full UUID in parentheses, shortening the name as needed. |
| Status | `active` when powered on, `offline` when powered off or suspended. A machine vCenter has lost contact with (disconnected, orphaned, inaccessible) keeps the status it had |
| Host | The last ESXi host name vSphere reported for the machine in this cluster, even if the host is not in Inventory. **Virtual machines** shows it under **Cluster**. The API returns it as `current_host`, or `null` when unknown |
| vCPUs, memory | The configured virtual CPUs and memory (MB) |
| Disk | The provisioned capacity of its virtual disks, summed and rounded up to whole GiB |
| Platform | The guest operating system the machine is configured for |
| Primary IPv4 / IPv6, interface addresses | What VMware Tools reports while the machine runs. Without running tools the stored addresses stay |

How the sync treats what is there:

- A machine is known by its instance UUID, never by its name, host or
  address. A move updates the host on the same record, even within a
  cluster. If the cluster changes, the old host name is cleared unless
  the collection also identifies the new host.
- A sync with nothing new changes nothing (no changes, no change log
  entries).
- **A VM a person edited is never overwritten.** Saving a discovered VM,
  or adding, changing or removing one of its interfaces, makes it `manual`;
  from then on the sync leaves it alone.
- A discovered VM that a complete collection no longer finds is set to
  `offline`, never deleted; it follows its power state again when it comes
  back. A collection that could not read the virtual machines (a
  **partial** one) sets nothing offline.
- A value a collection did not read is left as it is; it is never stored as
  zero or empty.
- Deleting a discovered VM that still exists brings it back at the next
  collection.
- A cluster is created once. Rename it, give it a group, site or tenant,
  or change its description: the sync finds it by the source's own
  reference and does not write to it again.
- **Hosts are linked, never added.** A vSphere host becomes a cluster host
  only when exactly one inventory host has its name (the full name, or one
  of the two is the short form of the other, as `esx-01` and
  `esx-01.example.com`) or has its name as its address. Otherwise it is
  not linked: add the ESXi host under **Inventory** and the next collection
  links it. The sync writes a link once, and again only when the host moved
  to another cluster. A link you removed is not put back, and a link you
  added yourself is never removed.
- Two machines that report the same instance UUID cannot be told apart and
  are both skipped until one of them has its own.

Not stored (gap): a machine's datastores, its resource pool and whether
an adapter is connected.

### Availability of a vSphere source

Every collection records the state of each host, cluster, datastore and
virtual machine it read. They appear under **Monitoring > Availability & SLA > Integrations**
with the entities of the other sources (hosts and virtual machines as
devices, clusters and datastores as services), with their state changes,
outage history and uptime, and an SLA target can be set on them. A change
to **down** or **degraded** raises an alert, once, and a return to **up**
resolves it. When the host is also an inventory host (matched as described
under **Hosts are linked, never added**), the alert is raised on that host.

| What vSphere reports | State |
|---|---|
| Host connected and powered on | Up; degraded while its overall status is yellow or red |
| Host not responding, or powered off | Down |
| Host in maintenance mode, in standby, or disconnected from vCenter | Unknown |
| Virtual machine powered on and connected | Up; degraded while its overall status is yellow or red |
| Virtual machine powered on whose files cannot be reached or whose configuration is invalid | Down |
| Virtual machine powered off or suspended | Unknown |
| Virtual machine powered on that vCenter has lost (its host is disconnected, or it is orphaned) | Unknown |
| Datastore accessible | Up; degraded while its overall status is yellow or red |
| Datastore not accessible while a host that mounts it is in service or down | Down |
| Datastore not accessible and mounted only by hosts in maintenance mode, in standby or disconnected | Unknown |
| Cluster with a host in service | Up; degraded while its overall status is yellow or red |
| Cluster with no host in service and at least one host down | Down |
| Cluster whose hosts are all in maintenance mode, in standby or disconnected | Unknown |

**Unknown is not an outage.** Time in the unknown state counts neither for
nor against uptime, raises no alert and closes none. So a machine someone
switched off and a host in maintenance mode (also while it restarts) cost
no uptime and breach no SLA target; an entity that was unknown for the
whole SLA window shows **No data**.

**A vCenter that cannot be reached makes nothing look down.** A collection
that fails stores nothing and changes no state: the source shows the
failure. When only a part of the inventory could not be read, what that
part would have reported turns unknown until the next complete read, and
nothing is removed. A host, datastore or machine is removed from tracking
only when a complete collection no longer reports it.

Gaps: a standalone host's compute resource is not tracked apart from its
host; virtual switches, physical adapters and virtual adapters are not
tracked; a datastore in maintenance mode is not told apart (the collection
does not read it); vSphere reports no latency, jitter or loss of a network
path, so those SLA metrics show **No data**; and the state is read at each
collection only (hourly by default), not in between.

### Usage history and alerts of a vSphere source

Every collection also stores what each host, virtual machine and datastore
is using, and keeps its history:

| Of | Values kept |
|---|---|
| A host | CPU used (MHz, and % of all its cores), memory used (MB, and % of its memory), space used on the datastores it mounts (bytes and %), disk latency (ms), network traffic in and out (bits per second) |
| A virtual machine | CPU used (MHz), the memory its host gives it and the memory the guest is using (MB), the space its files take (bytes), disk latency (ms), network traffic in and out (bits per second), the age of its oldest snapshot (days; 0 with no snapshot) |
| A datastore | Capacity, free and used space (bytes), and % used |

Open a host, virtual machine or datastore under
**Monitoring > Availability & SLA > Integrations** to see one chart per
value. A cluster has no values of its own.

**A value that was not read is a gap.** A machine that is switched off and
a host that is not connected have no CPU, memory, latency or traffic; a
percentage needs both the use and the capacity; a host's storage needs the
size of every datastore it mounts. Such a value is stored as "not read",
never as 0: the chart's line breaks at that collection, the day's average
leaves it out, and it raises no alert and resolves none.

**Retention.** Each collection's values are kept for the monitoring
retention (`retention_days`), like raw polls. One row per value and day
(number of readings, average, lowest, highest) is kept for the SLA
retention (`sla_retention_days`, default 400 days).

**Disk latency and network traffic** are read from the server's current
performance values after the inventory: the highest disk latency and the
average traffic of the server's newest sample (20 seconds on most servers),
not an average over the time between two collections. They are read for
connected, powered-on hosts and running machines, for at most 2000 of them
per collection; the others show a gap. A server that keeps no current
values gives gaps. One that refuses these queries gives gaps and a warning
on the source. The rest of the collection is stored as usual.

**Built-in alerts.** Raised once, at the collection that first sees the
value at its level, and resolved by the first collection that reads the
value under it:

| Alert | Raised when | Critical when |
|---|---|---|
| A datastore is filling up | 85% of its capacity is used | 95% |
| A host is short of CPU | It uses 90% of its CPU | 95% |
| A host is short of memory | It uses 90% of its memory | 95% |
| A virtual machine has an old snapshot | Its oldest snapshot is 7 days old | never |

The levels are fixed. An alert of a host that is also an inventory host is
raised on that host. A muted or not monitored entity raises none, and an
alert suppression of the metric holds them back. When the entity is no
longer at the source, or the source is deleted, its alerts are closed
without a recovery notice.

**Alert rules** can use every one of these values: choose a metric named
**vSphere ...** under **Monitoring > Configure > Rules**
([the metric names](monitoring.md#vsphere-rule-metrics)). For another level
than the built-in one, add a rule.

Gaps: the values and their alerts are read at each collection only (hourly
by default), not in between; a datastore shared by several hosts counts in
the storage of each of them; the built-in levels cannot be changed; and the
space a host's own local disks hold outside a datastore is not read.

### API

The source uses the routes of every source, with `provider` `vsphere`
(see the [API reference](api-reference.md)):

```
POST   /api/sources                     {name, provider: "vsphere", base_url, api_key, options: {username, ca_pem}}
PUT    /api/sources/{id}
POST   /api/sources/{id}/validate       {ok, message, reason}
POST   /api/sources/{id}/build
DELETE /api/sources/{id}
POST   /api/sources/sample?provider=vsphere
```

`api_key` is the password. A failed test has `reason` `password`,
`certificate`, `permission`, or empty for any other failure.

## Microsoft Hyper-V servers

A Windows server with the Hyper-V role reports its own virtual machines
through its Windows agent (see
[Windows Server monitoring](windows-server-monitoring.md)). Plexus asks the
server nothing and stores no Windows password: every 5 minutes the agent
reads the server it runs on and sends what it found. Nothing is ever changed
on the server. There is no source to add: enroll the server's agent, and the
report follows. A Windows server without the role says so and gets no
record here.

From the same reports Plexus follows each server, failover cluster, datastore and
virtual machine the way it follows a vSphere source: their
[availability](#availability-of-hyper-v-servers), with uptime, outages, SLA
targets and alerts, their [usage history](#usage-history-and-alerts-of-hyper-v-servers)
and the [version of Windows](#windows-version-of-a-hyper-v-server) each
server runs. Where Windows does not give a value a vSphere source has, the
section says so.

### What a report puts on this page

| Hyper-V | Record on this page |
|---|---|
| A Cluster Shared Volume or a local volume holding VM files on a standalone server | One **datastore** named for its cluster or server and the volume |
| A failover cluster | One **cluster** of type `Microsoft Hyper-V` (created when missing), named after the failover cluster, origin `discovered`, however many of its nodes report. When another cluster has the name, ` (Hyper-V)` is added. Created once: your later changes to its name, group, site, tenant or description stay |
| A server that is in no failover cluster | A **cluster** of its own, named after the server in the inventory |
| The reporting server | A **cluster host**: the inventory host the agent is enrolled for. Never another server, even one the report names |
| A virtual machine | A **virtual machine** in the cluster of the server that runs it, origin `discovered`: its name, status, vCPUs, memory (the startup memory when memory is dynamic) and disk (the capacity of its virtual hard disks, in GiB, rounded up) |
| A network adapter | A **VM interface** named after the adapter's own identity (`nic-1a2b3c4d`), with its label as the description, its MAC address and, while the machine runs and its guest reports them, its addresses. Hyper-V names no primary address, so none is set |

The virtual switches of the server, the count and capacity of its virtual
disks and the nodes of its failover cluster with their state are shown with
the server's agent readings (**Settings > Monitoring > Server agents >
Readings**, or the device's **Overview**).

The rules are those of a vSphere source:

- **A machine is followed by its own identity** (the GUID Hyper-V gives it),
  never by its name or by the server that lists it.
- **Running** is `active`. **Off**, **saved** and **paused** are `offline`:
  the machine stays listed in its place with its values and addresses. A
  machine between two states (starting, stopping) keeps the status it had.
- **A value the agent did not read is left as it is**, never stored as zero
  or empty: a disk whose size Hyper-V does not give, the addresses of a
  machine that is off or has no integration services.
- **Your edits win.** Editing a machine or its interfaces makes it `manual`
  and later reports leave every value alone. Where it runs is still
  followed, so it is never listed twice.
- **Machines are never deleted.** One its server no longer lists is set
  `offline` after three complete reports in a row. A report that failed, was
  cut short or came from an account that is not shown the machines proves
  nothing gone.

### A cluster whose nodes all report

Every node reports only itself, and Plexus puts the reports together.

- **Each machine once.** A machine belongs to the server that holds it.
  When it moves (a live migration, a failover), the destination takes it
  over once the server it left has sent a complete report that no longer
  lists it. Until then the record stays as it is: the machine is never
  listed twice and the last sender does not win. In the short time neither
  server lists it, it is not shown as offline.
- **A node that is down** cannot say that it let its machines go. Another
  node of the same cluster that lists the machine and reports that node as
  down takes it over. Only nodes of the same cluster record are believed.
- **A server that stops reporting** keeps its machines through a short gap.
  Once its last Hyper-V report is more than 15 minutes old, another server
  takes over a machine if it lists it in a complete report no more than
  15 minutes old. This also applies when the cluster still shows the old
  server as up or the server stands alone.
- **A moved machine keeps its record**: the same entry, interfaces and
  comments, in the cluster of the server that runs it now.
- **Enroll every node.** The machines of a node without an agent are not
  listed while they run there.

A server joins the record of a failover cluster other servers are already in
only when one of them and the newcomer name each other as nodes. Plexus
compares the node names Windows reports with the inventory names of the
servers (the full name, or the short name against a full one). A server the
others do not name is listed on its own and its agent readings say so:
give each node its Windows computer name in the inventory.

### Hyper-V storage

Update Plexus first, then install Windows agent **0.9.0** or later. Open
**Virtualization > Datastores** to see each volume's state, capacity, free
space and space used (bytes and percent). **History** opens its measurements,
uptime, outages and alerts. An older agent continues to report its machines
without adding storage readings.

- On a failover cluster, the agent lists Cluster Shared Volumes. A volume
  listed by several nodes appears once. The newest report listing it supplies
  the reading, so a missing size is never filled in from another node.
- On a standalone server the agent matches current VM configuration folders
  and virtual hard disk paths to local fixed volumes. It counts a volume once
  even if several machines use it. Network shares, checkpoint-only disks and
  unrelated volumes are excluded. The numbers cover the **whole volume**,
  including files outside Hyper-V.
- A failed list makes previously known volumes **Unknown** until a node reads
  them again. Missing space readings leave gaps. A report without a storage
  section leaves the last reading in place until it is 15 minutes old.
  An older report from another node cannot reverse a newer state. Only a
  newer complete list can remove a volume. The report holds up to 256 volumes.

### Availability of Hyper-V servers

Every Hyper-V server that reports, every failover cluster, datastore and virtual
machine appears under **Monitoring > Availability & SLA > Integrations**,
source **Microsoft Hyper-V** (servers and virtual machines as devices,
failover clusters and datastores as services), with its state changes, outage history and
uptime, and an SLA target can be set on it. A change to **down** or
**degraded** raises an alert, once, and a return to **up** resolves it. A
server's alert is raised on its inventory host. All servers are one source:
a machine keeps its history when it moves from one server to another.

The states are worked out once a minute from the latest report of every
server:

| What the reports say | State |
|---|---|
| Server whose report is current | Up; degraded while a virtual switch of it is degraded or failed, or while its failover cluster has it down although it reports |
| Server with no report for 15 minutes that another node of its failover cluster, in a current report, has down | Down |
| Server with no report for 15 minutes otherwise | Unknown |
| Server paused in its failover cluster (drained), or whose Hyper-V could not be read | Unknown |
| Virtual machine running | Up; degraded while Hyper-V gives its health as degraded |
| Virtual machine running whose health Hyper-V gives as failed | Down |
| Virtual machine paused whose health Hyper-V gives as failed (Hyper-V pauses a machine that cannot go on, for example when its storage is full) | Down |
| Virtual machine off | Down |
| Virtual machine saved, or paused without failed health | Unknown |
| Virtual machine starting, stopping or saving | Unknown |
| Virtual machine whose server has no current report, could not read its machines, or does not list it | Unknown |
| Failover cluster with every node up, or with nodes paused or joining and at least one up | Up |
| Failover cluster with a node down and a node up | Degraded |
| Failover cluster with no node up and at least one down | Down |
| Failover cluster none of whose servers has a current report that read it, or whose reports disagree about every node | Unknown |
| Volume online, or a local volume with readable space and no status from Windows | Up |
| Cluster Shared Volume with redirected access, or a degraded local volume | Degraded |
| Cluster reports no access to a volume, or Windows reports a local volume failure | Down |
| Volume in maintenance, state unreadable or no current report | Unknown |

**Off counts as downtime.** When the server reports a machine as off and
then running again in good health, **History** shows one outage with its
start and end times. Repeated off reports do not restart the outage.
Hyper-V does not say why the machine is off, so planned shutdowns also
count against uptime and SLA targets.

**Unknown is not an outage.** Time in the unknown state counts neither for
nor against uptime, raises no alert and closes none. An entity that was
unknown for the whole SLA window shows **No data**.

**An agent that stops makes nothing look down.** A server whose report is
older than 15 minutes (three reports) turns unknown together with the
machines it holds, with no alert: the agent's own alert, **No server agent
heartbeat**, says that it stopped. The server is down only on the word of
another node of its cluster, and the machines of a lost node stay unknown
until a server lists them again: the cluster restarts them elsewhere, so
they are not known to have stopped. A list of machines that failed or was
cut short changes no machine to down.

**A machine is one entity whichever server lists it.** Its state is the one
its current server gives; being moved changes nothing. A machine is removed
from tracking when its server has read its machines in full three times
without it and no other server lists it; a server when its agent is revoked
or the server no longer has the Hyper-V role. Their open alerts are then
closed without a recovery notice.

Gaps, where Windows does not give what vSphere does:

- **A stopped server or a stopped cluster is not seen from inside.** A
  server on its own that goes down only stops reporting, which is unknown;
  its inventory host's own monitoring (ping, SNMP, the agent heartbeat) is
  what alerts. A failover cluster whose nodes all stop is unknown, not down.
- Only the health reading distinguishes a machine Hyper-V paused because
  it failed from one a person paused.
- An agent older than this feature sends no health: a running machine is
  then up, never down or degraded. Update the agent (version 0.7.0).
- Virtual switches are not tracked on their own (a switch that is not
  healthy degrades its server); adapters and individual virtual disks are not tracked.
- Hyper-V reports no latency, jitter or loss of a network path, so those SLA
  metrics show **No data**.
- The state is as old as the last report (5 minutes) plus the pass (1
  minute), not live.
- A server on its own has no cluster entity, as a standalone vSphere host
  has none.

### Usage history and alerts of Hyper-V servers

Each report also stores what the server, its running machines and its datastores use, and
keeps the history:

| Of | Values kept |
|---|---|
| A server | CPU used and memory used (%, of Windows itself, from the same agent's health report), the number of its machines that run, the memory assigned to them (MB) |
| A virtual machine | CPU used (%, the mean load of its virtual processors), the memory Hyper-V has assigned to it now (MB; with dynamic memory this moves, and it is not the startup memory) |
| A datastore | Capacity, free and used space (bytes), and % used. Used space needs both capacity and free space |

Open a server, machine or datastore under **Monitoring > Availability & SLA >
Integrations** to see a chart per value. A value that was not read is a gap
in the chart, never a zero: a machine that does not run has none, a server
whose machine list failed or was cut has no count, and the memory assigned
on a server is known only when every running machine gave its own. A report
is stored once; a server that did not report adds nothing. The values age
out like those of a vSphere source.

The built-in alerts have the same levels as vSphere:

| Alert | Warning | Critical |
|---|---|---|
| A server is short of CPU | 90% | 95% |
| A server is short of memory | 90% | 95% |
| A datastore is filling up | 85% used | 95% used |

The server alerts belong to the inventory host. The space alert belongs to
the datastore, independently of the agent's monitored filesystem alert on
the host. Alerts rise to critical at the
critical level, and are resolved with a recovery notice by the first report
that reads the value back under its level. A value that was not read raises
nothing and resolves nothing. A mute, a not monitored rule or an alert
suppression of the metric holds them back.

**Alert rules** can use every one of these values: choose a metric named
**Hyper-V ...** under **Monitoring > Configure > Rules**
([the metric names](monitoring.md#hyper-v-rule-metrics)). For a busy
machine, or another level than the built-in one, add a rule.

Gaps, where Windows does not give what vSphere does: a machine's disk
latency, its network traffic, the memory its guest is using and the space
its files take; the age of a checkpoint; a server's storage as one value
(its volumes are monitored by the agent, with the alert **A monitored
filesystem is ... full**, and are charted on the host). A machine with
several memory devices reports no assigned memory. A failover cluster has no
values of its own. The built-in levels cannot be changed.

### Windows version of a Hyper-V server

Each Hyper-V server is listed under **Software Versions** (source
**Microsoft Hyper-V**, platform **Windows Server**) with the version of
Windows its agent reports, its version history and its end of support; see
[Windows Server on a Hyper-V server](software-versions.md#windows-server-on-a-hyper-v-server).
Hyper-V has no version of its own: it is part of Windows. Virtual machines
are not listed, because what runs in a guest is not read.

### What the agent needs on the server

The service runs as a restricted Windows service, not as an administrator.
It needs local WMI read access to `root\virtualization\v2`, `Win32_Volume`
in `root\cimv2` for space and, on a cluster node, `root\MSCluster` including
`MSCluster_ClusterSharedVolume`. An administrator of the server grants it; see
[the agent's guide](../deploy/windows/server-agent/README.md#hyper-v).
Without access to Hyper-V itself the readings say **The agent could not read
Hyper-V on this server**. A failed volume read does not stop machine reporting.

## Hosts on the topology map

The hosts of every vSphere source and every Hyper-V server that reports are
on the **Topology** map, in the view of all groups. A host that is an
inventory device is that device's node. Any other host gets a node of its
own, shown as a server that is not in the inventory. It replaces an unknown
neighbor when a switch identifies the host by a unique name or by the MAC
address of one of its adapters. A vSphere host is matched to an inventory
device by its name or address, as under
[What a collection puts on this page](#what-a-collection-puts-on-this-page).

If switches report the same short name at several IP addresses, the map
keeps a separate neighbor and its switch links for each address. The host
can appear alongside those neighbors because its name alone cannot tell
Plexus which links belong to it.

Click a host. Its panel has a **Virtualization** section with:

- **Networks**: the virtual switches on the host. A standard vSphere switch
  lists the physical adapters it goes out on (`vmnic0`); a distributed
  switch and a Hyper-V switch list none, because Plexus does not read them.
- **Virtual machines**: each machine on the host with its state and the
  addresses its guest reports. A Hyper-V machine is listed on the server
  that holds it.

A list the source could not read says so; it is never shown as empty.

### Links to switch ports

A link between a host and a switch port comes from what the two report.
The host reports its name, the MAC addresses of its physical adapters
(vSphere) and those of its virtual machines. The switch reports its CDP or
LLDP neighbors and its MAC address table. Click a link to see which it is:

| Mark | Evidence |
|---|---|
| **Certain** | A CDP or LLDP neighbor table names the host on the port, by its name or by the MAC address of one of its adapters. The host's adapter is named when the host reports one by that name or address. |
| **Not certain** | Only the switch's MAC address table places the host on the port: the switch learned there the address of one of the host's adapters, or of virtual machines the host runs. The line is dotted and says which it was. |

A link that is not certain fits a cable between the two, and also a switch
in between that Plexus does not read. Plexus draws none for a port that
shows the addresses of more than one host or that already has a link to
another device: that port is an uplink. An address two hosts report places
neither.

If a switch reports **more than 20 MAC address entries on one port** in a
single poll, Plexus treats that port as an uplink even when every address
belongs to a virtual machine on the same host. Plexus saves the entries in
the MAC address table but skips them in the location history. Those
sightings alone produce no **Not certain** link. A link from an earlier
poll can still appear, and CDP or LLDP can still confirm the connection.

What is not shown: which network a virtual machine is on, port groups and
their VLANs, and the physical adapters of a Hyper-V server. Plexus does not
ask a vSphere host which switch it hears on its adapters, so only the
switch's neighbor table makes a link certain. The exported HTML map shows a
host that is not in the inventory as a discovered neighbor, without its
machines. A link appears
after the switch has been read: turn on CDP or LLDP on the host's virtual
switch for a certain one, and MAC tracking for the others. A user limited to
some inventory groups sees no source data on the map, so none of this.

A [path trace](path-trace.md#picking-the-ends) can start or end at a virtual
machine and names the host it runs on.

## API

All under `/api/virtualization`; see [API reference](api-reference.md#virtualization).
