"""Cisco IOS driver (classic, pre-Flexible-NetFlow)."""

from __future__ import annotations

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    CiscoShowInventory,
    CiscoStyleTables,
    Driver,
    NetflowConfig,
    RouteTableCommands,
    register_driver,
)


@register_driver
class CiscoIOSDriver(CiscoShowInventory, CiscoStyleTables, Driver):
    device_types = ("cisco_ios",)
    upgrade_as = "cisco_xe"
    vendor = "cisco"
    display_name = "Cisco IOS"
    show_commands = show.CISCO_IOS

    def route_table_commands(self) -> RouteTableCommands:
        return RouteTableCommands("show ip route summary", "show ip route", "show ip route vrf *")

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        # Classic IOS NetFlow v9 - global export destination + per-interface
        # ingress/egress.  No Flexible NetFlow, so no record/exporter/monitor
        # constructs and the sampling_rate field is ignored (the platform
        # doesn't expose a sampler under this config style).
        cmds = [
            f"ip flow-export destination {cfg.collector_ip} {cfg.collector_port}",
            "ip flow-export version 9",
            "ip flow-export source Loopback0",
        ]
        for intf in cfg.interfaces:
            cmds += [
                f"interface {intf}",
                "ip flow ingress",
                "ip flow egress",
                "exit",
            ]
        return cmds

    def netflow_verify_command(self) -> str:
        return "show ip flow export"

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        return ["write memory"]

    def mac_table_show_command(self) -> str:
        return "show mac address-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlan brief"

    def interface_status_show_command(self) -> str:
        return "show interfaces status"

    def interface_switchport_show_command(self) -> str:
        return "show interfaces switchport"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        return [("cdp", "show cdp neighbors detail"), ("lldp", "show lldp neighbors detail")]

    def snmpv3_show_existing_command(self) -> str:
        return "show running-config | include snmp-server"

    def snmpv3_engine_id_show_command(self) -> str:
        return "show snmp engineID"

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return f"snmp-server engineID local {engine_id}"

    def snmpv3_verify_users_command(self) -> str:
        return "show snmp user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        return "show version | include System Serial Number"

    def parse_serial_number(self, output: str) -> str | None:
        # Typical IOS line: "System Serial Number              : FCW2346L0AJ"
        for line in output.splitlines():
            if "System Serial Number" in line:
                parts = line.split(":", 1)
                if len(parts) == 2 and parts[1].strip():
                    return parts[1].strip()
        return None
