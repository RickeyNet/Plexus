"""Cato Socket (an edge appliance of a cloud network service).

A Socket answers SNMP (HOST-RESOURCES plus a private MIB) and offers no SSH
shell Plexus can use, so it is monitored over SNMP and ICMP only and never
gets a Netmiko session (``cli = False``): jobs, config backups, inventory
collection and the SSH part of the monitoring poll skip it. CPU, memory and
uptime come from the ``cato_socket`` profile in
``netcontrol/routes/metrics_engine.py``.
"""

from __future__ import annotations

from netcontrol.drivers.base import Driver, register_driver


@register_driver
class CatoSocketDriver(Driver):
    """A Cato Socket: SNMP and ICMP only. Every command capability keeps the
    raising default."""

    device_types = ("cato_socket",)
    vendor = "cato"
    display_name = "Cato Socket"
    cli = False
