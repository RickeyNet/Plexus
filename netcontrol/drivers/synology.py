"""Synology NAS running DiskStation Manager (DSM).

DSM answers SNMP (the Synology MIBs, enterprise 6574, next to HOST-RESOURCES
and UCD-SNMP) and can run an SSH server, but nothing Plexus runs over SSH
applies to a NAS: there are no show tables, routes, VLANs or a network
running configuration to back up, and DSM is updated from its own Control
Panel. Plexus monitors it over SNMP and ICMP like the other SNMP-only types
and never opens a Netmiko session to it (``cli = False``), so jobs, config
backups, inventory collection, the Upgrades tool and the SSH part of the
monitoring poll skip it. What the poll reads is in
``netcontrol/integrations/synology/snmp.py``; ``docs/synology.md`` has the
setup.
"""

from __future__ import annotations

from netcontrol.drivers.base import Driver, register_driver


@register_driver
class SynologyDsmDriver(Driver):
    """A Synology NAS (DSM): SNMP and ICMP only. Every command capability
    keeps the raising default."""

    device_types = ("synology_dsm",)
    vendor = "synology"
    display_name = "Synology NAS (DSM)"
    cli = False
