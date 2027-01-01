"""
alert_commands.py -- the show commands that collect the evidence of an alert.

Each entry of the "what to check" catalog (``netcontrol.alert_guidance``)
names topics here (``ENTRY_TOPICS``: CPU, the interface, BGP, the log ...),
and each driver the commands of a topic on its platform
(``Driver.show_commands.topics``), every one on the platform's allow list.
``commands_for`` joins the two for one alert on one device type;
``netcontrol.routes.alert_commands`` runs them.

Every catalog entry is in ``ENTRY_TOPICS`` or ``NO_COMMANDS``
(``tests/test_alert_commands.py`` fails on one that is in neither). No I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netcontrol import alert_guidance, interface_rules
from netcontrol.drivers import get_driver
from netcontrol.drivers.show_commands import normalise_command

_INTERFACE = ("interface", "interfaces", "log")
_ROUTES = ("routes", "bgp", "ospf", "eigrp", "isis", "log")
_HARDWARE = ("environment", "modules", "log")

ENTRY_TOPICS: dict[str, tuple[str, ...]] = {
    alert_guidance.GENERAL_KEY: ("system", "interfaces", "log"),
    "type:threshold": ("interface", "interfaces", "cpu", "log"),
    "type:status": ("interface", "interfaces", "log"),
    "type:event": ("system", "log"),
    "type:syslog": ("log", "interfaces"),
    "type:trap": ("log", "interfaces"),
    "type:sla_breach": ("system", "interfaces", "log"),
    "type:baseline_deviation": ("interface", "interfaces", "cpu", "log"),
    "type:running_check": ("gateway", *_ROUTES),
    # What differs is a port, its channel, a neighbour or a route of the devices named.
    "type:design_check": ("interfaces", "neighbors", "port_channel", "ospf", "bgp", "routes", "log"),
    "type:flow": ("interface", "interfaces", "sessions"),
    "type:anomaly": ("spanning_tree", "log"),
    "type:churn": _ROUTES,
    "type:synthetic_probe": ("interfaces", "routes", "log"),
    "type:path_test": ("interfaces", "routes", "log"),
    "type:saved_path": ("interfaces", "routes", "log"),
    # The lost backup is a link or a neighbour beside the device named.
    "type:single_point": ("interfaces", "neighbors", "log"),
    "type:watched_address": ("interfaces", "log"),
    "type:new_address": ("interfaces", "log"),
    "type:service_status": ("interfaces", "log"),
    "type:topology_availability": ("interfaces", "neighbors", "log"),
    "type:meraki_alert": ("system", "interfaces", "log"),
    "type:vendor_alert": ("system", "interfaces", "log"),
    "type:security_event": ("sessions", "log"),
    "type:dhcp_pool": ("dhcp", "log"),
    "rule:link_flap": ("interface", "interfaces", "optics", "neighbors", "log"),
    "rule:link_down": ("interface", "interfaces", "optics", "log"),
    "rule:ospf_neighbor": ("ospf", "interfaces", "routes", "log"),
    "rule:bgp_neighbor": ("bgp", "interfaces", "routes", "log"),
    "rule:eigrp_neighbor": ("eigrp", "interfaces", "routes", "log"),
    "rule:isis_adjacency": ("isis", "interfaces", "routes", "log"),
    "rule:power_supply": _HARDWARE,
    "rule:fan": _HARDWARE,
    "rule:temperature": _HARDWARE,
    "rule:module": ("modules", "environment", "log"),
    "rule:ha_switchover": ("redundancy", "system", "interfaces", "log"),
    "rule:device_restart": ("system", "redundancy", "log"),
    "rule:auth_failure": ("log",),
    "rule:snmp_auth_failure": ("log",),
    "rule:stp_root_change": ("spanning_tree", "log"),
    "rule:stp_topology_change": ("spanning_tree", "interfaces", "log"),
    "rule:stp_guard": ("spanning_tree", "err_disabled", "log"),
    "rule:port_err_disabled": ("err_disabled", "interfaces", "log"),
    "rule:port_security": ("interface", "err_disabled", "mac_table", "log"),
    "rule:storm_control": ("interface", "err_disabled", "spanning_tree", "log"),
    "rule:mac_flap": ("mac_table", "spanning_tree", "port_channel", "log"),
    "rule:duplex_mismatch": ("interface", "neighbors", "log"),
    "rule:hsrp_state": ("gateway", "interfaces", "log"),
    "rule:ipsec_tunnel": ("vpn", "routes", "log"),
    "rule:ip_sla": ("routes", "interfaces", "log"),
    "rule:poe_fault": ("poe", "interface", "log"),
    "rule:optic_power": ("optics", "interface", "log"),
    "rule:aaa_server": ("routes", "interfaces", "log"),
    "rule:ntp_sync": ("ntp", "routes", "log"),
    "rule:license_expiry": ("system", "log"),
    "rule:software_fault": ("system", "memory", "cpu", "log"),
    "metric:cpu": ("cpu", "interfaces", "log"),
    # A flapping device answers some of the time, unlike a down one.
    "metric:host_flapping": ("system", "interfaces", "log"),
    "metric:topology flapping": ("interfaces", "neighbors", "log"),
    "metric:memory": ("memory", "log"),
    "metric:interface_down": ("interfaces", "err_disabled", "log"),
    "metric:interface_flapping": ("interface", "interfaces", "optics", "err_disabled", "log"),
    "metric:interface_critical_down": ("interface", "interfaces", "optics", "err_disabled", "log"),
    "metric:vpn_down": ("vpn", "routes", "log"),
    "metric:module_down": ("modules", "environment", "log"),
    "metric:supervisor_redundancy": ("redundancy", "modules", "log"),
    "metric:qos_class_drops": ("qos", "interface", "log"),
    "metric:route_churn": _ROUTES,
    "metric:route_withdrawn": _ROUTES,
    "metric:route_next_hop_changed": _ROUTES,
    "metric:route_mass_withdrawal": _ROUTES,
    "kind:vendor": _HARDWARE,
    "kind:interface_down": _INTERFACE,
    "kind:alert": ("system", "interfaces", "log"),
    "kind:sla_missed": ("system", "interfaces", "log"),
    "kind:probe": ("interfaces", "routes", "log"),
    "kind:service": ("interfaces", "log"),
}

# Entries no show command helps with: the device does not answer, or the
# matter is not on a device (Plexus itself, a record, a cloud or a server).
NO_COMMANDS: frozenset[str] = frozenset(
    {
        "type:certificate",
        "type:cato_egress",
        "type:cato_shared_host",
        "type:opnsense_rule_change",
        "type:ipam_subnet_full",
        "type:ipam_ip_conflict",
        "type:hardware_lifecycle",
        "type:software_vulnerability",
        "type:poller",
        "type:poller_behind",
        "type:host_monitor",
        "type:server_agent",
        "type:ap_needs_location",
        "rule:certificate_expiry",
        "metric:host_down",
        "metric:host_unreachable",
        "metric:not_polled",
        "metric:poller_offline",
        "kind:host_down",
        "kind:host_unreachable",
        "kind:certificate",
    }
)

# Syslog rules whose alert instance is the interface name alone.
_INTERFACE_RULES = frozenset(
    {"link_flap", "port_security", "storm_control", "duplex_mismatch", "poe_fault", "optic_power"}
)


def alert_interface(alert: Mapping[str, Any]) -> str | None:
    """The interface an alert is about, from its dedup key: a per-interface
    poll alert (``interface_rules.interface_of_alert``) or a syslog rule's
    (``syslog:<rule>:<host>:<interface>``). A trap names only an ifIndex."""
    host_id, key = alert.get("host_id"), str(alert.get("dedup_key") or "")
    if host_id is None:
        return None
    port = interface_rules.interface_of_alert(key)
    if port is not None:
        return port[1] if port[0] == int(host_id) else None
    source, rule, host, name = (*key.split(":", 3), "", "", "", "")[:4]
    if source == "syslog" and rule in _INTERFACE_RULES and host == str(host_id):
        return name or None
    return None


def _fill(template: str, interface: str | None) -> str | None:
    """A topic's command with the alert's interface, or None to leave it out."""
    if "{interface}" in template:
        return normalise_command(template.replace("{interface}", interface)) if interface else None
    return normalise_command(template.replace("{interface?}", interface or ""))


def topics_of(alert: Mapping[str, Any]) -> tuple[str, ...]:
    """The topics of an alert's catalog entry (none: no command helps)."""
    return ENTRY_TOPICS.get(alert_guidance.alert_guidance(alert)["key"], ())


def commands_for(alert: Mapping[str, Any], device_type: str | None) -> list[str]:
    """The show commands of an alert on a device of ``device_type``, in the
    order they are sent: the evidence first, the log last. Empty when the
    entry has none or the platform has no command line."""
    allowed = get_driver(device_type).show_commands
    interface = alert_interface(alert)
    commands: dict[str, None] = {}
    for topic in topics_of(alert):
        for template in allowed.topics.get(topic, ()):
            command = _fill(template, interface)
            if command and allowed.allows(command):
                commands[command] = None
    return list(commands)
