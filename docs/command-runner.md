# Show commands

The command runner reads show commands from many devices at once, keeps what
each device answered, and compares two runs. Use it to look at the same state
on a group of devices, or to capture it before and after a change.

It only reads. Plexus sends a command only when it is on the allow list of the
device's type, and never opens configuration mode.

## Where it is and what you need

Open **Change > Delegator > Show Commands**. Reading runs needs the `jobs`
feature; starting one needs **Modify** on it (`jobs.write`), write access to
every device chosen, and a credential: your own, or the **Default Credential**
set under **Settings > Authentication**. As for a job, a shared credential is
not sent to a device whose address awaits an admin's confirmation.

## Running commands

Choose **+ Run Commands**:

| Field | What it does |
|---|---|
| **Devices** | Inventory devices. A group's box picks all its devices (not those of its sub-groups). At most 500 a run |
| **Command sets** | Ready-made sets: System, Interfaces, Neighbors, Routing, Switching, Environment, Redundancy. Each device gets its own platform's commands, so one set works on a mixed group |
| **Other commands** | Up to 20 commands, one per line |
| **Allowed commands** | What each chosen device type accepts |
| **Credential** | What Plexus signs in with |
| **Name** | Shown in the list, such as "Before the core upgrade" |

The run goes on after the dialog closes: 8 devices at a time, one SSH session
each, at most a minute per command. Up to five runs are in progress at once.

Each device ends as:

| Status | Meaning |
|---|---|
| success | Every command was answered |
| partial | Some commands failed, or were not sent because this device type does not allow them |
| failed | No SSH session, or no command was answered. The note says which |
| skipped | Not contacted: no command line, no command of the run is for its type, or its address is not confirmed |

A run that Plexus could not end, after a restart, shows as **interrupted** ten
minutes later. What was read until then is kept; nothing is sent again.

## What may be sent

A typed command must start with an allowed command, spelled out in full
(`show version`, not `sh ver`), and may go on with plain arguments such as an
interface, an address or a VRF. Pipes, redirection, quotes and other special
characters are refused, so use the browser's search in the output instead of
`| include`.

- A command that no chosen device allows refuses the whole run, and nothing is
  sent to any device.
- A command that only some chosen devices allow runs on those. On the others
  it is marked **Not sent**.

The server checks the list when a run starts and again before each device is
sent anything. The list is part of Plexus and cannot be edited. Commands that
print a whole configuration are not on it: use
[config backups](config-backups-and-drift.md) for those.

| Platform | Device types | Allowed commands |
|---|---|---|
| Arista EOS | `arista_eos` | `show version`, `show inventory`, `show clock`, `show module`, `show processes top once`, `show interfaces`, `show ip interface`, `show ipv6 interface`, `show lldp neighbors`, `show ip route`, `show ipv6 route`, `show ip arp`, `show ip ospf neighbor`, `show ip ospf interface`, `show isis neighbors`, `show ip bgp`, `show bgp`, `show vrf`, `show ip access-lists`, `show vrrp`, `show ip virtual-router`, `show mac address-table`, `show vlan`, `show spanning-tree`, `show port-channel`, `show lacp`, `show mlag`, `show vxlan vtep`, `show vxlan vni`, `show environment`, `show system environment`, `show ntp status`, `show ntp associations`, `show logging` |
| Aruba AOS-CX | `aruba_aoscx` | `show version`, `show system`, `show clock`, `show module`, `show interface`, `show ip interface`, `show lldp neighbor-info`, `show cdp neighbor-info`, `show ip route`, `show ipv6 route`, `show arp`, `show ip ospf neighbors`, `show ip ospf interface`, `show bgp`, `show vrf`, `show vrrp`, `show mac-address-table`, `show vlan`, `show spanning-tree`, `show lag`, `show lacp`, `show vsf`, `show vsx status`, `show power-over-ethernet`, `show environment`, `show ntp status`, `show ntp associations`, `show logging` |
| Aruba AOS-Switch / HP ProCurve | `aruba_osswitch`, `aruba_procurve`, `hp_procurve` | `show version`, `show system`, `show time`, `show uptime`, `show cpu`, `show modules`, `show interfaces`, `show ip`, `show lldp info`, `show cdp neighbors`, `show arp`, `show vrrp`, `show mac-address`, `show vlans`, `show spanning-tree`, `show trunks`, `show lacp`, `show stacking`, `show power-over-ethernet`, `show logging` |
| Cisco FTD / ASA | `cisco_asa`, `cisco_ftd` | `show version`, `show inventory`, `show clock`, `show cpu usage`, `show memory`, `show interface`, `show nameif`, `show route`, `show arp`, `show ospf neighbor`, `show eigrp neighbors`, `show bgp`, `show conn count`, `show xlate count`, `show access-list`, `show failover`, `show crypto isakmp sa`, `show crypto ikev2 sa`, `show crypto ipsec sa`, `show vpn-sessiondb summary`, `show threat-detection rate`, `show service-policy`, `show environment`, `show ntp status`, `show ntp associations`, `show logging` |
| Cisco IOS | `cisco_ios` | `show version`, `show inventory`, `show clock`, `show processes cpu`, `show processes memory`, `show memory statistics`, `show interfaces`, `show ip interface`, `show ipv6 interface`, `show cdp neighbors`, `show lldp neighbors`, `show ip route`, `show ipv6 route`, `show ip arp`, `show ipv6 neighbors`, `show ip ospf neighbor`, `show ip ospf interface`, `show ip ospf database`, `show ip eigrp neighbors`, `show ip bgp`, `show bgp`, `show ip vrf`, `show vrf`, `show ip cef`, `show ip nat translations`, `show ip nat statistics`, `show ip dhcp binding`, `show ip access-lists`, `show access-lists`, `show standby`, `show vrrp`, `show mac address-table`, `show vlan`, `show spanning-tree`, `show etherchannel`, `show lacp`, `show power inline`, `show environment`, `show ntp status`, `show ntp associations`, `show crypto isakmp sa`, `show crypto ikev2 sa`, `show crypto ipsec sa`, `show policy-map interface`, `show switch`, `show redundancy`, `show logging`, `show boot`, `show bootvar` |
| Cisco IOS-XE | `cisco_xe` | `show version`, `show inventory`, `show clock`, `show processes cpu`, `show processes memory`, `show memory statistics`, `show interfaces`, `show ip interface`, `show ipv6 interface`, `show cdp neighbors`, `show lldp neighbors`, `show ip route`, `show ipv6 route`, `show ip arp`, `show ipv6 neighbors`, `show ip ospf neighbor`, `show ip ospf interface`, `show ip ospf database`, `show ip eigrp neighbors`, `show ip bgp`, `show bgp`, `show ip vrf`, `show vrf`, `show ip cef`, `show ip nat translations`, `show ip nat statistics`, `show ip dhcp binding`, `show ip access-lists`, `show access-lists`, `show standby`, `show vrrp`, `show mac address-table`, `show vlan`, `show spanning-tree`, `show etherchannel`, `show lacp`, `show power inline`, `show environment`, `show ntp status`, `show ntp associations`, `show crypto isakmp sa`, `show crypto ikev2 sa`, `show crypto ipsec sa`, `show policy-map interface`, `show switch`, `show redundancy`, `show logging`, `show platform`, `show module`, `show install summary`, `show stackwise-virtual` |
| Cisco IOS-XR | `cisco_xr` | `show version`, `show inventory`, `show clock`, `show platform`, `show processes cpu`, `show memory summary`, `show interfaces`, `show ipv4 interface`, `show ipv6 interface`, `show cdp neighbors`, `show lldp neighbors`, `show route`, `show arp`, `show ospf neighbor`, `show ospf interface`, `show isis neighbors`, `show isis adjacency`, `show bgp`, `show mpls ldp neighbor`, `show mpls forwarding`, `show vrf`, `show cef`, `show access-lists`, `show hsrp`, `show vrrp`, `show bundle`, `show l2vpn bridge-domain`, `show environment`, `show ntp status`, `show ntp associations`, `show redundancy`, `show logging` |
| Cisco NX-OS | `cisco_nxos`, `cisco_nxos_ssh` | `show version`, `show inventory`, `show clock`, `show module`, `show system resources`, `show system uptime`, `show processes cpu`, `show interface`, `show ip interface`, `show ipv6 interface`, `show cdp neighbors`, `show lldp neighbors`, `show ip route`, `show ipv6 route`, `show ip arp`, `show ip ospf neighbors`, `show ip ospf interface`, `show ip eigrp neighbors`, `show ip bgp`, `show bgp`, `show vrf`, `show ip access-lists`, `show access-lists`, `show hsrp`, `show vrrp`, `show mac address-table`, `show vlan`, `show spanning-tree`, `show port-channel summary`, `show lacp`, `show vpc`, `show nve peers`, `show nve vni`, `show environment`, `show ntp peer-status`, `show logging`, `show system redundancy`, `show power inline`, `show boot`, `show feature`, `show file * md5sum` (`*` is one file), `show configuration session summary`, `show incompatibility-all nxos`, `show install all impact`, `show install all status`, `show install all failure-reason` |
| Fortinet FortiOS | `fortinet` | `get system status`, `get system performance status`, `get system interface physical`, `get system arp`, `get system ha status`, `get system session status`, `get hardware status`, `get hardware cpu`, `get hardware memory`, `get hardware nic`, `get router info routing-table`, `get router info ospf neighbor`, `get router info ospf interface`, `get router info ospf database`, `get router info bgp summary`, `get router info bgp neighbors`, `get router info bgp network`, `get router info6 routing-table`, `get vpn ipsec tunnel summary`, `get vpn ssl monitor` |
| Juniper Junos | `juniper_junos` | `show version`, `show chassis hardware`, `show chassis alarms`, `show chassis environment`, `show chassis routing-engine`, `show chassis cluster status`, `show chassis cluster interfaces`, `show virtual-chassis`, `show system uptime`, `show system alarms`, `show system processes`, `show system storage`, `show interfaces`, `show lldp neighbors`, `show route`, `show arp`, `show ipv6 neighbors`, `show ospf neighbor`, `show ospf interface`, `show isis adjacency`, `show bgp summary`, `show bgp neighbor`, `show bfd session`, `show ldp neighbor`, `show mpls lsp`, `show vrrp`, `show lacp interfaces`, `show vlans`, `show ethernet-switching table`, `show spanning-tree bridge`, `show spanning-tree interface`, `show security ike security-associations`, `show security ipsec security-associations`, `show security flow session summary`, `show security zones`, `show ntp status`, `show ntp associations`, `show log messages` |
| Netgear managed switch | `netgear_prosafe` | `show version`, `show sysinfo`, `show hardware`, `show process cpu`, `show port`, `show interfaces status`, `show interface`, `show ip interface`, `show lldp remote-device`, `show isdp neighbors`, `show ip route`, `show arp`, `show ip ospf neighbor`, `show mac-addr-table`, `show vlan`, `show spanning-tree`, `show port-channel`, `show lacp`, `show switch`, `show poe`, `show environment`, `show logging buffered` |
| Palo Alto PAN-OS | `paloalto_panos` | `show system info`, `show system resources`, `show system environmentals`, `show system disk-space`, `show clock`, `show interface`, `show arp`, `show lldp neighbors`, `show routing route`, `show routing fib`, `show routing summary`, `show routing protocol ospf neighbor`, `show routing protocol bgp summary`, `show routing protocol bgp peer`, `show session info`, `show vpn ike-sa`, `show vpn ipsec-sa`, `show vpn flow`, `show high-availability state`, `show counter global`, `show counter interface`, `show jobs all`, `show ntp` |

Devices with no command line (APC, Synology, Netgear smart switches and access
points, Aruba Instant On) and device types Plexus has no driver for are
skipped.

## Reading the output

**View Run** lists the devices; **View Output** shows each command with its
answer. Output is kept up to 256,000 characters a command; a longer answer
says that only its first part is kept.

Passwords, keys and SNMP communities in the output are masked unless you are
an admin or hold `config-backups.write` with write access to the device, the
rule for [device secrets in job output](jobs.md#device-secrets-in-job-output).

Runs are deleted with the job history, after **Job History Retention** days
(30 by default).

The [show commands of an alert](monitoring.md#run-the-show-commands-of-an-alert)
use the same allow lists, but their output is listed on the alert page, not
here, and is kept as long as the alert.

## Comparing two runs

Select two runs and choose **Compare Runs**. The earlier one is the base. Each
device and command is marked:

| Result | Meaning |
|---|---|
| Same | Both runs read the same text |
| Changed | The text differs. **View Differences** shows the lines added and removed |
| Earlier run only, Later run only | The other run did not ask that device for the command |
| Not compared | One of the two got no answer |

The comparison is of text. Counters, timers and clocks make commands such as
`show interfaces` or `show version` differ every time; commands without them
(`show ip interface brief`, `show vlan brief`) compare best.

## Who can do what

| Action | Permission |
|---|---|
| See runs, output and comparisons | `jobs`. A user limited to inventory groups sees only the devices of a run in their groups, and no run without one |
| Start a run | `jobs.write` and write access to every device of the run |

Starting a run is recorded in the [audit log](audit-log.md) as
`command_run.start`, with the commands typed and the number of devices.

## Limits

- Plexus itself opens the SSH sessions. Devices only a
  [remote poller](remote-pollers.md) can reach answer "No answer over SSH".
- A running run cannot be cancelled.
- Commands follow the device type in the inventory. A device recorded with the
  wrong type gets the wrong platform's commands.

## API

```
GET  /api/command-runs/catalog
GET  /api/command-runs?limit=50&offset=0
POST /api/command-runs
GET  /api/command-runs/{id}
GET  /api/command-runs/{id}/hosts/{run_host_id}
GET  /api/command-runs/{id}/compare/{other_id}
GET  /api/command-runs/{id}/compare/{other_id}/hosts/{host_id}
```

See the [API reference](api-reference.md#command-runs).
