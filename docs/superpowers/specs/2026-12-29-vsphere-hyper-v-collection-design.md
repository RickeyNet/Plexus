# Collecting VMware vSphere and Microsoft Hyper-V

Design, 29 December 2026. A person opens **Assets > Virtualization** and sees
one VM, its current host, when it moved, and how long it has been running.
If they changed its record, they see the reported values beside their own.
An unavailable collector must be distinguishable from a stopped VM.

Plexus reads vSphere inventory through vCenter 8 or directly from a single
ESXi host. It collects the data centers, clusters, standalone compute
resources, hosts, virtual machines, datastores and virtual switches the
source reports. Virtual switches include standard and distributed switches.

For Hyper-V, this proposal targets Windows Server 2019, 2022 and 2025 hosts
running the Windows server agent. Collection is read-only for both providers:
no guest login, configuration writes, snapshots of guest disks or migration
commands.

The links below identify the vendor contracts. Intervals, budgets, keys in
Plexus, state translations and reconciliation rules are design decisions,
not vendor guarantees. A missing capability is reported as such.

## Collection contract

| When (proposed defaults) | vSphere, pulled by Plexus | Hyper-V, pushed by each agent |
|---|---|---|
| On enable, then every 15 minutes | Full inventory, membership, placement, configuration, guest addresses, versions and all fast fields | Local inventory, current settings, adapters, addresses, host OS, optional cluster membership and all fast fields |
| Every 60 seconds between full reads | Existing host, cluster and VM states, VM identity, host reference and quick statistics | Local host, switch and VM states, VM presence, CPU and allocation, optional cluster/node states; existing host health continues independently |
| Every 5 minutes | Physical link state and VM adapter connection; optional selected network and disk rates | Physical adapter media state; no guest traffic estimate |
| Every 30 minutes | — | Optional Windows update assessment, independent of inventory |
| Daily and on demand | Import available security notices and build tables; recompute matches | Reassess retained, fresh per-host update evidence; never turn yesterday's result into a fresh scan |

Full reads include link state. Coalesce coincident work; manual refresh joins
the running scan. A Hyper-V refresh shows the last receipt and next expected
push; it cannot cause remote execution. Show last attempt, last complete
inventory, age and error per section, counts read/skipped and next retry.
Keep expensive optional work out of the minute deadline.

## vSphere: one read-only vCenter source

1. Use a dedicated vCenter-local account and the built-in **Read-only** role.
   Give it visibility at the root and propagate only over the intended
   inventory, covering compute, pools and VM folders. Check expected hosts
   and VMs, including a second page, during setup. Child permissions can
   override inheritance; a successful login does not prove completeness.
   Through 8.0.2, continuation can require root Read even with folder rights;
   use non-propagating root Read-only for that case. See Broadcom on the
   [role](https://knowledge.broadcom.com/external/article/417071),
   [inheritance](https://knowledge.broadcom.com/external/article/380445)
   and [pagination](https://knowledge.broadcom.com/external/article/401375).
2. Admins configure an HTTPS origin and an encrypted service credential.
   Reuse `validate_https_host` and `guard_api_host` in
   `netcontrol/integrations/http_common.py`, verify the certificate and
   hostname against a trusted CA, refuse redirects, and never log credentials,
   sessions or SOAP bodies. Use the [SOAP service at `/sdk`](https://knowledge.broadcom.com/external/article/342938),
   not a REST inventory path. Call [ServiceInstance.RetrieveServiceContent](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ServiceInstance.html).
   From [ServiceContent](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ServiceInstanceContent.html)
   take `sessionManager`, `viewManager`, `rootFolder`, `propertyCollector`,
   optional `perfManager` and `about`. Require
   [AboutInfo](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.AboutInfo.html)
   `apiType = VirtualCenter`; record `instanceUuid`, `apiVersion`, `name`,
   `version`, `build`. Pin the instance UUID on first confirmation. Missing
   identity, missing view manager or a different server behind the URL
   stops reconciliation. An absent performance manager disables only I/O.
   Use [SessionManager.Login(userName, password)](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.SessionManager.html)
   and keep the authenticated session in memory for the pass.
3. Call [ViewManager.CreateContainerView](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.view.ViewManager.html)
   with `container=rootFolder`, `recursive=true`, `type` listing
   `ClusterComputeResource`, `ComputeResource`, `ResourcePool`, `HostSystem`
   and `VirtualMachine`. Traverse the [ContainerView](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.view.ContainerView.html)
   inherited [view](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.view.ManagedObjectView.html)
   references. Use [PropertyCollector.RetrievePropertiesEx](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.html):
   `specSet` contains a [filter](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.FilterSpec.html)
   with `objectSet` ([obj](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.ObjectSpec.html)
   = view reference, `skip=true`, `selectSet` = [traversal](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.TraversalSpec.html)
   `type=ContainerView`, `path=view`, `skip=false`) and `propSet` of
   [type, all=false, pathSet](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.PropertySpec.html)
   for the projections below. Request containing arrays once; select only
   the named members locally. Never persist the full device/config objects.
4. Start with [options.maxObjects](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.RetrieveOptions.html)
   = 100. Consume [objects and token](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.RetrieveResult.html)
   until no token, even after a short page. Read [obj, propSet, missingSet](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.query.PropertyCollector.ObjectContent.html)
   and [name, val](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.DynamicProperty.html).
   Track property faults separately from absent optional values. Use
   `ContinueRetrievePropertiesEx(token)` once per token, same collector
   and session. On abandonment call `CancelRetrievePropertiesEx` for an
   outstanding unused token. Never replay an ambiguously consumed token.
   In cleanup attempt [DestroyView](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.view.View.html)
   then `Logout` even on failure. A lost session requires a new traversal.

### Inventory and fast projections

| Object and reference | Properties to keep and their meaning |
|---|---|
| [ManagedEntity](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ManagedEntity.html), [managed reference](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vmodl.ManagedObjectReference.html) | Typed reference, `name`, `overallStatus` (fast). Keep references opaque and local to this vCenter. |
| [ClusterComputeResource](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ClusterComputeResource.html), [ComputeResource](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ComputeResource.html) | `host[]` gives membership. A standalone compute resource gets a one-host Plexus cluster marked standalone. Deduplicate references returned through the base and derived types. |
| [HostSystem](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.HostSystem.html) | [runtime](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.RuntimeInfo.html) `connectionState`, `powerState`, `inMaintenanceMode` (fast). [summary](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.Summary.html) → [hardware.uuid](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.Summary.HardwareSummary.html) (BIOS identity, corroboration only), [config.product](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.Summary.ConfigSummary.html) → `AboutInfo.name/version/build`. [config.network](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.ConfigInfo.html) → [pnic[]](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.NetworkInfo.html) → [key, device, linkSpeed](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.PhysicalNic.html). |
| [VirtualMachine](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.VirtualMachine.html) | [runtime](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.RuntimeInfo.html) `host`, `powerState`, `connectionState` (fast). Join host to compute membership. Independently join `resourcePool` to [ResourcePool.owner](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ResourcePool.html) for cluster placement, including unassigned powered-off VMs. Null host is allowed; inconsistent joins wait for another full observation. |
| [VM config](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.ConfigInfo.html) | `instanceUuid`, `template`, `guestFullName` (configured platform, not observed guest version), [hardware](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.VirtualHardware.html) `numCPU`, `memoryMB`, `device[]`. Exclude templates; absent config cannot prove a new VM's identity. Sum [VirtualDisk.capacityInBytes](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualDisk.html) only over the current disk devices. |
| VM NIC and guest | [VirtualEthernetCard.macAddress](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualEthernetCard.html), [VirtualDevice.key and connectable](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualDevice.html), [connected](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualDevice.ConnectInfo.html) while running. Accept [guest.ipAddress and guest.net](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.GuestInfo.html) only while powered on with `toolsRunningStatus` [guestToolsRunning](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.GuestInfo.ToolsRunningStatus.html). Match [deviceConfigId](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.GuestInfo.NicInfo.html) to device key; take `ipConfig` → [ipAddress[]](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.net.IpConfigInfo.html) → [ipAddress, prefixLength](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.net.IpConfigInfo.IpAddress.html). Only the reported primary sets the matching IP family. Tools can leave last-known data; missing Tools never withdraws addresses. |

## Hyper-V: the agent reads its own host

Extend `deploy/windows/server-agent/PlexusServerAgent.psm1` behind a local
opt-in and server-side enrollment permission. Today `Send-PlexusReport.ps1`
can run a health loop; the [Windows agent design](2026-12-29-windows-server-agent-design.md)
describes additional work, not an installed service or an implemented Windows
posture feed. **Plexus stores no Windows password.** No remote CIM, WinRM,
domain credential, guest credential, inbound listener or commands in replies.

Use a dedicated local task identity, with the Windows agent's protected task
SID access to its configuration and machine-DPAPI token file. Request only
local [Enable Account / WBEM_ENABLE](https://learn.microsoft.com/en-us/windows/win32/wmisdk/namespace-access-rights-constants)
on each required namespace. Verify effective rights, including inherited
[defaults](https://learn.microsoft.com/en-us/windows/win32/wmisdk/access-to-wmi-namespaces);
exclude remote, write and method rights on the virtualization namespace.
Use the same identity for the setup probe and ongoing reads. **Access gap:**
namespace read permission does not establish that the provider will return
all VMs. [Hyper-V Administrators grants full control](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/manage/understand-security-groups#hyper-v-administrators).
Do not add the agent to that group or run it as an administrator. Gate each
OS/provider combination on comparing a local read-only enumeration with
known inventory under the intended account. If denied, filtered, empty
without confirmation or not demonstrably read-only, show unavailable for
that section. Keep health running. No supported read-only deployment is
claimed until that check succeeds.

Extend `Invoke-PlexusCim` for an allow-listed namespace and projection.
Use local [Get-CimInstance -Namespace -ClassName -Property -OperationTimeoutSec](https://learn.microsoft.com/en-us/powershell/module/cimcmdlets/get-ciminstance?view=powershell-5.1)
with no remote target. Enumerate each class in bulk, including associations.
Join CIM references locally by class and key, never by splitting an opaque
identifier, display name, array order across calls or MAC. Discard unrelated
instances. Unless specified, these are [root\virtualization\v2](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/refactor-wmi-v1-to-wmi-v2)
classes with the `Msvm_` prefix:

| Class or relation | Read and use |
|---|---|
| [ComputerSystem](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-computersystem) | `Caption` separates `Hosting Computer System` from `Virtual Machine`. `ElementName` is the label; VM `Name` is its GUID. Read `EnabledState`, `HealthState`, `OperationalStatus[]` each minute. VM `OnTimeInMilliseconds` is elapsed running time since turn-on/reset/restore, not SLA history. The host identity comes from enrollment. |
| [SettingsDefineState](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-settingsdefinestate) | `ManagedElement` → `SettingData` selects the current [VirtualSystemSettingData](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-virtualsystemsettingdata) (`InstanceID`, `VirtualSystemType`, `Version`). Require `Microsoft:Hyper-V:System:Realized`; planned and snapshot settings must never multiply inventory. `Version` is VM configuration version only. |
| [VirtualSystemSettingDataComponent](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-virtualsystemsettingdatacomponent) | `GroupComponent` → `PartComponent`, keyed by settings `InstanceID`. [ProcessorSettingData.VirtualQuantity](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-processorsettingdata) gives cores. [MemorySettingData](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-memorysettingdata) `VirtualQuantity` with `VirtualQuantityUnits = byte * 2^20` gives configured MB; when `DynamicMemoryEnabled`, label this startup RAM. |
| [StorageAllocationSettingData](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-storageallocationsettingdata) | Only current components with `ResourceType=31` and `ResourceSubType=Microsoft:Hyper-V:Virtual Hard Disk`: `VirtualQuantity × VirtualResourceBlockSize` bytes for confirmed fixed-size blocks. Reject zero and the documented unknown/not-applicable sentinel `1`, variable block sizes, incomplete joins and ambiguous disk sets. No file names, filesystem usage, snapshots or inferred pass-through capacity. |
| [SyntheticEthernetPortSettingData](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-syntheticethernetportsettingdata) and [EmulatedEthernetPortSettingData](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-emulatedethernetportsettingdata) | Current components: `InstanceID`, `ElementName`, `Address` if a valid MAC. [SettingDataComponent](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-settingdatacomponent) `GroupComponent` (port settings) → `PartComponent` ([GuestNetworkAdapterConfiguration](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-guestnetworkadapterconfiguration) `InstanceID`). Pair `IPAddresses[]` and `Subnets[]` by index only on equal lengths and valid, unambiguous prefixes/masks. No primary flag here; leave both primaries unset. Missing guest data is unknown. |
| [VirtualEthernetSwitch](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-virtualethernetswitch) and [MSFT_NetAdapter](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/legacy/hh968170(v=vs.85)) | Switch `Name`, `ElementName`, `HealthState`. Separately in `root\StandardCimv2` take `HardwareInterface=true`, `InterfaceGuid`, `MediaConnectState`. No inferred switch-to-physical-port wiring. |
| Optional `root\MSCluster` on enrolled cluster nodes | [MSCluster_Cluster](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/cluswmi/mscluster-cluster) `Name`, `Status`; [MSCluster_ClusterToNode](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/cluswmi/mscluster-clustertonode) `Antecedent` → `Dependent`; [MSCluster_Node](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/cluswmi/mscluster-node) `Name`, `NodeInstanceID`, `State`. These are archived contracts: capability-check separately. Admin binds a cluster to a Plexus ID and its reporters. Confirm membership against that binding; one host cannot enroll peers, transfer ownership or change their records. Missing provider is not evidence of a standalone host. |
| `root\cimv2` [Win32_OperatingSystem](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-operatingsystem) | Reuse `Get-PlexusOperatingSystem`; `Caption`, `OperatingSystemSKU`, `Version`, `BuildNumber` identify the host OS. Caption can be localized. |

### Delivery and limits

Today `netcontrol/server_agent_protocol.py`, `netcontrol/routes/server_agents.py`
and `routes/db/server_agents.py` accept strict v1 health/posture reports over
HTTPS at `/api/server-agent/v1/report`, with a 4 MiB body limit and separate
20 s / 900 s minimum intervals. Extra fields are forbidden. Do not append
VMs to health or route a new kind through the posture fallback.

Add a separately versioned virtualization upload using the same HTTPS,
bearer digest, revocation and body checks. Ship the receiver first. Bind
the credential to exactly one inventory host and admin-selected collection
domain; derive both server-side. No caller-provided Plexus IDs, timestamps
for SLA, executable content or raw CIM objects. Health remains independent,
including its heartbeat. Old peers continue health only.

Proposed wire protocol: open a scan for one section; server issues a
monotonic generation and expiring upload ID for that enrollment and settings
revision. Stage numbered chunks (at most 1 MiB and 200 rows each, 64 MiB
total per generation, bounded strings and arrays), then a final manifest
with expected chunk and row counts and section outcomes. Rate-limit by
host and bytes independently of health. Accept identical retries once;
reject conflicting duplicates, gaps, expired, superseded or cross-host
chunks. Recheck token, permission and revision at commit. Use server receipt
times, reject over-deadline scans, never replay a disk backlog as live.
On rotation, cancellation or restart abandon unfinished generations and
expire staging. No snapshot, transition or deletion from an incomplete set.

Microsoft lists [1,024 running VMs per Windows Server 2025 host](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/maximum-scale-limits).
That is not a bound on registered VMs, adapters or bytes. Stream bounded
class projections and index joins; isolate a timed-out reader from health,
report truncation and retry a fresh scan with a longer configured period.
No universal WMI request rate is assumed. For vCenter use one session and
one in-flight request per source. [8.0 U3 shares a default 3,000 sessions](https://knowledge.broadcom.com/external/article/375546)
across SOAP and vAPI; that is neither a per-client allowance nor a request
rate. [Exhaustion can return 503](https://knowledge.broadcom.com/external/article/422625).
Pace requests, stagger sources and impose a global concurrency cap. Budget
20 s per call and one period per scan; on transient failures back off with
jitter, respect retry guidance, reduce page/batch size and defer optional
performance first. Stop on certificate or credential failures. No overlapping
or catch-up scans. Surface sustained budget overruns, not a partial success.

For one vCenter, a full scan has a 15-minute budget at the defaults. It
replaces the coincident state read. Skip minute reads while it runs and
resume at the next scheduled tick. The scan does not pause the three-minute
expiry clock for host, cluster or VM state (see [Availability and SLA](#availability-and-sla)).

## One identity, two views of the data

Use the existing [Virtualization model](../../virtualization.md), validators in
`netcontrol/virtualization.py`, routes in `netcontrol/routes/virtualization.py`
and queries in `routes/db/virtualization.py`. Migration `0100_add_virtualization`
has cluster membership but no current host on a VM. Add a source binding,
last observed values, freshness and placement history alongside the records.
Keep `cloud_key` and `cloud_resource_uid` empty and cloud foreign keys null:
`list_cloud_virtual_machines(None)` treats a nonempty UID without an account
as a vanished cloud instance.

| Record | Identity and write policy |
|---|---|
| Source | Immutable Plexus source ID (`org_ref` for monitoring). One pinned vCenter instance or one admin-defined Hyper-V migration domain with explicitly enrolled hosts. A domain may span clusters and standalone hosts within one trust boundary. Reject overlapping bindings. |
| `cluster_types`, `cluster_groups`, `clusters` | Select or create a type per provider, never take over a same-name catalog entry. Use vCenter typed compute reference or confirmed Hyper-V cluster binding; standalone Hyper-V gets an explicitly configured single-host cluster. Set `origin=discovered` on new clusters. Seed name and type once; leave subsequent edits, group, site, tenant, description and comments to people. An unplaced VM waits in observations. |
| `cluster_hosts` | Record observed host identity separately (vCenter host reference or enrolled host). Link only confirmed inventory hosts, never match on name/IP alone or invent an SSH device. Track which membership pairs the importer created. Preserve existing/manual links and remember manual removals. Only retire an importer-owned link on confirmed reassignment or explicit removal. |
| `virtual_machines` | Unique binding `(provider, source, VM identity)` → one VM ID. Identity is `config.instanceUuid` or VM `Name` GUID, never host, cluster, display name or IP. Write observed name, `cluster_id`, mapped `status`, `vcpus`, `memory_mb`, `disk_gb`, available `platform` and primary addresses only on discovered records. Disk is provisioned capacity: sum bytes first, round up once in units of 2³⁰ bytes, label the convention. Leave role, tenant, comments and description alone. |
| `vm_interfaces`, `vm_interface_addresses` | Bind by VM plus device key or adapter class and `InstanceID`. Generate stable interface names from the binding if labels repeat or are missing. Store validated `mac_address` and deduplicated CIDRs. No inferred MTU, VLAN, VRF, mode or administrative state; distinguish the existing `enabled` default from observed link state. Reconcile only complete, authoritative sets. A removed [device key can be recycled](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.device.VirtualDevice.html): retire the old binding before reuse; quarantine ambiguous replacements. |

Reserve unique names case-insensitively (global cluster, per-cluster VM,
per-VM interface). On collision use a deterministic short binding suffix,
truncate the stem within the validator limit and retry unique conflicts.
Never adopt a manual/cloud row by label. Missing/duplicate identifiers,
changed BIOS identity under a host reference, conflicting parents and
out-of-range values surface as conflicts. Omitted data is never a zero,
empty replacement list or instruction to clear a field.

**Human edits win.** As with cloud sync, saving a VM or adding, editing or
removing an interface/address makes the entire VM `manual`. Make those
operations atomic with the origin change. Both paths lock the same parent,
recheck revision and origin before child writes, and commit changes together.
A stale form gets a conflict and a reload; a scan that loses the race updates
only observations and history, including actual host and cluster. Do not
change even manual status or placement. Existing records without bindings
stay untouched. Explicit linking previews differences and keeps manual
ownership. Returning to discovery requires a fresh preview, confirmation
and revision check; cancellation changes nothing. Tombstone explicit deletes
for these sources until reimport is requested. Audit real changes and publish
the existing change-log/webhook events once, never on an unchanged scan.

### Moves and incomplete reads

- **vMotion:** compare successive `runtime.host` references on the same VM.
  Resolve the destination against membership; a pool/host disagreement
  triggers reconciliation. A null host is unassigned or unknown, not a move.
  A confirmed cluster change updates only the discovered VM's cluster FK
  after the name and scope checks. No delete/recreate.
- **Live migration:** compare local sightings in the same Hyper-V domain.
  `OperationalStatus[1]=32774` is a migration hint, not a destination.
  Require a fresh complete negative from the previous reporter after the
  first destination sighting and a subsequent sole positive at destination.
  Count absence only in a verified, unchanged enumeration scope. Compare
  non-overlapping server upload windows, not clocks on different machines.
  During overlap, gaps, conflicting cluster reports or an unreachable former
  host, hold last confirmed placement as stale/pending. Do not count two
  machines, infer a power-off, or let the latest sender win. While ownership
  is disputed, withhold metrics and use unknown for conflicting VM states.
  A late off-state from the old host cannot override a running destination.
  Persistent collisions need review. A changed GUID, cross-domain or cross-vCenter
  move needs explicit reconciliation; continuity cannot be inferred.
- Record old/new host, old/new cluster, observation interval and generation
  once per accepted change. Preserve the VM ID, interface bindings where
  identity survives, metrics, open alerts and SLA key. Samples are observations,
  not exact event times; moves entirely between reads can be missed.
- On missing data retain last-known inventory with age. Two complete misses
  across the relevant scope flag a record for review, never automatic
  deletion or `offline`. A failed page, lost permission, missing agent,
  narrowed filter or changed enrollment cannot count as evidence of removal.
  Disable/revoke stops collection, expires freshness and preserves history.
- Serialize commits by source with a revision fence. Stage outside the
  transaction, then publish the complete generation, changed bindings and
  durable work for monitoring/software atomically. Resume committed work
  in observation order after restart, deduplicated by generation and entity;
  discard stale runs. No replay of alerts or duplicate metric sums.

Source setup, scope changes, bindings and credential rotation require an
admin. Preserve `virtualization` and `virtualization.write` plus object scope
on lists, parent/child reads, edits and both ends of a move. Check observed
placement as well as the saved record before showing links or history.
Hold cross-tenant or scope-expanding reassignment for review. Filter metrics,
software, search and alerts server-side too; hostless monitoring data stays
unrestricted-user only. Out-of-scope IDs look absent. Sample sources use a
separate namespace and cannot overwrite live data.

## Availability and SLA

Use observations, never editable inventory status, as the monitoring input.
These are Plexus policies for the documented values. Unknown, stale,
unrecognized or inconsistent evidence is `unknown` unless an independent
definitive state below applies. Keep raw reason and observation time.

| Entity | State rule |
|---|---|
| vCenter source | A completed authenticated read proves API access only. Expose collection health separately. Gap: no appliance health state from `AboutInfo`; failures are not proof of a vCenter or fleet outage. |
| vSphere cluster | [overallStatus](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ManagedEntity.Status.html): `green` up, `yellow` or `red` degraded, `gray` unknown. Alarms do not prove the cluster stopped serving. Standalone grouping has no independent SLA. |
| ESXi | [Connection](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.HostSystem.ConnectionState.html) first: `notResponding` down for management reachability, deliberate `disconnected` unknown. When connected, [power](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.HostSystem.PowerState.html) `poweredOff` or `standBy` → down for serving compute, not proof of physical power loss. `poweredOn` and in maintenance or yellow/red → degraded; `poweredOn`, out of maintenance and green → up. |
| vSphere VM | Require [connection](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.VirtualMachine.ConnectionState.html) `connected`; `disconnected`, `inaccessible`, `invalid`, `orphaned` do not prove the guest stopped. [Power](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.VirtualMachine.PowerState.html) `poweredOff`/`suspended` → down; `poweredOn` → up, degraded on yellow/red. Measures power availability, not application health. |
| VMware links | On a connected running host, a returned physical NIC with `linkSpeed` set is up, unset is down; missing NIC list is unknown. Running VM NIC `connectable.connected` true/false → attached/detached (up/down); no observation when not running. Attachment is not end-to-end connectivity. |
| Hyper-V host and cluster | A successful local hosting-system read with `EnabledState=2` → up for provider visibility only, otherwise unknown (the physical host field is constant). Physical uptime stays with inventory polling. For bound cluster nodes `State` 0 up, 1 down, 2/3 degraded (paused/joining), other unknown. Cluster `Status` OK up; Degraded, Stressed, Pred Fail, Starting, Stopping or Service degraded; Error or NonRecover down. Use only corroborated bindings; conflicting fresh reports → unknown. Keep cluster participation separate from physical uptime. |
| Hyper-V VM | `EnabledState` 3/32768/32769 (off/paused/suspended) or `HealthState` 25 (nonfunctional) → down. Starting/shutting down (10/4) unknown. Running (2) with major failure (20) or primary `OperationalStatus[0]` 3/5 (degraded/predictive failure) → degraded; running with health 5 and primary 2 → up. Secondary migration alone never changes availability. |
| Hyper-V switch and links | Switch `HealthState` 5/20/25 → up/degraded/down. Host adapter media 1/2/0 → up/down/unknown. Gap: [synthetic](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-syntheticethernetport) and [emulated](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-emulatedethernetport) port `OperationalStatus` is documented as constant OK; no guest link SLA from it. |

For the saved VM status map confirmed running to `active`, off, suspended
or paused to `offline`, Hyper-V starting to `staged` and confirmed critical
failure to `failed` (failure takes precedence). Other uncertainty preserves
the last value; defer creation if no status can be established. A mute or
intentional shutdown policy affects alerts separately from observed time.

1. Register `vsphere` and `hyperv` in provider labels, source selection and
   `_TOPOLOGY_PROVIDER_RE`. Extend `extract_entity_states` in
   `netcontrol/integrations/availability.py` with stable typed IDs: `device`
   for hypervisors, VMs and switches, `service` for clusters and node
   participation, `link` for adapters. No fictitious WAN site, tunnel or
   cloud connection. Keep `clean_entity_types` empty for these providers.
2. Feed every accepted full snapshot through `record_snapshot_states`.
   Assemble Hyper-V **domain** snapshots from per-host sections with their
   own timestamps; never present one agent's list as the domain. Do not
   publish cached states as new observations. A full snapshot requires a
   complete domain round; if a peer is late, extend the tracker with scoped
   upserts for complete reporter sections (including new entities) that
   bypass the missing-entity sweep for all other reporters. For fast
   updates use `status_read=True` with the last full base, updating
   only tracked entities. Queue newly seen identities for full reconciliation.
   Measure freshness from the last observation of each entity in that section.
   After three periods without a replacement, including during a server
   restart, emit one `unknown` at expiry and report a collection failure
   for that section even if inventory succeeds. Never advance freshness
   for cached peers. Preserve open incidents through unknown; recover only
   on positive evidence.
3. Reuse `topology_entity_state`, `topology_availability_transitions`,
   outage history and `topology_uptime`. For any window through 365 days,
   clip intervals using the state at the left boundary. Uptime is
   `100 × (up + degraded seconds) / (up + degraded + down seconds)`.
   Show known coverage and unknown duration; zero known time is `no_data`.
   Persist daily state durations and retain transitions plus a boundary
   state and entity identity for at least 365 days independently of raw
   retention. Extend `purge_topology_availability` accordingly: today stale
   state and transitions have separate cutoffs. Use disjoint whole-day
   rollups and exact edge intervals; never average daily percentages.
4. Reuse scheduled `run_sla_cycle` → `evaluate_topology_sla_targets` for
   provider/source/type/entity targets. Persist compliance and history,
   apply mutes and monitoring exclusions, deduplicate warning/breach,
   escalation and recovery through `deliver_alert`, `monitoring_alerts`
   and notification channels. Keep independent inventory ICMP/SNMP SLAs
   distinct. Neither heartbeat nor an agent upload is a host uptime sample.
5. **Both providers: uptime SLA only.** No verified RTT, jitter or end-to-end
   packet-loss series in these reads. Return `no_data`, never zero. API
   duration, disk latency and dropped-packet counters are not substitutes.
   Separate inventory or synthetic measurements keep their own identities.

### Five-minute vCenter inventory scan

Timestamp each state when Plexus receives its page. Accept it for live
monitoring only when the complete scan commits and the state is still fresh.
Coverage resumes at acceptance, never retroactively. Neither commit nor
replay after a restart resets the observation time.

| Time | What happens to a tracked VM |
|---|---|
| 11:59 | A minute read observes `up` and is accepted. It expires at 12:02. |
| 12:00 | A full scan starts in place of the minute read. |
| 12:01 | The VM's page arrives with `up`, but is only staged. Skip this minute read and each one while the scan is busy. |
| 12:02 | The last accepted state expires. Record `unknown` once, not `down`. |
| 12:05 | The scan is still busy at the tick, then commits successfully. The staged state expired at 12:04, so the VM stays `unknown`. A different VM read at 12:04 can be accepted now, with expiry still at 12:07. |
| 12:06 | The next scheduled read confirms `up` for the first VM. Coverage resumes; this observation expires at 12:09 unless replaced. |

For the first VM, the scan window `[12:00, 12:05)` has **2 minutes known
(40% coverage)** and **3 minutes unknown**. Uptime is **100% of known time**
(2 of 2 minutes up). The gap `[12:02, 12:06)` alone returns `no_data`.

## Performance values

| Observation | Source and unit |
|---|---|
| ESXi, connected | [summary.quickStats](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.host.Summary.QuickStats.html): `overallCpuUsage` MHz across cores, `overallMemoryUsage` MB physical. |
| Running vSphere VM | [summary](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.Summary.html) → [quickStats](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.vm.Summary.QuickStats.html): `overallCpuUsage` MHz, `guestMemoryUsage` active MB, `hostMemoryUsage` consumed MB including overhead. No conversion of MHz to percent. |
| Windows host | Reuse the Windows health report's `cpu_percent`, `memory_percent` and volume usage in `metric_samples` and `metric_rollups`. These measure the host OS, not the sum of guests. |
| Running Hyper-V VM | [Processor](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-processor) `SystemName` → VM `Name`; keep `LoadPercentage` (%) per returned `DeviceID`. Do not sum processor percentages. [Memory](https://learn.microsoft.com/en-us/windows/win32/hyperv_v2/msvm-memory) by `SystemName`, `DeviceID`: `BlockSize × NumberOfBlocks` allocated bytes, not guest working set or startup memory. Gap: no validated per-VM disk or network rate mapping in this projection. |

Optional vSphere I/O, limited to selected hosts/VMs:

- Read [PerformanceManager.perfCounter](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.html)
  using the property collector on `perfManager`. Resolve [counter key](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.CounterInfo.html)
  locally by `groupInfo`, `nameInfo`, `unitInfo` [key](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.ElementDescription.html),
  `statsType=rate`, `rollupType=average`. Request only [net.received and net.transmitted](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/network_counters.html)
  and [disk.read and disk.write](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/disk_counters.html)
  in `kiloBytesPerSecond`. These tables list older releases; runtime
  confirmation is mandatory. Never hard-code numeric counter IDs.
- `QueryPerfProviderSummary(entity)` must return [currentSupported and refreshRate](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.ProviderSummary.html).
  `QueryAvailablePerfMetric(entity, intervalId=refreshRate)` supplies
  [counterId and instance](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.MetricId.html).
  Cache per entity for one inventory period; invalidate after changes.
  Batch `QueryPerf(querySpec)` with [entity, metricId, intervalId=refreshRate, maxSample=1](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.QuerySpec.html)
  and [format=normal](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.Format.html).
  Start with 32 series per request, halve on size rejection and stop at
  one; this is a client budget, not a universal vendor limit.
- Match [entity](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.EntityMetricBase.html)
  and [value series](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.EntityMetric.html)
  by [id](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.MetricSeries.html).
  Pair each [integer value](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.IntSeries.html)
  with `sampleInfo` [timestamp and interval](https://developer.broadcom.com/xapis/vsphere-web-services-api/latest/vim.PerformanceManager.SampleInfo.html)
  at the same index. Reject mismatches, stale/negative readings and
  duplicate timestamps. Keep instances separate from aggregates. A point
  is the vendor sample, not an average over five minutes.

Add typed entity series alongside topology metrics, keyed by stable entity,
metric, instance, unit and observation time. Use receipt time for untimed
gauges. Keep count, sum, min and max per day beyond raw retention for the
SLA horizon. The existing topology metric columns are for network quality
and traffic; do not put VM values on the current inventory host. Write
fast-path samples explicitly: `record_snapshot_states(status_read=True)`
does not store measurements. A failed read leaves a chart gap.

## Software and advisories

Add `vmware_vcenter`, `vmware_esxi` and `windows_server` to `PLATFORMS`
in `netcontrol/integrations/software/versions.py`. Extend `_VERSIONED_PROVIDERS`,
`snapshot_platform`, `snapshot_devices` and manager handling. Emit a
`Version` detail row and retain raw version/build separately; do not let
generic token parsing strip a build. Use the same stable source/node key
through changes. Deduplicate a bound Windows host against its agent record.
Run `refresh_software` after full collection and on schedule, preserving
version history and routing supported advisory matches to `software_alerts`
and channels. Missing evidence never means fixed.

| Platform | Assessment and limits |
|---|---|
| vCenter | `about.version` + `about.build`; map to the [vCenter release table](https://knowledge.broadcom.com/external/article/326316), distinguishing management build from appliance release numbers. |
| ESXi | Host `summary.config.product.version` + `build` for a verified ESXi product; use the [ESXi build table](https://knowledge.broadcom.com/external/article/316595). No BIOS/firmware assessment from the hardware UUID. |
| Both VMware platforms | Import Broadcom security notices, retaining advisory ID, revision/date, product/component, version, running-on condition, CVEs, severity and fixed version **per response-matrix row**. See [both products in VMSA-2025-0010](https://support.broadcom.com/web/ecx/support-content-notification/-/external/content/security-advisories/0/25717) and [parallel fixes in VMSA-2025-0004](https://support.broadcom.com/web/ecx/support-content-notification/-/external/content/security-advisories/0/25390). Match only a proven product, branch and affected release; never compare builds across trains or apply a suite row to a component. Unknown build, ambiguous backport or unparsed condition → review. Gap: no verified machine-readable discovery/pagination contract here. Start with versioned notice/table imports, show coverage and last import; a daily import job cannot establish that the set is complete. |
| Hyper-V on Windows Server | Track the host OS version/build, not VM configuration version. A base build cannot prove cumulative patch level. Use the local update evidence below. Guest OS, guest applications, separately installed tools and firmware require another source. No independent Hyper-V binary version or full product-to-CVE mapping is claimed. |

For Windows, add the optional read-only [Windows Update Agent session](https://learn.microsoft.com/en-us/windows/win32/wua_sdk/searching--downloading--and-installing-updates)
`Microsoft.Update.Session` → [CreateUpdateSearcher()](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdatesession-createupdatesearcher),
set [Online=false](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdatesearcher-put_online)
and [Search("IsInstalled=0 and Type='Software' and IsHidden=0")](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdatesearcher-search).
Require [ResultCode](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-isearchresult-get_resultcode)
[`orcSucceeded` (2)](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/ne-wuapi-operationresultcode).
From [Updates](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-isearchresult-get_updates)
read [KBArticleIDs](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdate-get_kbarticleids),
[CveIDs](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdate2-get_cveids)
and [MsrcSeverity](https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdate-get_msrcseverity).
Associate findings with that host only; preserve KB-only evidence. Do not
assign the update's severity to each CVE or label every Windows CVE Hyper-V.
Deduplicate with Windows posture findings before notifying.

This covers only offered, visible fixes in the local catalog. Access denied,
disabled service, stale/unknown catalog freshness, partial results or missing
CVE metadata cannot clear a finding. Report positives with their age and
otherwise **not assessed** where completeness is unknown. The [MSRC API](https://api.msrc.microsoft.com/cvrf/v3.0/swagger/v3/swagger.json)
documents `GET /updates` and `GET /cvrf/{id}` but does not specify their
success payload schemas there. A validated product, revision and supersedence
mapping is a separate gap; do not invent a response or blanket version range.

## Implementation order and acceptance

1. **Prove access.** On each target release confirm restricted vCenter
   pagination and local Hyper-V enumeration, including denied properties,
   optional cluster/guest data and a host without the provider. Record the
   supported combinations. An unresolved privilege requirement blocks the
   corresponding reader, not ordinary health.
2. **Build the shared model.** Add migrations, bindings, fenced generations,
   observation/history storage and atomic edit protection. Verify upgrade
   with manual and cloud VMs, concurrent edits, duplicate names, deletes,
   source changes and a second user denied access to parents and children.
3. **Deliver vSphere.** Add source setup, scoped view, paged reader and
   normalized full/fast snapshots. Exercise lost continuation, expired
   session, unavailable Tools, unassigned disks/hosts, vMotion and counter
   rejection. Confirm no VM duplication or mass outage on a failed page.
4. **Deliver Hyper-V.** Deploy bounded receiver before the agent extension.
   Exercise older peers, restricted token files, revocation mid-upload,
   replay, missing chunks, dynamic RAM, migrations in either arrival order
   and an unavailable former host. At the documented host scale measure
   bytes, memory, duration and health cadence; surface budget misses.
5. **Wire parity before enabling either provider.** Connect full and fast
   reads, source expiry, scoped UI, performance, software and notices.
   Demonstrate one alert and recovery across restart, unknown gaps, muted
   targets, a 365-day window after pruning, parallel patch branches and
   stale Windows metadata. Compare results with vendor consoles using
   controlled lab data; these checks remain future implementation work.
6. **Release each provider as a unit.** Include its state extractor, version
   classifier, advisory source or explicit gaps, invented `sample.py`
   payloads and offline tests without vendor SDKs or network, per-vendor
   guide and Help registration, [Virtualization guide](../../virtualization.md)
   and [coverage matrix](../../vendor-monitoring-coverage.md) updates in
   the same change. Publish only demonstrated coverage, including residual
   gaps for links, network-quality SLAs, permissions and advisories.
