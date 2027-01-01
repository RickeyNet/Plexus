# Deployments

A **deployment** pushes a list of configuration commands to every host in
an inventory group. Plexus saves each host's configuration before the push,
checks the result after it, and can roll the hosts back to the saved
configuration. A deployment can need an admin's approval before it runs,
and it respects [maintenance windows](maintenance-windows.md).

## Where it is and what you need

Open **Change > Changes** in the sidebar, then the **Deployments** tab
(**Change Management > Deployments**). The tab needs the `deployments`
feature. See [Change management](change-management.md) for how deployments
fit with risk analysis and maintenance windows.

Before you start you need:

- An inventory group with the hosts to change.
- A credential that can log in to them over SSH and change and save the
  configuration.
- The commands, typed in or taken from a saved template (the `templates`
  feature).

## Create a deployment

1. Click **New Deployment**.
2. Fill in the **New Deployment** dialog:

   | Field | Meaning |
   |---|---|
   | **Name** | Required. 200 characters at most. |
   | **Description** | Optional. 2,000 characters at most. |
   | **Inventory Group** | Required. Every host in the group is changed. |
   | **Credential** | Required. Used for every step: captures, the push, checks and rollback. |
   | **Change Type** | **Template**, **Manual**, **Policy / ACL**, **Route** or **NAT**. A label only; it does not change what is pushed. |
   | **Template (optional)** | Take the commands from a template. |
   | **Linked Risk Analysis (optional)** | An approved [risk analysis](risk-analysis.md) of this change. |
   | **Proposed Commands** | One command per line. Leave empty when you chose a template. |
   | **State checks** | Whether the state of the devices is captured before and after the change, and the most a device may lose. See [State before and after](#state-before-and-after). |

3. Click **Create Deployment**. The deployment is created with status
   `planning` and its details open. Nothing is sent to devices yet.

When you type commands, the template is ignored. When you use a template,
its lines are used as they are: blank lines and lines that start with `#`
are left out.

## The approval gate

A deployment needs approval before it can run when:

- the linked risk analysis has the level **high** or **critical**, or
- someone clicks **Request approval gate** in the deployment details.

Plexus also requires approval when the target inventory group, or the
group of any listed target host, is marked as a production environment
(no screen or API sets that mark today). Listing production hosts under a
non-production group does not avoid the gate. **Execute** checks the hosts'
groups again: if a host has moved into a production group since the
deployment was planned, Execute is refused with `403` and the deployment
waits for approval (`pending`). Deployments promoted from the
[Lab](lab-mode.md) follow the same rule.

To approve:

1. An admin who did not create the deployment opens **Details**.
2. Under **Approval gate**, the admin can type a comment.
3. The admin clicks **Approve** or **Reject** and confirms.

| Approval status | Meaning |
|---|---|
| `not_required` | No gate. **Execute** is available. |
| `pending` | Waiting for a decision. **Execute** is disabled. |
| `approved` | **Execute** is available. The details show who approved it, when, and the comment. |
| `rejected` | **Execute** stays disabled until approval is requested again. |

The creator of a deployment can never approve it (four-eyes rule). The
details page offers **Request approval gate** only on a deployment that has
no gate yet, so after a rejection ask again with
`POST /api/deployments/{id}/request-approval`.

## Run a deployment

1. Click **Execute** on the deployment, in the list or in **Details**.
2. Confirm. A window streams the progress.

Plexus first checks the approval gate, then the
[maintenance windows](maintenance-windows.md) that cover the group or the
group of any target host. A
window can block the deployment with a message such as `Blocked by
maintenance window 'Weekend change' (next opens ...)`.

The run has these steps:

| Step | What happens | If it fails |
|---|---|---|
| Pre-check | Plexus reads each host's configuration and saves it as the pre-deployment snapshot. It also records the host's recent CPU, memory, packet loss and response time. | The deployment stops before any change and ends `failed`. |
| State capture | Plexus reads each host's routes, routing neighbors, interface states and MAC and ARP tables. See [State before and after](#state-before-and-after). | The deployment goes on; that host is not compared afterwards. |
| Execute | Plexus sends the commands to each host in configuration mode and saves the configuration on the device. | The host is counted as failed; the others go on. |
| Post-check | Plexus reads each host's configuration again and compares it with the pre-deployment snapshot. The check passes whether or not lines changed; "no config diff detected" means the commands may already have been present. | The check is marked failed. The deployment status does not change. |

The deployment ends `completed` when every host took the commands, or
`failed` when at least one did not.

### Verification

After a `completed` run, Plexus waits 60 seconds and then checks each host
again:

- **State:** the host's state is captured again and compared with the
  capture before the change. A loss past the deployment's limits fails the
  check. See [State before and after](#state-before-and-after).
- **Drift check:** the host's newest drift snapshot is compared with its
  baseline (see [Configuration backups and
  drift](config-backups-and-drift.md)). A host with no baseline passes.
  The deployment does not take a new snapshot for this check. A difference
  also opens a drift event, as any drift comparison does.
- **Metric health:** the average of the last 5 minutes of CPU percent,
  memory percent, packet loss percent and response time is compared with
  the pre-check values. A rise of more than 20 points in a percentage, or
  of more than 50% in response time, is a concern.

The deployment ends `verified` when every check passes, or
`verification_failed` when any check fails or shows a concern.

## State before and after

A change can be accepted by every device and still break the network: a
neighbor that does not come back, a port that stays down, half of the
routes gone. Plexus therefore captures the state of each device just before
the commands are sent and again in the verification, and compares the two.

One capture is one SSH session per device with read-only commands:

| State | Compared by |
|---|---|
| **Routes** | Each prefix (per VRF or virtual router) with its protocol and next hop. Metrics and ages are ignored. |
| **Routing neighbors** | Each BGP, OSPF, IS-IS and EIGRP neighbor and its state. |
| **Interfaces** | Each interface: up, down or disabled. |
| **MAC addresses** | The number of entries. |
| **ARP entries** | The number of entries. |

On Cisco IOS, IOS-XE, NX-OS, Arista EOS and ArubaOS-Switch (HP ProCurve) a capture taken on demand or by an upgrade campaign also reads the switching state: spanning tree, trunks, port-channels, modules, stack and redundancy, power supplies and fans, CDP and LLDP neighbors, HSRP and VRRP, VLANs, PoE and err-disabled ports (NX-OS: supervisor redundancy and vPC in place of the stack; a feature the switch does not have is left out; ArubaOS-Switch has no err-disabled list, and its HSRP and trunks are VRRP, tagged ports and trunk groups). Each item is compared (a spanning-tree root, a trunk's allowed VLANs, a neighbor on a port) with the noise such as timers, costs and watts left out. On Cisco IOS, a device whose answer about power supplies and fans cannot be read shows them as not read, never as healthy. A deployment's captures do not read these areas, so its **State Before and After** does not show them. Upgrade campaigns judge the same areas; see [the upgrade guide](upgrade-tool-guide.md#state-checks-around-the-upgrade).

On HPE Aruba AOS-CX such a capture reads the same areas but for err-disabled ports, which are shown as not there. Three things differ: trunks are compared by their native and allowed VLANs (the switch does not say which are forwarding), only LACP LAGs are listed, and stack and redundancy means the VSF members and the VSX link and keepalive. An area whose command the model does not have is shown as not there.

On Netgear managed switches the capture reads most of the same areas with their own commands; see [the Netgear guide](netgear.md#state-captures).

Juniper Junos devices are read the same way for every area but err-disabled ports, which Junos has no table for; their first-hop redundancy is VRRP only, their neighbors LLDP only, and trunks are the ports with a tagged VLAN.

### The limits

The verification fails when a device loses more than its deployment allows.
Set the limits under **State checks** when you create the deployment, and
leave a field empty to not check it:

| Limit | Default | Counts |
|---|---|---|
| **Routing neighbors lost** | 0 | Neighbors that were up before and are not up after. |
| **Interfaces gone down** | 0 | Interfaces that were up before and are not up after. |
| **Routes lost (%)** | 10 | Share of the routes that are gone. A lost default route always fails, unless the field is empty. |
| **MAC addresses lost (%)** | 50 | How far the number of entries fell. Judged only from 10 entries before the change. |
| **ARP entries lost (%)** | 50 | As for MAC addresses. |

- New routes, neighbors or interfaces, and a route with another next hop,
  are shown as a difference and never fail the check.
- A device, or a part of its state, that was read before the change and
  cannot be read after it fails the check. One that could not be read
  before is not judged.
- Clear **Capture routes, neighbors, interfaces, MAC and ARP before and
  after** to run a deployment without captures.

### See the difference

**Details** of a deployment shows **State Before and After**: the limits,
and for each device what changed, with the reasons it failed first. The
checkpoints `state_capture_<host>` and `state_compare_<host>` hold the same
result.

A deployment that ends `failed` is not verified, so it has no capture after
it. Take one by hand, as below, and compare it with the one before.

### Capture on demand

For a change made by hand, use **Change Management > State Captures**:

1. Click **+ Capture State**, choose the devices (up to 500) and the
   credential, and give the capture a name.
2. Make the change.
3. Capture the same devices again.
4. Select both captures and click **Compare Captures**.

A capture shows how many entries each device held and what could not be
read. The captures of deployments are in the list too, for an admin and the
deployment's creator. Nothing is judged here: the limits belong to a
deployment.

### What is read, and what is not

- Every device type Plexus signs in to with a command line is read, with
  the commands of its platform. A table that a platform does not have or
  Plexus has no command for shows `-` (the MAC table of Cisco ASA, FortiOS,
  PAN-OS and IOS-XR, for example).
- A routing table of more than 10,000 routes is compared by its size alone.
- On Cisco IOS, IOS-XE, NX-OS, Arista EOS and ArubaOS-Switch a capture taken on demand or by an upgrade campaign sends the extra read-only commands of the switching state described above. On EOS, stack and redundancy means MLAG, neighbors are LLDP ones and first-hop redundancy is VRRP. The EOS output layouts have not been checked against a switch: an answer Plexus does not recognise shows as not read, with the command.
- On Cisco IOS-XR such a capture also reads bundles (shown as Port-channels), the
  nodes (Modules), route processor redundancy, power supplies and fans, CDP
  and LLDP neighbors, and HSRP and VRRP.
- The first 200 differences of each kind are listed; the totals count all.
- ARP is the global table on Cisco IOS and IOS-XE, and so are EIGRP
  neighbors. BGP neighbors are the IPv4 ones on NX-OS and EOS. OSPFv3
  neighbors are not read.
- Dial-in and other interfaces created per session are left out.
- A device that only a [remote poller](remote-pollers.md) can reach is not
  read.

## Design checks before and after

A [design check](design-checks.md) compares several devices with each other:
both ends of a link, the devices that share a gateway address, which traffic
must pass. A deployment can run the design checks that cover its devices
just before the commands are sent and again in the verification, and show
what the change did to them. It is off unless you turn it on under **Design
checks** when you create the deployment (`design_checks` in the API).

A check covers a device when its selection holds the device, or when one of
its stored results names it (a traffic check names the devices on a path).
Only checks that are switched on are run.

| Result | Meaning |
|---|---|
| **Newly failed** | Fails after the change and passed before it, or is something the run before did not find. |
| **Failed before too** | Already failed before the change, or was an accepted exception. It is never blamed on the change. |
| **Fixed** | Failed before the change and passes after it. |
| **Not read** | Could not be read after the change, is no longer found, or fails now while it was not read before. Nobody can tell whether the change caused it. |

- **A new failure can fail the verification.** Tick **A check that newly
  fails makes the verification fail** (`fail_on_new`). Without it, what
  newly fails is shown only. A check that failed before, one that is not
  read and a run that could not be made never fail the verification.
- **Each device is read once more, twice.** A design check reads the data
  Plexus has collected, so each run first reads the deployment's devices
  again over SSH with the deployment's credential: the route table, the
  configuration, the ports, the neighbors and the routing state, as the
  **All other devices (SSH)** source does. A reading of one of those devices
  that is older than the run counts as not read, so a value from before the
  change is never judged as the state after it. Devices the deployment does
  not change are not read again: their readings are as old as the check
  accepts.
- **The checks themselves are left alone.** The two runs store no result of
  the check, add nothing to its history and raise no alert: those follow the
  check's own schedule.
- **Not compared.** A check that was changed, switched off or deleted
  between the two runs, or that first covered the devices after the change,
  is named and not compared. When the run before the change could not be
  made, nothing is compared and the deployment goes on.

The deployment's details list each result under **Design Checks Before and
After**, with the check and what it found. The checks are listed for users
who may read Monitoring; others see the counts. The verification keeps one
`design_checks` checkpoint with the counts.

## Roll back

1. Open the deployment's **⋯** menu and choose **Rollback**, or click
   **Rollback** in **Details**.
2. Confirm. A window streams the progress.

For each host, Plexus reads the current configuration, compares it with
the pre-deployment snapshot, and sends only the difference: lines that were
removed are added again, and lines that were added are removed with `no`.
It then reads the configuration again and reports whether it now matches
the snapshot, or how many lines still differ. A host with no snapshot is
skipped.

Rollback is available when the status is `completed`, `failed`, `verified`
or `verification_failed`. You can roll back whether verification passed or failed.

During `post-check` or `verifying`, Plexus refuses rollback and asks you to
wait for the check to finish. Verification starts right after a successful
run and takes a little over 60 seconds. On startup, Plexus marks interrupted
checks `verification_failed` so you can roll back. If another server is still
verifying the deployment, you must wait for it to finish.

Only one rollback runs for a deployment at a time. If two people ask at
once, one rollback starts and the other request gets "Deployment is already
being rolled back" (`409`). A rollback asked for in the moment before the
verification starts cancels that verification, so the status stays the
rollback's.

## Read the results

The list shows the newest 200 deployments. Filter by status or search by
name, group or description. The summary strip counts **Total**,
**Completed**, **Active** (pre-check, executing or post-check), **Rolled
back** and **Failed**.

| Status | Colour | Meaning |
|---|---|---|
| `planning` | Grey | Created, not run. |
| `pre-check` | Blue | Saving configurations before the push. |
| `executing` | Blue | Sending commands. |
| `post-check` | Blue | Reading configurations after the push. |
| `completed` | Green | Every host took the commands. Verification follows. |
| `verifying` | Blue | Waiting for, or running, the verification checks. |
| `verified` | Green | Every verification check passed. |
| `verification_failed` | Red | A check failed, a metric showed a concern, or a restart interrupted verification. |
| `failed` | Red | A pre-check failed, at least one host failed, or a rollback failed. |
| `rolling-back` | Blue | Rollback is running. |
| `rolled-back` | Amber | Rollback ran on every host without an error. A host that still differs is reported only in the progress window; its rollback checkpoint still shows `passed`. |

A **Rollback:** badge next to the status shows `in_progress`, `completed` or
`failed`.

**Details** shows the commands, the **Pre-Deployment Checkpoints**, the
**Post-Deployment Checkpoints**, any **Rollback Checkpoints**, and a
**Verification** table with the pre and post value of each metric marked
**OK** or **Concern**. **Correlation** shows a timeline of the deployment's
checkpoints and the audit events around it.

## Rules worth knowing

- **Execute** is accepted in `planning` and `failed` status only. A
  deployment cannot run twice at the same time.
- Running a `failed` deployment again pushes the commands to every host
  again, including hosts that took them the first time.
- Each run adds new pre-deployment snapshots. Rollback uses the snapshot
  of the most recent run; the post-check compares with the snapshot of the
  first run.
- **Delete** is offered for `planning`, `completed`, `failed` and
  `rolled-back` deployments. It also deletes the checkpoints, snapshots
  and state captures.
  An active deployment cannot be deleted.
- Deleting the inventory group or the credential deletes the deployment.
- Commands: at most 10,000 lines of up to 4,000 characters each.
- A command copied from a view that masks secrets is refused. Users
  without Modify on Config Backups (`config-backups.write`) see the
  secrets of a deployment's
  commands as `********`. A new deployment whose commands hold that
  placeholder where a secret belongs (`enable secret 0 ********`) is
  refused (`422`, with the number of such commands), because pushing it
  would set the secret to the placeholder. Enter the real value. A line
  that only happens to hold the same characters, such as a banner, is
  accepted.
- Deployments created on this page target the whole group, so the
  **Correlation** timeline has no drift or alert events: those need a
  list of hosts, which only the API can set (`host_ids`).
- Execute and rollback use the credential as the deployment's creator, so
  an admin can run a deployment someone else created with that person's
  credential.
- **A shared credential goes only to a confirmed address.** When the
  deployment's credential is the Plexus service credential or the default
  credential, Plexus signs in only to hosts whose address an admin set or
  confirmed, judged on the hosts as they are stored when you click
  **Execute** or **Rollback**, whoever runs it. **Execute** is refused
  (`409`) before any device is touched when a target host's address awaits
  admin confirmation; the message names up to 5 of them. **Rollback** skips
  such a host, marks its rollback checkpoint failed with the reason and
  rolls back the others. An admin confirms the address on the Inventory
  page. A credential that is your own is not limited.

## Who can do what

| Action | Needs |
|---|---|
| See the deployment list and summary | `deployments` |
| Create a deployment | `deployments`, and a credential you may use |
| Open details or correlation, execute, roll back, delete | `deployments`, and be the creator or an admin |
| Request the approval gate | `deployments` |
| Approve or reject | Admin, and not the creator |
| See state captures and compare two | `deployments`; only the devices in groups you may read, and a deployment's captures only as its creator or an admin |
| Capture state on demand | **Modify** on Deployments (`deployments.write`), write access to every device, and a credential you may use |

Users limited to selected inventory groups cannot use deployments; they can
capture the state of their own devices. See
[Object permissions](object-permissions.md). Every action is written to the
[audit log](audit-log.md) under the `deployments` category.

## API

All routes use the same session and CSRF rules as the rest of the Plexus
API; see the [API reference](api-reference.md). Examples use invented
data.

```
GET    /api/deployments[?status=&group_id=&limit=]
GET    /api/deployments/summary
POST   /api/deployments
GET    /api/deployments/{id}
GET    /api/deployments/{id}/correlation
GET    /api/deployments/{id}/state
POST   /api/deployments/{id}/execute
POST   /api/deployments/{id}/request-approval
POST   /api/deployments/{id}/approve          {"comment": ""}
POST   /api/deployments/{id}/reject           {"comment": ""}
POST   /api/deployments/{id}/rollback
DELETE /api/deployments/{id}
GET    /api/deployments/job/{job_id}/status
WS     /ws/deployment/{job_id}
GET    /api/state-captures[?limit=&offset=]
POST   /api/state-captures                    {"host_ids" or "group_id", "credential_id", "name"}
GET    /api/state-captures/{id}
GET    /api/state-captures/{id}/hosts/{host_id}
GET    /api/state-captures/{id}/compare/{later_id}
```

Create a deployment for two hosts of a group:

```json
POST /api/deployments
{
  "name": "Branch NTP update",
  "group_id": 4,
  "credential_id": 2,
  "change_type": "manual",
  "proposed_commands": ["ntp server 192.0.2.123"],
  "host_ids": [41, 42]
}
```

```json
{ "id": 17, "status": "planning", "requires_approval": false, "approval_status": "not_required" }
```

The limits of the state checks go in `state_checks`; left out, the defaults
above apply, and `null` turns one off:

```json
"state_checks": {
  "enabled": true, "neighbors_lost": 0, "interfaces_down": 2,
  "routes_lost_pct": 10, "mac_drop_pct": null, "arp_drop_pct": 50
}
```

Execute it:

```json
POST /api/deployments/17/execute
{ "job_id": "0b6e7c1a-0000-4000-8000-000000000002", "deployment_id": 17 }
```

Errors: `403` when approval is missing or you are not the creator or an
admin, `409` when a maintenance window blocks the change or the deployment
is already running, `400` when the status does not allow the action.
