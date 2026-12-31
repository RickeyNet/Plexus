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

The page has four tabs: **Virtual machines**, **Clusters**, **Cluster
types** and **Cluster groups**. A VM's detail panel lists its interfaces
and addresses, links to its cluster and to the cloud resource it mirrors,
and shows its change log; a cluster's lists its hypervisor hosts and VMs.
The device page of a host that is a cluster member says which clusters it
is a hypervisor of.

## Who can use it

| Action | Needs |
|---|---|
| See clusters, VMs, types and groups | The `virtualization` feature |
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
**It is not drawn on the map** (gap).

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
| Name | The machine's name. Two machines with one name in a cluster: the second is stored as `name (<first 8 characters of its instance UUID>)` |
| Status | `active` when powered on, `offline` when powered off or suspended. A machine vCenter has lost contact with (disconnected, orphaned, inaccessible) keeps the status it had |
| vCPUs, memory | The configured virtual CPUs and memory (MB) |
| Disk | The provisioned capacity of its virtual disks, summed and rounded up to whole GiB |
| Platform | The guest operating system the machine is configured for |
| Primary IPv4 / IPv6, interface addresses | What VMware Tools reports while the machine runs. Without running tools the stored addresses stay |

How the sync treats what is there:

- A machine is known by its instance UUID, never by its name, host or
  address. A machine that moved to another host stays the same record; when
  the host is in another cluster, the record moves to that cluster.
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

Not stored (gap): the host a machine runs on, its datastores, its resource
pool and whether an adapter is connected.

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

## API

All under `/api/virtualization`; see [API reference](api-reference.md#virtualization).
