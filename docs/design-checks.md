# Design Checks - Usage Guide

A design check says how several devices should fit together, and alerts when
they do not: both ends of a link run the same speed, every access switch has
two uplinks, only one device is the active gateway, this traffic never
reaches that network.

Three things hold for every design check:

- **It compares devices with each other.** A check holds no expected value
  for one device. "This switch runs version X" is a
  [compliance](compliance.md) rule; "what this device reports now is at
  least N" is a [running state check](monitoring.md#running-state-checks).
- **It reads what Plexus has already collected.** A run signs in to no
  device and sends no command, so it needs no credential, adds no load to a
  device, and its answer is as old as its oldest reading. Every result shows
  when each device was read.
- **It changes nothing.** It shows the difference and raises an alert.

## Where it is and what you need

**Monitoring > Configure > Rules**, Kind **Design checks**
(`/monitoring/configure?kind=design`). Reading needs the `monitoring`
feature; see [Who can do what](#who-can-do-what).

The list shows, for each check:

| Column | What it shows |
|---|---|
| **Check** | Name and description; *(disabled)* when it is switched off |
| **Compares** | The [kind](#the-kinds) |
| **Devices** | The [selection](#choosing-devices) in words, the second selection for a kind that has one, and how many devices each covers now. **Selection deleted**: it names a group, tag, role or site that no longer exists, so it covers nothing |
| **Runs** | **Every N min** or **Only by hand**, and when it last ran |
| **State** | How many results fail, were not read, are excepted and pass. With no result: **Not run yet**, **Switched off**, **Selection deleted** or **Not evaluated yet**. Click it for the [results](#results), the [history](#history) and the [exceptions](#exceptions) |
| **Open alerts** | The check's open alert, a link to **Alerts** filtered to it |
| **Severity** | The severity of its alert |

The buttons of a row, for a user who may change checks:

| Button | What it does |
|---|---|
| **Run now** | Evaluates the check on the stored data and opens its results. It collects nothing: to compare newer values, collect the devices first. If a run of the check is already under way, the results stored before it are shown, with a note |
| **Edit** | Opens the form |
| **Copy** | A new check with the same kind, settings, selection, severity and schedule, named *Copy of ...* and switched off. Results and exceptions are not copied |
| **Disable** / **Enable** | Switching a check off or on drops its results and resolves its alert; its exceptions stay |
| **Delete** | Removes the check with its results, history and exceptions, and resolves its alert |

**+ New Check** opens the form; **Suggest Checks** opens the
[suggestions](#suggestions).

## Building a check

| Field | Meaning |
|---|---|
| **Name**, **Description** | The name is in the alert's text |
| **What to compare** | The [kind](#the-kinds). The line under it says what passes |
| The settings of the kind | Listed with each kind below |
| **Devices compared** (named after the kind: **Devices checked**, **Intended roots**, ...) | The [selection](#choosing-devices) |
| A second selection | Only for the kinds that have one; its label says what it holds |
| **Devices covered now** | The preview, see below |
| **Severity** | Info, Warning or Critical: the severity of the alert |
| **Run every (min)** | Default 60. At least 15 and at most 10080 (a week); 0 runs the check only by hand. Running more often than the data is collected gives nothing new |
| **Oldest reading accepted (hours)** | Default 48, from 1 to 720. A device whose reading is older is *not read*, never failed |
| **Also alert on missing data** | Off by default. On: devices that could not be read raise the alert too |
| **Enabled** | Off: the check is kept and not run |

**Devices covered now** lists the devices of each selection as they resolve
at this moment, and follows the form as you change it. It warns when a
selection matches no device or fewer than two devices: the check can still
be saved, since the devices may come later. What the server refuses (a
VLAN number out of range, a network that is no prefix) is shown there before you
save.

At most 200 design checks can exist.

### Choosing devices

A selection is one of:

| Choice | Follows changes |
|---|---|
| **Devices that match criteria** | The criteria of a [dynamic group](dynamic-groups.md), written into the check: inventory groups, tags, custom fields, manufacturer, device type, role, lifecycle status, site, platform, status, a name or address search, prefixes. A device that starts to match is covered at the next run |
| **A saved dynamic group** | The group is resolved at every run, so editing the group changes what the check covers |
| **Every device** | Every device of the inventory |

A selection with no criterion is refused; every device must be chosen in so
many words.

- A selection that names something since deleted (a dynamic group, an
  inventory group, a tag, a role, a site) matches no device, so a deletion
  never widens a check. The check is listed as **Selection deleted** and
  keeps its results until someone chooses the devices again.
- Changing a selection makes the check due at once; the run drops the
  results about devices no longer covered.
- A run resolves the selection over the whole inventory, whoever saved the
  check.

### Two people changing one check

A change is sent with the state of the check it was made from. If someone
else changed the check meanwhile, the save is refused and says so: close the
form and open the check again to see it as it is now.

Changing the kind or one of its settings drops the check's results, resolves
its alert and ends its exceptions, since they were granted for another
question. When the check has exceptions that still hold, the form asks
before it ends them. Changing the name, the severity or the schedule keeps
everything.

## The kinds

A device whose platform is not read for a kind gives *not read*, never
*fail*.

### Both ends of a link

A link is two inventory devices that name each other in their neighbor
tables (CDP or LLDP). A link reported from both sides is one result. A link
is compared when both ends are among the devices chosen; with **One end is
enough**, when either is.

| Kind | Passes when | Read on |
|---|---|---|
| **Link speed and duplex** | Both interfaces report the same speed and the same duplex. "Speed differs: 10000 and 1000 Mb/s" | Every platform whose device collection stores the interfaces. An empty duplex or a speed of 0 is no reading |
| **Link MTU** | Both interfaces report the same MTU | Cisco IOS, IOS-XE and NX-OS, Arista EOS, Aruba AOS-CX. The SNMP collection does not read the MTU |
| **Link VLANs** | Both ends are trunks that allow the same VLANs, or both are access ports in the same VLAN. **Also require the VLAN to be defined on both devices**: a VLAN the link carries must be defined on both devices or on neither | Every platform whose device collection stores access and trunk VLANs. The native VLAN is the next kind's |
| **Link native VLAN** | Both ends are trunks with the same native VLAN. A link with an access port on either end is left out | Cisco IOS, IOS-XE and NX-OS, Aruba AOS-CX |
| **Link port channel** | Both interfaces are members of a port channel or neither is, both are bundled, and the two port channels have the same number of bundled members | Cisco IOS, IOS-XE and NX-OS, Arista EOS, Aruba AOS-CX, Juniper Junos; membership only on Cisco IOS-XR and Aruba AOS-Switch |
| **Link OSPF** | Both interfaces are in OSPF in the same area, and each end lists the other as a neighbor in the state FULL or 2WAY. **Same cost both ways**: the costs are equal too. A link where neither end runs OSPF is left out | Cisco IOS and IOS-XE, Fortinet FortiOS |
| **Link addresses** | *Not evaluated yet.* It can be saved, but gives no results | - |

### Routing

Read from the OSPF and BGP state on Cisco IOS and IOS-XE and Fortinet
FortiOS, and from the stored route table on every platform whose table the
[path trace](path-trace.md) reads. Only the global table and IPv4 sessions
are judged.

| Kind | Passes when | Selections and settings |
|---|---|---|
| **Routing neighbors** | Every device checked holds a neighbor (OSPF: FULL or 2WAY; BGP: Established) with the devices of the second selection. A device that does not run the protocol fails | **Devices checked**, **Neighbors of**. **Protocol**: OSPF or BGP. **Neighbors needed**: 0 for every device of the second selection, else at least that many of them |
| **Unique router ID** | No two devices use the same router ID. A device that does not run the protocol is left out | **Protocol**: OSPF or BGP |
| **BGP sessions** | For each BGP session between two of the devices: each lists the other, both are Established, and the AS each expects is the other's own AS. A peer that is no inventory device is not compared | - |
| **OSPF area** | The OSPF interfaces that two or more of the devices have in one network are in one area (0 and 0.0.0.0 are one area) | - |
| **Route path** | Every device checked has a route to exactly the network whose next hops all belong to devices of the preferred path. With a backup path chosen, its BGP table also holds a second valid path through one of those devices; a network the BGP table does not hold is *not read* for its backup | **Devices checked**, **Preferred path through**, **Network** (a prefix, or `default`), **Backup path through** (optional) |
| **Default route** | Every device has an IPv4 default route; with **Learned by**, learned that way | **Learned by**: any way, static route, OSPF or BGP |

### Redundancy

An intention is always said by choosing devices, never by a value typed in
the settings.

| Kind | Passes when | Selections and settings |
|---|---|---|
| **Active gateway** | For each virtual address (HSRP, VRRP) the devices hold: a device meant to be active reads Active or Master, and the devices meant to be standby that hold it read Standby or Backup | **Meant to be active**, **Meant to be standby**. A device in both is meant to be active |
| **Spanning tree root** | For each VLAN, the root that the devices read from report is one of the intended roots. Make one check per root to state different roots for different VLANs | **Intended roots**, **Read from**. **VLANs**: empty for every VLAN. **Split by** site, platform, model or role: the root must be an intended root with the same value |
| **Pair health** | Every device is one of a pair whose other unit is ready, and every interface the pair watches is up. Read on Fortinet FortiOS only | - |
| **Pair alike** | Both members of a pair are configured alike. Two of the devices that hold one virtual address are a pair; a device that reports a pair of its own is judged on its units being in sync | **Compare the two members on**: virtual addresses held, VLANs defined (both by default), software version, model |
| **Minimum links** | Every device checked has links to at least a number of different devices of the second selection. "access-07 has links to 1 of the 2 devices needed" | **Devices checked**, **Linked to**, **Links needed** (1 to 16, default 2) |
| **Gateway group** | *Not evaluated yet.* It can be saved, but gives no results | **At least two devices** |

Gateway states are read on Cisco IOS, IOS-XE, NX-OS and IOS-XR, Arista EOS,
Juniper Junos and Aruba AOS-CX and AOS-Switch; spanning tree roots wherever
the SNMP spanning tree collection reads them. Pairs of switches that share
no virtual address (a stack, a multi-chassis pair) are not judged.

### Devices alike

| Kind | Passes when | Settings |
|---|---|---|
| **Same value** | *Not evaluated yet.* It can be saved, but gives no results. Every device of the set is to have the same value of one reading | **Value compared**: software version, model, defined VLANs, spanning tree mode, OSPF areas, or a value taken from the configuration by a **Pattern** (a regular expression with one capture group). **Split by**. A configuration value on a single device picked by name is refused: that is a compliance rule |

### Traffic

Judged with the [path trace](path-trace.md) over the whole map, on the
stored route tables, configurations and source collections. Every verdict is
the trace's.

| Kind | Passes when |
|---|---|
| **Traffic must pass** | The traffic passes from every network of the first side to every network of the second side, and its replies come back |
| **Traffic must never pass** | The traffic never passes from a network of the first side to a network of the second side: a rule blocks it, or no route carries it. Judged on the request alone |

- **A side** is the networks the devices of a selection hold on their own
  interfaces: **From the networks of** is the first side, **To the networks
  of** the second. **From zone** and **To zone** keep the networks on an
  interface of that zone; **From networks** and **To networks** (at most 50
  prefixes each) keep the networks inside a prefix typed. Networks behind a
  static route, loopbacks and management interfaces are no network of a
  side.
- **Traffic** is any traffic, TCP, UDP or ICMP, and for TCP and UDP
  optionally a **Port**.
- There is one result per pair of networks. At most 2,000 pairs are traced;
  beyond that the run says it was cut short.
- Traffic that passes only in part fails both kinds.
- A trace that cannot be decided (a rule set that was not collected, replies
  that were not traced) is *not read*, never a pass. So is a result that
  rests on a route table or a configuration older than the check accepts.
- A result shows the devices the request and its replies cross, and what
  decided where the traffic stopped.

## Results

Click a check's **State**. Each result is about one subject: a link, a
device with its neighbors, a pair, a network, a VLAN, a pair of networks.
What needs a look comes first.

| Result | Meaning | Alert |
|---|---|---|
| **Fail** | The devices differ, for certain | Raises the check's alert |
| **Not read** | It could not be decided: a reading is missing or too old | Raises nothing, unless the check has **Also alert on missing data**; resolves nothing |
| **Excepted** | It fails, and an [exception](#exceptions) accepts exactly this difference | Raises nothing |
| **Pass** | Every reading is there and recent, and the devices agree | - |

A result shows one line that says what differs, since when it has this
result and since when the subject differs, and then **every device side by
side**: its name (a link to the device page), the port, the values read
there, how long ago they were read or why they were not, and **Show on map**
(the device on the Topology map with its neighbors lit; shown to users who
may open the map).

**A missing reading is not a failure.** One missing reading and the subject
cannot pass; it fails only when no value of the missing reading could make
it pass. A subject that failed and cannot be read now keeps the alert open:
missing data is not agreement. A subject that differed and that no run finds
any more (a link that left the neighbor tables) is kept as *Not read*, "No
longer reported", and forgotten after 7 days.

A result whose devices include one you may not read is not listed and not
counted.

### History

**History** in the results shows the devices that differ now, each with
since when, and one row per stretch of time a subject held one result: the
result, the devices, what was found, from and until. The time a device began
to differ is kept while it cannot be read, so an outage of a collection does
not move it. Ended rows are kept as long as the monitoring history
(`retention_days`, 30 days by default); the row a subject is in now is
always kept.

### Exceptions

An exception says: this failure is known and accepted until a date.

- **Accept this failure** on a failed result asks for the reason and the
  end date, both required. The end is at most 365 days ahead; there is no
  exception without an end.
- It accepts **one difference on one subject**. A different or wider
  difference on the same subject is not covered and alerts.
- It takes effect at the next run, which stores the result as *Excepted*:
  counted apart, never shown as a pass, with who accepted it, why and until
  when.
- **Exceptions** in the results lists them: **Holds**, **Ends soon** (within
  14 days) or **Ended**, with the reason, who granted it and when. **End**
  ends one early; if the difference is still there, the next run fails and
  alerts.
- A pass does not end an exception: if the subject is fixed and breaks the
  same way again before the end date, it is still covered.
- Ended exceptions are kept for 365 days as the record of who accepted what.
  Every grant, change and early end is in the [audit log](audit-log.md).

A [suppression](monitoring.md#suppressions-configure--suppressions) of the
check's alert metric (`design_check_<id>`) silences the alert for a device
or a group; the result stays *Fail*. Use an exception to record that a
difference is accepted.

## The alert

A check has **one** alert, with the check's severity and no single device:
"Design check "Core trunks" failed on 3 devices: ...", with up to ten names
and the others counted.

- It is raised by the run that finds a failure, and its text follows the
  devices as they change, with no second notification.
- It is resolved when no subject fails any more; the recovery notification
  is sent when a subject was read and passes.
- A subject one of whose devices is under a suppression of the check's
  metric, or in a maintenance window that silences alerts, is left out of
  the alert.
- Switching the check off, changing what it compares and deleting it
  resolve the alert.

## Suggestions

**Suggest Checks** proposes checks from what the network shows now, so you
start from the patterns already there instead of an empty form. It is worked
out anew each time it is opened, from the stored data.

| Suggested | When |
|---|---|
| **Spanning tree root** | The devices of a role or an inventory group are the root of more than half of the VLANs |
| **Pair health**, **Pair alike** | More than half of the devices of a set report a partner; and for the pairs found |
| The link kinds that are evaluated | Always, on every device |
| **Minimum links**, **Routing neighbors** | More than half of the devices of a set have links to, or hold settled OSPF or BGP neighbors with, a number of devices of another set |

- A set is a device role or an inventory group that holds a device; at most
  40, the largest first.
- Only what already holds somewhere is offered: a suggestion none of whose
  subjects passes is dropped. At most 60 are worked out at once; the dialog
  says when more could be suggested.
- Each suggestion says how many of its subjects agree today and lists the
  first 20 that differ. The difference is shown, not judged: you decide
  whether the majority or the odd device is the design.
- **Nothing is active until accepted.** Tick suggestions and **Accept
  selected**: each becomes an ordinary check, switched on, with severity
  Warning, run every 60 minutes, that you change and delete like any other.
  A check accepted while subjects differ fails at its first run.
- **Reject selected** stops a suggestion from being offered. **Rejected**
  lists those, with who rejected each; **Offer again** takes one off the
  list.
- A suggestion that a saved check already asks is not offered. If someone
  else decides on a suggestion while you look at it, the dialog says it was
  skipped and why.
- Not suggested: the traffic kinds, **Route path**, **Default route** and
  **Active gateway** (they need an intention a person names), and sets by
  tag, site or platform.

## Around a change

A deployment and an upgrade campaign can run the design checks that cover
their devices before and after the change and show what newly fails. See
[Deployments](deployments.md#design-checks-before-and-after) and the
[upgrade tool](upgrade-tool-guide.md#design-checks-around-the-upgrade).

## Who can do what

| Action | Needs |
|---|---|
| See the checks, their results, history and exceptions | `monitoring` |
| Add, change, copy, run, switch off and delete a check; accept a failure, end an exception; accept and reject suggestions | **Modify** on `monitoring` |
| Open **Show on map** | `topology` |

An account limited to some inventory groups sees the checks, and a result or
an exception only when every device of its subject is one it may read. It
cannot add, change, run or delete a check, grant an exception or use the
suggestions, even with **Modify**: a check covers devices by a filter over
the whole inventory.

A design check sends nothing to a device, so it needs no `jobs` right.

## Limits

- Three kinds are saved but not evaluated yet: **Link addresses**,
  **Gateway group** and **Same value**. **Run now** is disabled for them.
- A failure alerts at the run that finds it. The two ends of a link are
  collected at different moments, so a change made to both ends between two
  collections can show as a difference until both are read again.
- The form shows the first value of a custom field criterion that has
  several. Such a selection is kept as it is unless you change the devices.
- The exception's reason and end date cannot be changed on the screen; end
  it and accept the failure again, or use the API.
- VRFs other than the global table, IPv6 routing sessions, OSPF timers and
  authentication are not compared.

## API

```
GET    /api/monitoring/design-checks
POST   /api/monitoring/design-checks
POST   /api/monitoring/design-checks/preview
GET    /api/monitoring/design-checks/{id}
PUT    /api/monitoring/design-checks/{id}
DELETE /api/monitoring/design-checks/{id}
POST   /api/monitoring/design-checks/{id}/copy
GET    /api/monitoring/design-checks/{id}/devices
POST   /api/monitoring/design-checks/{id}/run
GET    /api/monitoring/design-checks/{id}/results
GET    /api/monitoring/design-checks/{id}/history
GET    /api/monitoring/design-checks/{id}/exceptions
POST   /api/monitoring/design-checks/{id}/exceptions
PUT    /api/monitoring/design-checks/{id}/exceptions/{exception id}
DELETE /api/monitoring/design-checks/{id}/exceptions/{exception id}
GET    /api/monitoring/design-suggestions
POST   /api/monitoring/design-suggestions/accept
POST   /api/monitoring/design-suggestions/reject
GET    /api/monitoring/design-suggestions/rejected
DELETE /api/monitoring/design-suggestions/rejected/{key}
```

`GET /api/monitoring/design-checks` answers each check with `counts` (how
many of its stored results fail, were not read, are excepted and pass, as
the caller may see them) and `evaluated`. A `PUT` sends the `revision` the
change was made from and answers 409 with the check as it is now when
someone changed it meanwhile. How to sign in and call the API:
[API reference](api-reference.md).
