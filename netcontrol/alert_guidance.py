"""
alert_guidance.py -- what an alert means and what to check next.

One catalog, server-side, for every alert type Plexus raises and every
built-in syslog and trap rule: a plain description, the likely causes, what
to check next, and the device page tab that shows it (``tab``: an id of
``DEVICE_TABS`` in ``lib/devicePath.ts``, or None when the alert is not
about one device's data). ``guidance_for`` picks the entry of one alert, or
of one host health reason (``netcontrol.host_health``):

1. a built-in syslog or trap rule's alert (metric ``syslog_<key>`` or
   ``trap_<key>``, ``syslog_rules.metric_name``): the rule's entry;
2. a built-in poll check's metric (``host_down``, ``cpu``, ``route_churn``,
   ...): the metric's entry;
3. else the alert type's entry (``threshold``, ``status``, ``vendor_alert``,
   ...);
4. else, for a health reason without an alert, its kind's entry;
5. else the general entry (``key`` ``general``).

Every alert type the code raises has an entry: ``tests/test_alert_guidance.py``
finds them in the source and fails on a new type without one. The alert
routes (``GET /api/monitoring/alerts/{id}`` ``guidance``, the list's
``guidance_key``, ``GET /api/monitoring/alert-guidance``), the host health
reasons and the MCP ``list_alerts`` tool return it. No I/O here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The device page tabs an entry may point at (DEVICE_TABS in the frontend).
DEVICE_TABS: tuple[str, ...] = ("overview", "interfaces", "routes", "flow", "timeline", "compliance", "hardware")

# The sources of the syslog and trap rules (``syslog_rules.ALERT_TYPE``,
# ``trap_rules.SOURCE``): a rule's alert metric is ``<source>_<key>``.
RULE_SOURCES: tuple[str, ...] = ("syslog", "trap")

GENERAL_KEY = "general"


def _entry(
    title: str, description: str, causes: tuple[str, ...], checks: tuple[str, ...], tab: str | None
) -> dict[str, Any]:
    return {"title": title, "description": description, "causes": causes, "checks": checks, "tab": tab}


# ── Alert types (``monitoring_alerts.alert_type``) ───────────────────────────
ALERT_TYPE_ENTRIES: dict[str, dict[str, Any]] = {
    "threshold": _entry(
        "A value crossed its threshold",
        "A measured value (CPU, memory, an interface's use or rate, a vendor reading) went past the limit "
        "an alert rule or a built-in check compares it with.",
        (
            "A real rise in load: more traffic, a busy process, a backup or scan running.",
            "A threshold set too close to the device's normal level.",
            "A fault making the device work harder (a loop, a flood, a stuck process).",
        ),
        (
            "Open the value over time on this alert: a short spike or a steady climb?",
            "Compare with the device's other metrics on its Overview at the same time.",
            "If the level is normal for this device, raise the rule's threshold rather than acknowledging it again.",
        ),
        "overview",
    ),
    "status": _entry(
        "Something changed state",
        "The poll read a state that is not the healthy one: a device, interface, tunnel, module, power "
        "supply or other part is down or failed.",
        (
            "The part failed or lost power.",
            "A cable, optic or upstream link was disconnected.",
            "An operator shut it down or changed its configuration.",
        ),
        (
            "Read the message: it names the part and its state.",
            "Check the device's Timeline for a change or syslog message at the same time.",
            "Check the part itself on the Interfaces or Hardware tab.",
        ),
        "timeline",
    ),
    "event": _entry(
        "The device reported an event",
        "A one-time event read from the device: a restart, an HA switchover, a spanning tree or "
        "neighbor change, or another state change worth knowing about.",
        (
            "A planned reload, upgrade or failover.",
            "A crash, power loss or watchdog reset.",
            "A change on a neighbor that this device saw.",
        ),
        (
            "Check the Timeline for changes and syslog messages around the event.",
            "Ask whether a change or maintenance was planned at that time.",
            "If it repeats, look at the device's uptime and its crash or log files.",
        ),
        "timeline",
    ),
    "syslog": _entry(
        "A syslog rule matched",
        "The device sent a syslog message that a syslog alert rule (built-in or your own) raises an alert on.",
        (
            "The condition the message reports (a link, neighbor, power or hardware fault).",
            "A custom rule matching more messages than it should.",
        ),
        (
            "Read the matched message on the device's Timeline (Kind: Syslog).",
            "Open the rule under Monitoring > Configure > Rules (Kind: Syslog) to see what it matches.",
        ),
        "timeline",
    ),
    "trap": _entry(
        "An SNMP trap rule matched",
        "The device sent an SNMP trap that a trap alert rule (built-in or your own) raises an alert on.",
        (
            "The condition the trap reports.",
            "A custom trap rule matching more traps than it should.",
        ),
        (
            "Read the trap under Monitoring > Events.",
            "Open the rule under Monitoring > Configure > Rules (Kind: Trap).",
        ),
        "timeline",
    ),
    "sla_breach": _entry(
        "An SLA target was missed",
        "The availability, latency or loss measured over the target's window is worse than the SLA target allows.",
        (
            "Outages in the window add up past the allowed downtime.",
            "A slow or lossy path to the device or service.",
            "A target stricter than what the device or link can deliver.",
        ),
        (
            "Open Monitoring > Availability & SLA (SLA) and the outages of the window.",
            "Fix the outages behind it first; the measure recovers as the window moves on.",
            "If the target is wrong for this device, change it under Configure > SLA Targets.",
        ),
        "timeline",
    ),
    "baseline_deviation": _entry(
        "A value left its normal range",
        "A metric moved far from its learned baseline for this time of day (by its z-score), even without "
        "crossing a fixed threshold.",
        (
            "A change in traffic or load pattern.",
            "A new workload or a moved user group.",
            "A baseline learned from too little or unusual history.",
        ),
        (
            "Open the metric on the device's Overview and compare with the same hour on other days.",
            "Check the Timeline for a change just before it started.",
        ),
        "overview",
    ),
    "running_check": _entry(
        "A running state check failed",
        "A check that compares what the device reports now (a show command, its routing neighbors, its gateway "
        "role, a route or a polled value) with an expected value found something else.",
        (
            "A neighbor, link or redundancy peer was lost, or a route was withdrawn.",
            "A change on the device or on one it depends on.",
            "The expected value no longer fits the network.",
        ),
        (
            "Read the message: it says what was found and what was expected.",
            "Run the show commands of this alert and compare them with the check.",
            "If the new state is right, change the expected value under Monitoring > Configure > Rules "
            "(Kind: Running state checks).",
        ),
        "timeline",
    ),
    "design_check": _entry(
        "A design check failed",
        "A check that compares several devices with each other (both ends of a link, the members of a "
        "gateway group, a set of devices that must agree) found a difference.",
        (
            "A setting changed on one device and not on the other: speed, duplex, MTU, VLANs or a routing setting.",
            "A device, port or link was added or replaced without the settings of its peers.",
            "One of the devices was last collected before a change, so an old value is compared.",
        ),
        (
            "Read the message: it names the devices, the ports and the value found on each.",
            "Collect the devices again, so both values are current, then run the check again.",
            "Change the device that differs from the design. If the difference is accepted for a while, "
            "give the check an exception with a reason and an end date.",
        ),
        "interfaces",
    ),
    "flow": _entry(
        "Flow traffic crossed its threshold",
        "The flow records of a talker, an application or an interface added up to more than the rate a "
        "flow alert rule allows over its window.",
        (
            "A backup, replication or large transfer running.",
            "A host infected or misconfigured and sending far more than usual.",
            "A threshold set below the normal level of that traffic.",
        ),
        (
            "Open Network Tools > Traffic Analysis for the same window: which talkers and conversations make it up?",
            "Check the conversations of the address or application to see who it talks to.",
            "If the level is normal, raise the rule's threshold or lengthen its window.",
        ),
        "flow",
    ),
    "anomaly": _entry(
        "A spanning tree anomaly",
        "The device's spanning tree reported something unexpected for a VLAN: a new root bridge, a "
        "root port change or a burst of topology changes.",
        (
            "A switch with a better (lower) bridge priority was connected.",
            "A link failed and spanning tree moved the root port.",
            "A loop or a flapping port causing repeated topology changes.",
        ),
        (
            "Check which bridge is root now and whether it should be.",
            "Look for flapping ports on the device's Interfaces tab.",
            "Check the Timeline for link and spanning tree messages.",
        ),
        "interfaces",
    ),
    "churn": _entry(
        "Too much change",
        "Something changed too often in a short time: routes in the routing table, or spanning tree topology.",
        (
            "A flapping link or neighbor re-learning routes.",
            "An unstable upstream (a route source going up and down).",
            "A loop causing repeated topology changes.",
        ),
        (
            "Open the device's Routes tab and its route history.",
            "Look for flapping interfaces and neighbor resets on the Timeline.",
        ),
        "routes",
    ),
    "certificate": _entry(
        "A certificate needs attention",
        "A TLS certificate Plexus checks is expiring, expired, uses a weak key or was replaced.",
        (
            "The certificate was not renewed in time.",
            "Automatic renewal failed.",
            "A new certificate was installed (replaced) or an old one has a weak key.",
        ),
        (
            "Open the certificate on the device's Hardware tab (Certificates).",
            "Renew or replace it, then use Check now to read it again.",
        ),
        "hardware",
    ),
    "synthetic_probe": _entry(
        "A probe is failing",
        "A synthetic probe (ping, TCP, HTTP or DNS check) is down, too slow, or its certificate check failed.",
        (
            "The target is down or not listening.",
            "A firewall or route change blocks the probe.",
            "The target is slow or overloaded.",
        ),
        (
            "Open the probe under Monitoring > Services (Probes) and read its last results.",
            "Test the target from another place to tell a target fault from a path fault.",
        ),
        None,
    ),
    "path_test": _entry(
        "A path test is failing",
        "A path test no longer reaches its destination, or reaches it by a different path or too slowly.",
        (
            "A link or device on the path is down.",
            "A routing or firewall change.",
            "Congestion on the path.",
        ),
        (
            "Open the path test under Monitoring > Services (Path tests) to see the last hop that answered.",
            "Check the device of that hop and the link after it.",
        ),
        None,
    ),
    "saved_path": _entry(
        "A saved path changed",
        "The trace of a saved path gives another verdict or takes other hops than expected.",
        (
            "A route, rule or NAT change on a device of the path.",
            "A device or link on the path is down, or its data could not be read.",
            "A planned change that the saved path was not told about.",
        ),
        (
            "Open the saved path on the Topology map and compare its newest run with the expected one.",
            "Check the first device where the two runs differ: its routes, rules and recent configuration changes.",
            "If the new path is right, accept it as expected.",
        ),
        None,
    ),
    "single_point": _entry(
        "A backup was lost",
        "A device, link or circuit that had a backup is now a single point of failure: the check of the map found "
        "that its loss alone would take down a service, cut a saved path or cut devices off.",
        (
            "The other link, device or circuit that carried the backup is down.",
            "A route, a redundancy group or a standby unit that the backup path needs changed or is not ready.",
            "A service lost the other member of a redundancy group.",
        ),
        (
            "Open Topology and simulate the failure of what the alert names to see what its loss would cut off.",
            "Look for a down link, device or circuit beside it, and for other open alerts on those devices.",
            "If it is meant to have no backup, accept it as a known single point with the reason.",
        ),
        None,
    ),
    "watched_address": _entry(
        "A watched address appeared or moved",
        "A MAC address on the watch list was seen after being away, or on another switch port than before.",
        (
            "The device was plugged in, switched on or carried to another place.",
            "Another device uses the same address.",
            "A cable between a wall socket and the switch was moved.",
        ),
        (
            "Open the address under Network Tools > MAC Tracking to see its ports and history.",
            "Check whether the device was expected at the place the alert names.",
        ),
        None,
    ),
    "new_address": _entry(
        "An address was seen for the first time",
        "A MAC address that a new-address rule had never seen in its scope is on the network.",
        (
            "A new or replaced device.",
            "A phone or laptop with a private Wi-Fi address, which changes.",
            "A device nobody approved.",
        ),
        (
            "Open the address under Network Tools > MAC Tracking to see its port, VLAN and IP address.",
            "Find the device on that port. If nobody knows it, shut the port down.",
        ),
        None,
    ),
    "service_status": _entry(
        "A service is down or degraded",
        "A business service Plexus watches is down or degraded because some of its members (devices, "
        "interfaces, probes) are.",
        (
            "One or more members of the service failed.",
            "A shared dependency (a link, a firewall) is down.",
        ),
        (
            "Open the service under Monitoring > Services to see which members are failing.",
            "Fix the failing members; the service clears with them.",
        ),
        None,
    ),
    "topology_availability": _entry(
        "An integration entity is down",
        "A device, site, link or tunnel that an integration (Meraki, Cato, a cloud account) reports a state "
        "for went down, degraded or changed state.",
        (
            "The entity lost power or connectivity.",
            "A WAN or tunnel outage at a site.",
            "The vendor stopped reporting it (removed, renamed, or the collection failed).",
        ),
        (
            "Open the entity under Monitoring > Availability & SLA (Integrations).",
            "Check the vendor's own dashboard for the same entity.",
            "Check the source's last read time: an old read can show a stale state.",
        ),
        None,
    ),
    "meraki_alert": _entry(
        "Meraki raised an alert",
        "An alert from the Meraki dashboard's alert feed for a device or network.",
        ("The condition the Meraki alert names (a device down, a port or power fault, high usage).",),
        (
            "Open the alert's entry under Monitoring > Alerts (Source: Meraki) and read its details.",
            "Check the device in the Meraki dashboard.",
        ),
        "timeline",
    ),
    "vendor_alert": _entry(
        "A vendor feed raised an alert",
        "An alert from a vendor's own alert feed (the Cato events feed, AWS or Azure alerts).",
        ("The condition the vendor's alert names.",),
        (
            "Open the entry under Monitoring > Alerts with its Source to read the vendor's details.",
            "Check the same alert in the vendor's console.",
        ),
        None,
    ),
    "cato_egress": _entry(
        "Cato egress is not allowed by a cloud",
        "The Cato egress check found traffic leaving through Cato that a cloud account's allow-list or "
        "security rules would not allow.",
        (
            "A Cato egress address changed or was added.",
            "A cloud security group, NSG or firewall rule was changed.",
        ),
        (
            "Open the finding under Monitoring > Alerts (Source: Cato checks).",
            "Compare the Cato egress addresses with the cloud allow-list it names.",
        ),
        None,
    ),
    "cato_shared_host": _entry(
        "A Cato shared host is not reachable in Azure",
        "The Cato shared hosts check found a Shared Hosts rule whose address Azure would not route or allow.",
        (
            "An Azure route, NSG or firewall rule changed.",
            "The Cato system range or a shared host address changed.",
        ),
        (
            "Open the finding under Monitoring > Alerts (Source: Cato checks).",
            "Check the Azure routes and security rules it names.",
        ),
        None,
    ),
    "opnsense_rule_change": _entry(
        "A risky firewall rule change",
        "A new OPNsense configuration made a filter rule any-to-any, or left a rule shadowed by another.",
        (
            "A rule was added or widened to pass any to any.",
            "A new or moved rule now covers an older one.",
        ),
        (
            "Compare the firewall's last two configuration backups.",
            "Confirm the change was intended; narrow or reorder the rule if not.",
        ),
        "timeline",
    ),
    "security_event": _entry(
        "An intrusion detection event",
        "The IDS or IPS reported a security event that an alert is raised on.",
        (
            "An attack, scan or malware traffic.",
            "A false positive from a broad signature.",
        ),
        (
            "Open the event under Monitoring > Events (Security) for its source, destination and signature.",
            "Check whether the source address is known; block it or tune the signature.",
        ),
        "timeline",
    ),
    "dhcp_pool": _entry(
        "A DHCP pool is filling up",
        "A DHCP pool's leases are close to (or at) its size; new clients may get no address.",
        (
            "More clients than the pool was sized for.",
            "Long lease times keeping old leases.",
            "A rogue or looping client taking many leases.",
        ),
        (
            "Open the pool under Monitoring > Capacity (DHCP pools).",
            "Shorten the lease time, widen the pool or split the subnet.",
        ),
        None,
    ),
    "ipam_subnet_full": _entry(
        "A subnet is nearly full",
        "An IPAM subnet's used addresses passed its fill threshold.",
        (
            "Growth in devices on the subnet.",
            "Stale addresses never released.",
        ),
        (
            "Open the subnet in IPAM and check which addresses are still in use.",
            "Reclaim stale addresses or plan a larger subnet.",
        ),
        None,
    ),
    "ipam_ip_conflict": _entry(
        "Two devices use one IP address",
        "Devices on one subnet hold the same IP address with different MAC addresses.",
        (
            "A fixed address also handed out by DHCP.",
            "A new or replaced device given an address already in use.",
        ),
        (
            "Open Seen on the network with two MACs in IPAM for both MAC addresses and the devices that see them.",
            "Find both devices and give one of them another address.",
        ),
        None,
    ),
    "hardware_lifecycle": _entry(
        "Hardware is at or near end of life",
        "A device's model passed (or is close to) an end-of-life milestone, or its support contract ended.",
        (
            "The vendor announced end of sale, software maintenance, security fixes or support.",
            "The support contract expired or does not cover the device.",
        ),
        (
            "Open the device's Hardware tab for its lifecycle stage and contract.",
            "Plan the replacement or renew the contract.",
        ),
        "hardware",
    ),
    "software_vulnerability": _entry(
        "Running software has a known vulnerability",
        "The software version a device runs matches a vendor security advisory.",
        ("The device runs a version an advisory lists as affected.",),
        (
            "Open Software Versions to read the advisory and the fixed releases.",
            "Plan an upgrade, or check whether the affected feature is in use.",
        ),
        "overview",
    ),
    "poller": _entry(
        "A remote poller is offline",
        "A remote polling agent has not checked in; the devices it polls are not being polled.",
        (
            "The poller's host is down or lost its network.",
            "The agent stopped or cannot reach Plexus.",
        ),
        (
            "Check the poller host and its agent service.",
            "Check the path from the poller to Plexus (proxy, firewall, certificate).",
        ),
        None,
    ),
    # netcontrol/poller_health.py: Plexus's own poll loop behind.
    "poller_behind": _entry(
        "Plexus's poll loop is behind",
        "The monitoring poll loop of this Plexus server has not finished a sweep in the set number of "
        "poll intervals; devices are not polled on time.",
        (
            "A sweep is stuck on devices that do not answer within the per-device timeout.",
            "The server is overloaded (CPU, memory) or its database is slow.",
            "Too many devices for the poll concurrency and interval.",
        ),
        (
            "Open Settings > System > System health: the recent sweeps and how long each took.",
            "Check the server's CPU, memory and database, and the server log for poll errors.",
            "Raise the poll interval, or move devices to a remote poller.",
        ),
        None,
    ),
    "host_monitor": _entry(
        "The local collector reported a problem",
        "The Ubuntu host collector reported a posture problem on the Plexus server (disk, memory, a "
        "service, or a package with a known CVE).",
        (
            "A disk or memory running low.",
            "A service stopped.",
            "An installed package with a known vulnerability.",
        ),
        (
            "Read the collector's report and the condition the alert names.",
            "Fix the condition on the server; the alert clears at the next report.",
        ),
        None,
    ),
    "server_agent": _entry(
        "A server agent reported a problem",
        "A Linux or Windows server agent reported a problem (a full disk or volume, a stopped service, a "
        "package with a known CVE), or stopped reporting.",
        (
            "A resource running low or a service stopped on that server.",
            "An installed package with a known vulnerability.",
            "The agent cannot reach Plexus.",
        ),
        (
            "Open the server's last report and read the condition the alert names.",
            "Fix it on the server; the alert clears at the next report.",
        ),
        None,
    ),
    "ap_needs_location": _entry(
        "An access point needs a location",
        "An access point imported to a floor plan has no position on its floor.",
        ("The AP had no map position or GPS position in the import.",),
        ("Open the floor plan and place the access point.",),
        None,
    ),
}

# ── Built-in syslog and trap rules (``syslog_rules.BUILTIN_RULES``,
# ``trap_rules.TRAP_RULES``), by rule key ────────────────────────────────────
_NEIGHBOR_CAUSES = (
    "The link to the neighbor went down.",
    "The neighbor reloaded or its routing process restarted.",
    "A mismatch in timers, authentication, area or AS settings.",
)
_NEIGHBOR_CHECKS = (
    "Check the interface to the neighbor on the Interfaces tab.",
    "Check the Routes tab for routes lost with the neighbor.",
    "Read the messages on the Timeline for the reason the session dropped.",
)
_ENV_CHECKS = (
    "Open the device's Hardware tab for the component's state.",
    "Check the room's power and cooling.",
)

RULE_ENTRIES: dict[str, dict[str, Any]] = {
    "link_flap": _entry(
        "An interface is flapping",
        "An interface went down several times in a few minutes.",
        (
            "A bad cable, optic or patch panel port.",
            "A duplex or speed mismatch.",
            "The device at the other end restarting or power cycling.",
        ),
        (
            "Open the interface on the Interfaces tab: errors, CRC and drops.",
            "Check the cable and optic; check the far end's log.",
        ),
        "interfaces",
    ),
    "link_down": _entry(
        "An interface went down",
        "The device reported an interface going down.",
        (
            "A cable unplugged or cut, or the far end powered off.",
            "An optic failed.",
            "An operator shut the port.",
        ),
        (
            "Open the interface on the Interfaces tab.",
            "Check the far end and the cable; check the Timeline for a configuration change.",
        ),
        "interfaces",
    ),
    "ospf_neighbor": _entry(
        "An OSPF neighbor changed state",
        "An OSPF adjacency went down or is not full.",
        _NEIGHBOR_CAUSES,
        _NEIGHBOR_CHECKS,
        "routes",
    ),
    "bgp_neighbor": _entry(
        "A BGP session went down",
        "A BGP peer session left the Established state.",
        (
            "The link or path to the peer went down.",
            "The peer reset the session (hold timer expired, a notification, a policy change).",
            "Too many prefixes received, or an authentication mismatch.",
        ),
        (
            "Check the Routes tab for routes lost with the peer.",
            "Read the notification or reason in the message on the Timeline.",
            "Check reachability to the peer address.",
        ),
        "routes",
    ),
    "eigrp_neighbor": _entry(
        "An EIGRP neighbor changed state",
        "An EIGRP neighbor went down or was reset.",
        _NEIGHBOR_CAUSES,
        _NEIGHBOR_CHECKS,
        "routes",
    ),
    "isis_adjacency": _entry(
        "An IS-IS adjacency changed state",
        "An IS-IS adjacency went down.",
        _NEIGHBOR_CAUSES,
        _NEIGHBOR_CHECKS,
        "routes",
    ),
    "power_supply": _entry(
        "A power supply failed",
        "A power supply failed, was removed or lost its input.",
        (
            "The supply's power feed or circuit was lost.",
            "The supply failed.",
        ),
        _ENV_CHECKS,
        "hardware",
    ),
    "fan": _entry(
        "A fan failed",
        "A fan or fan tray failed or was removed.",
        ("The fan failed or the tray is not seated.",),
        _ENV_CHECKS,
        "hardware",
    ),
    "temperature": _entry(
        "The device is too hot",
        "A temperature sensor passed its warning or critical level.",
        (
            "Room cooling failed or airflow is blocked.",
            "A failed fan.",
        ),
        _ENV_CHECKS,
        "hardware",
    ),
    "module": _entry(
        "A module failed or was removed",
        "A line card, module or stack member failed, was removed or reset.",
        (
            "The module failed or is not seated.",
            "A software fault reset the module.",
        ),
        (
            "Open the device's Hardware tab for the module's state.",
            "Reseat or replace the module; check the Timeline for a reset reason.",
        ),
        "hardware",
    ),
    "ha_switchover": _entry(
        "A high-availability failover happened",
        "The redundant pair switched its active unit (or supervisor).",
        (
            "The active unit failed, reloaded or lost a monitored interface.",
            "An operator forced a failover.",
        ),
        (
            "Check why the old active unit failed on the Timeline.",
            "Confirm both units are healthy and in sync again.",
        ),
        "timeline",
    ),
    "device_restart": _entry(
        "The device restarted",
        "The device reloaded or came back up.",
        (
            "A planned reload or upgrade.",
            "A crash, power loss or watchdog reset.",
        ),
        (
            "Check the Timeline for the reload reason and any change before it.",
            "If it was not planned, check the power and the device's crash files.",
        ),
        "timeline",
    ),
    "auth_failure": _entry(
        "Repeated sign-in failures",
        "The device logged failed sign-ins.",
        (
            "Someone mistyping or using an old password.",
            "A script or system with stale credentials.",
            "A password-guessing attempt.",
        ),
        (
            "Read the source address in the messages on the Timeline.",
            "Block the source if it is not known; update the credentials of a known system.",
        ),
        "timeline",
    ),
    "snmp_auth_failure": _entry(
        "SNMP authentication failures",
        "The device received SNMP requests with a wrong community or credentials.",
        (
            "A poller or tool using an old community or SNMPv3 user.",
            "Scanning of the network.",
        ),
        (
            "Find the sending address in the trap.",
            "Update that system's SNMP settings, or block it if it is not known.",
        ),
        "timeline",
    ),
    "stp_root_change": _entry(
        "The spanning tree root changed",
        "A new root bridge was elected for a VLAN.",
        (
            "A switch with a better bridge priority was connected.",
            "The old root failed or lost its links.",
        ),
        (
            "Check which bridge is root now and whether it should be.",
            "Set root guard or bridge priorities so the right switch stays root.",
        ),
        "interfaces",
    ),
    "stp_topology_change": _entry(
        "Spanning tree topology changes",
        "The spanning tree topology changed, flushing learned addresses.",
        (
            "A port without portfast going up or down.",
            "A flapping link.",
        ),
        (
            "Find the port that triggered it in the messages on the Timeline.",
            "Enable portfast on edge ports; fix a flapping link.",
        ),
        "interfaces",
    ),
    "stp_guard": _entry(
        "A spanning tree guard blocked a port",
        "BPDU guard, root guard or loop guard blocked a port.",
        (
            "A switch connected to an edge port.",
            "A loop or a one-way link.",
        ),
        (
            "Find the port in the message; check what is connected to it.",
            "Remove the cause, then bring the port back.",
        ),
        "interfaces",
    ),
    "port_err_disabled": _entry(
        "A port was error-disabled",
        "The device shut a port because of an error condition.",
        ("BPDU guard, port security, a link flap or a UDLD failure.",),
        (
            "Read the cause in the message on the Timeline.",
            "Fix the cause, then bring the port back (or let automatic recovery do it).",
        ),
        "interfaces",
    ),
    "port_security": _entry(
        "A port security violation",
        "A port saw a MAC address its port security does not allow.",
        (
            "A new or moved device plugged into a secured port.",
            "A hub or unmanaged switch behind the port.",
        ),
        (
            "Find the port and the MAC address in the message.",
            "Allow the device, or remove it.",
        ),
        "interfaces",
    ),
    "storm_control": _entry(
        "A traffic storm on a port",
        "Storm control saw broadcast, multicast or unicast traffic past its level on a port.",
        (
            "A loop.",
            "A faulty network card or a misbehaving device.",
        ),
        (
            "Find the port in the message and what is connected to it.",
            "Look for a loop; check the port's rates on the Interfaces tab.",
        ),
        "interfaces",
    ),
    "mac_flap": _entry(
        "A MAC address is flapping",
        "The same MAC address is learned on two ports in turn.",
        (
            "A loop.",
            "A device with two active links not bundled together.",
        ),
        (
            "Find the two ports in the message.",
            "Look for a loop or a misconfigured bundle.",
        ),
        "interfaces",
    ),
    "duplex_mismatch": _entry(
        "A duplex mismatch",
        "The two ends of a link run different duplex settings.",
        ("One end set by hand, the other left to negotiate.",),
        (
            "Set both ends the same (both auto, or both fixed).",
            "Check the interface's errors on the Interfaces tab.",
        ),
        "interfaces",
    ),
    "hsrp_state": _entry(
        "A gateway redundancy state changed",
        "An HSRP or VRRP group changed its active router.",
        (
            "The active router or its tracked interface went down.",
            "A priority or preemption change.",
        ),
        (
            "Check the tracked interfaces on both routers.",
            "Confirm the right router is active.",
        ),
        "interfaces",
    ),
    "ipsec_tunnel": _entry(
        "An IPsec tunnel went down",
        "A VPN tunnel to a peer went down.",
        (
            "The peer or the path to it is down.",
            "A key exchange failure (a changed key, proposal or certificate).",
        ),
        (
            "Check the peer is reachable.",
            "Read the negotiation messages on the Timeline.",
        ),
        "interfaces",
    ),
    "ip_sla": _entry(
        "An IP SLA operation failed",
        "An IP SLA probe on the device timed out or passed its threshold.",
        ("The target or the path to it is down or slow.",),
        (
            "Check the target and the path the probe uses.",
            "Check the Routes tab for a tracked route that was withdrawn.",
        ),
        "routes",
    ),
    "poe_fault": _entry(
        "A PoE fault",
        "Power over Ethernet failed or was denied on a port.",
        (
            "The powered device asks for more than the port or switch budget can give.",
            "A faulty cable or powered device.",
        ),
        (
            "Find the port in the message and check its powered device.",
            "Check the switch's PoE budget on the Hardware tab.",
        ),
        "interfaces",
    ),
    "optic_power": _entry(
        "Optic power out of range",
        "An optic's transmit or receive light level is outside its thresholds.",
        (
            "A dirty or damaged fiber or connector.",
            "A failing optic, or the wrong optic type for the distance.",
        ),
        (
            "Clean the connectors; check the far end's optic.",
            "Check the interface's errors on the Interfaces tab.",
        ),
        "interfaces",
    ),
    "aaa_server": _entry(
        "An AAA server is not answering",
        "The device marked a RADIUS or TACACS+ server dead.",
        (
            "The server is down or unreachable.",
            "A shared key mismatch.",
        ),
        (
            "Check the server and the path to it.",
            "Check the device can still sign in operators (local fallback).",
        ),
        "timeline",
    ),
    "ntp_sync": _entry(
        "Time sync lost",
        "The device lost sync with its NTP servers.",
        (
            "The NTP servers are unreachable or not answering.",
            "An authentication or access-list problem.",
        ),
        (
            "Check the NTP servers and the path to them.",
            "Wrong time breaks logs, certificates and authentication.",
        ),
        "timeline",
    ),
    "license_expiry": _entry(
        "A license is expiring",
        "A feature or software license is expiring or has expired.",
        (
            "The license was not renewed.",
            "The device cannot reach its licensing server.",
        ),
        ("Renew the license, or check the device's licensing status.",),
        "hardware",
    ),
    "certificate_expiry": _entry(
        "A device certificate is expiring",
        "A PKI certificate on the device expires soon, has expired or failed to renew.",
        ("Automatic renewal failed or is not set up.",),
        (
            "Check the trustpoint the message names and renew it.",
            "Check the device's certificates on the Hardware tab.",
        ),
        "hardware",
    ),
    "software_fault": _entry(
        "A software crash or memory failure",
        "A memory allocation failed, or a process or the device crashed.",
        (
            "A software bug.",
            "Memory running out (a leak or too much load).",
        ),
        (
            "Check memory on the Overview and the Timeline around the fault.",
            "Look up the crash in the vendor's bug search; plan an upgrade if it is known.",
        ),
        "overview",
    ),
}

# ── Built-in poll checks (``monitoring_alerts.metric``) ───────────────────────
_ROUTE_CHECKS = (
    "Open the device's Routes tab and its route history.",
    "Check the neighbors and links the routes came from.",
)

METRIC_ENTRIES: dict[str, dict[str, Any]] = {
    "host_down": _entry(
        "The device is down",
        "The device stopped answering its polls.",
        (
            "The device lost power or crashed.",
            "Its upstream link or the path from the poller is down.",
            "Its management address or SNMP settings changed.",
        ),
        (
            "Ping the device from another place to tell a device fault from a path fault.",
            "Check the upstream device and the link to it.",
            "Check the console or power if nothing answers.",
        ),
        "overview",
    ),
    "host_unreachable": _entry(
        "The device is unreachable behind a down device",
        "The device is not answering, and a device it depends on is down: it is most likely cut off, not down.",
        ("The parent device or link it sits behind is down.",),
        (
            "Fix the down device it is behind first.",
            "Check this device again once its parent is back.",
        ),
        "overview",
    ),
    "host_flapping": _entry(
        "The device is flapping",
        "The device keeps going down and coming back. Its down and recovery notices are held back until it "
        "has not changed for the flapping window.",
        (
            "Unstable power, or a device restarting over and over.",
            "A flapping uplink, or a lossy path from the poller.",
            "An overloaded device that answers some polls and not others.",
        ),
        (
            "Read the uptime on the device's Overview: a restart points to power or software.",
            "Check the uplink's errors and state on the upstream device.",
            "Look at packet loss and response time over time.",
        ),
        "timeline",
    ),
    "interface_flapping": _entry(
        "An interface is flapping",
        "A port of the device keeps going down and coming back up. Its down and recovery notices are held back "
        "until it has not changed for the flapping window.",
        (
            "A bad cable, connector or optic.",
            "The device on the other end restarting or losing power.",
            "A speed, duplex or energy saving mismatch.",
        ),
        (
            "Check the port's errors and the log on the device.",
            "Check the device connected to the port.",
            "Reseat or replace the cable or optic.",
        ),
        "interfaces",
    ),
    "topology flapping": _entry(
        "A collected device, link or tunnel is flapping",
        "An integration keeps reporting it down and up again. Its down and recovery notices are held back "
        "until it has not changed for the flapping window.",
        (
            "An unstable internet line or cable at one end.",
            "A device restarting over and over, or unstable power.",
            "A tunnel renegotiating because of loss, or mismatched settings.",
        ),
        (
            "Open the entity and read its state history.",
            "Check the loss and latency of the link and the line at both ends.",
            "Check the device's event log in the vendor's own interface.",
        ),
        None,
    ),
    "not_polled": _entry(
        "The device has not been polled",
        "Plexus has not stored a poll of the device for several of its poll intervals, so its state is out of "
        "date: it may be down without showing it.",
        (
            "The monitoring poll is stuck or overloaded (too many devices for the poll concurrency).",
            "The device was left out of the poll (its group, its address, a setting).",
        ),
        (
            "Check the server log for monitoring poll errors.",
            "Press Poll Now on the Monitoring page and see whether the device is polled.",
            "Check the poll concurrency and per-device timeout in Settings > Monitoring.",
        ),
        "overview",
    ),
    "cpu": _entry(
        "CPU is high",
        "The device's CPU use passed the built-in CPU threshold.",
        (
            "Heavy control-plane traffic (routing churn, ARP or broadcast storms).",
            "A busy process (SNMP walks, logging, a scan).",
            "A software bug.",
        ),
        (
            "Open CPU on the Overview: a short spike or a steady climb?",
            "Check the Timeline for a change or storm at the same time.",
        ),
        "overview",
    ),
    "memory": _entry(
        "Memory is high",
        "The device's memory use passed the built-in memory threshold.",
        (
            "A large routing or MAC table.",
            "A memory leak in the running software.",
        ),
        (
            "Open memory on the Overview: a slow, steady climb points to a leak.",
            "Look up a leak in the vendor's bug search; plan a reload or upgrade.",
        ),
        "overview",
    ),
    "interface_down": _entry(
        "Interfaces are down",
        "The poll found interfaces that are down but not shut by an operator.",
        (
            "Cables unplugged or far ends powered off.",
            "Failed optics.",
        ),
        (
            "Open the Interfaces tab and filter on down interfaces.",
            "Mark ports that are meant to be down as not critical, or shut them.",
        ),
        "interfaces",
    ),
    "interface_critical_down": _entry(
        "A critical interface is down",
        "An interface marked critical is down.",
        (
            "A cable, optic or far-end fault.",
            "An operator shut the port.",
        ),
        (
            "Open the interface on the Interfaces tab.",
            "Check the far end and the cable.",
        ),
        "interfaces",
    ),
    "vpn_down": _entry(
        "VPN tunnels are down",
        "The poll found VPN tunnels that are down.",
        (
            "The peer or the path to it is down.",
            "A key exchange failure.",
        ),
        (
            "Check the peers it names and the path to them.",
            "Read the tunnel messages on the Timeline.",
        ),
        "interfaces",
    ),
    "module_down": _entry(
        "A module is down",
        "A module, line card or stack member is not in a healthy state.",
        ("The module failed, is not seated or was reset.",),
        ("Open the device's Hardware tab for the module's state.",),
        "hardware",
    ),
    "supervisor_redundancy": _entry(
        "Supervisor redundancy lost",
        "The standby supervisor is missing or not ready.",
        ("The standby failed, was removed or is still booting.",),
        ("Open the device's Hardware tab for both supervisors.",),
        "hardware",
    ),
    "qos_class_drops": _entry(
        "A QoS class is dropping traffic",
        "A QoS class is dropping packets on an interface.",
        (
            "The class's traffic is more than its bandwidth or queue allows.",
            "The link is congested.",
        ),
        (
            "Open the interface's Errors and QoS on the Interfaces tab.",
            "Check the link's use; resize the class or the link.",
        ),
        "interfaces",
    ),
    "route_churn": _entry(
        "Routes are changing too often",
        "The routing table changed more than allowed in a short time.",
        (
            "A flapping link or neighbor.",
            "An unstable upstream route source.",
        ),
        _ROUTE_CHECKS,
        "routes",
    ),
    "route_withdrawn": _entry(
        "A watched route was withdrawn",
        "A route you watch is no longer in the routing table.",
        (
            "The neighbor or link that provided it went down.",
            "A routing policy change.",
        ),
        _ROUTE_CHECKS,
        "routes",
    ),
    "route_next_hop_changed": _entry(
        "A watched route changed next hop",
        "A route you watch now goes through a different next hop.",
        (
            "A failover to a backup path.",
            "A routing policy or metric change.",
        ),
        _ROUTE_CHECKS,
        "routes",
    ),
    "route_mass_withdrawal": _entry(
        "Many routes were withdrawn",
        "A large share of the routing table disappeared at once.",
        (
            "A main neighbor or uplink went down.",
            "A routing process restart.",
        ),
        _ROUTE_CHECKS,
        "routes",
    ),
    "poller_offline": ALERT_TYPE_ENTRIES["poller"],
}

# ── Host health reason kinds without an alert (``host_health.KINDS``) ───────
KIND_ENTRIES: dict[str, dict[str, Any]] = {
    "host_down": METRIC_ENTRIES["host_down"],
    "host_unreachable": METRIC_ENTRIES["host_unreachable"],
    "vendor": _entry(
        "The device reports a fault",
        "The device's own status (a UPS's battery or output, a NAS's disks or volumes) reports a fault.",
        (
            "The component the status names failed or is degraded.",
            "A UPS on battery after a power loss.",
        ),
        (
            "Read the vendor status card above the tabs.",
            "Check the component in the vendor's own interface.",
        ),
        "overview",
    ),
    "interface_down": METRIC_ENTRIES["interface_critical_down"],
    "alert": _entry(
        "An open alert",
        "The device has an open alert.",
        ("The condition the alert's message names.",),
        ("Open the alert and read what raised it and its value over time.",),
        "timeline",
    ),
    "sla_missed": ALERT_TYPE_ENTRIES["sla_breach"],
    "certificate": ALERT_TYPE_ENTRIES["certificate"],
    "probe": ALERT_TYPE_ENTRIES["synthetic_probe"],
    "service": ALERT_TYPE_ENTRIES["service_status"],
}

GENERAL_ENTRY: dict[str, Any] = _entry(
    "An alert",
    "Plexus raised an alert. There is no specific guidance for its kind yet.",
    ("The condition the alert's message names.",),
    (
        "Read the message and what raised it.",
        "Check the device's Timeline for changes and messages around the same time.",
    ),
    "timeline",
)


def _with_key(key: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "key": key,
        "title": entry["title"],
        "description": entry["description"],
        "causes": list(entry["causes"]),
        "checks": list(entry["checks"]),
        "tab": entry["tab"],
    }


def rule_key_of(metric: str) -> str | None:
    """The built-in rule key of a syslog or trap rule's alert metric
    (``syslog_link_flap`` -> ``link_flap``), else None."""
    for source in RULE_SOURCES:
        prefix = f"{source}_"
        if metric.startswith(prefix) and metric[len(prefix) :] in RULE_ENTRIES:
            return metric[len(prefix) :]
    return None


def guidance_key(alert_type: str = "", metric: str = "", kind: str = "") -> str:
    """The catalog key of an alert (or a health reason): ``rule:<key>``,
    ``metric:<metric>``, ``type:<alert_type>``, ``kind:<kind>`` or
    ``general``."""
    alert_type = str(alert_type or "")
    metric = str(metric or "")
    if alert_type in RULE_SOURCES or not alert_type:
        rule = rule_key_of(metric)
        if rule is not None:
            return f"rule:{rule}"
    if metric in METRIC_ENTRIES:
        return f"metric:{metric}"
    if alert_type in ALERT_TYPE_ENTRIES:
        return f"type:{alert_type}"
    if kind in KIND_ENTRIES:
        return f"kind:{kind}"
    return GENERAL_KEY


def entry_of(key: str) -> dict[str, Any] | None:
    """The catalog entry of a key ``guidance_key`` gave, with its key."""
    if key == GENERAL_KEY:
        return _with_key(key, GENERAL_ENTRY)
    table, _, name = key.partition(":")
    found = {
        "rule": RULE_ENTRIES,
        "metric": METRIC_ENTRIES,
        "type": ALERT_TYPE_ENTRIES,
        "kind": KIND_ENTRIES,
    }.get(table, {}).get(name)
    return _with_key(key, found) if found is not None else None


def guidance_for(alert_type: str = "", metric: str = "", kind: str = "") -> dict[str, Any]:
    """What an alert means and what to check next: ``{key, title,
    description, causes[], checks[], tab}`` (``tab``: a device page tab id,
    or None)."""
    return entry_of(guidance_key(alert_type, metric, kind)) or _with_key(GENERAL_KEY, GENERAL_ENTRY)


def alert_guidance(alert: Mapping[str, Any]) -> dict[str, Any]:
    """The guidance of an alert row (or a host health reason)."""
    return guidance_for(
        str(alert.get("alert_type") or ""), str(alert.get("metric") or ""), str(alert.get("kind") or "")
    )


def catalog() -> dict[str, dict[str, Any]]:
    """Every entry by its key (``GET /api/monitoring/alert-guidance``)."""
    out = {GENERAL_KEY: _with_key(GENERAL_KEY, GENERAL_ENTRY)}
    for prefix, table in (
        ("type", ALERT_TYPE_ENTRIES),
        ("rule", RULE_ENTRIES),
        ("metric", METRIC_ENTRIES),
        ("kind", KIND_ENTRIES),
    ):
        for name, entry in table.items():
            key = f"{prefix}:{name}"
            out[key] = _with_key(key, entry)
    return out
