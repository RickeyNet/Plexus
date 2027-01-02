"""Device types Plexus maps to Ansible, and which of them the image can run.

One table for the Ansible job backend (``routes/ansible_runner_backend.py``)
and the dynamic inventory (``netcontrol/routes/ansible_inventory.py``): the
Netmiko ``device_type`` of a host becomes the ``ansible_network_os`` of its
inventory entry, and that value names the Ansible collection the host needs.

The Docker image installs those collections from ``requirements-ansible.yml``
(pinned versions), so a playbook starts with no download at run time. A device
type whose collection cannot be used is listed in
``UNSUPPORTED_DEVICE_TYPES`` with the reason, which the job log and
``docs/jobs.md`` show. ``tools/check_ansible_collections.py`` (a CI step)
fails when a mapped device type has neither a pinned collection nor an entry
there.

This module imports nothing, so the check and the image build can load it
without the application's dependencies.
"""

from __future__ import annotations

from collections.abc import Iterable

# Netmiko device_type -> Ansible ansible_network_os.
DEVICE_TYPE_MAP: dict[str, str] = {
    "cisco_ios": "cisco.ios.ios",
    "cisco_xe": "cisco.ios.ios",
    "cisco_nxos": "cisco.nxos.nxos",
    "cisco_nxos_ssh": "cisco.nxos.nxos",
    "cisco_asa": "cisco.asa.asa",
    # FTD's LINA CLI is ASA-shaped - the cisco.asa.asa collection
    # speaks the right show/configure dialect for FMC-managed and
    # FDM-managed FTDs alike.  Native FTD collections exist but
    # target FMC, not the device itself.
    "cisco_ftd": "cisco.asa.asa",
    "cisco_xr": "cisco.iosxr.iosxr",
    "arista_eos": "arista.eos.eos",
    "juniper_junos": "junipernetworks.junos.junos",
    "paloalto_panos": "paloaltonetworks.panos.panos",
    "linux": "linux",
    "linux_ssh": "linux",
    "vyos": "vyos.vyos.vyos",
    "fortinet": "fortinet.fortios.fortios",
    "hp_comware": "community.network.comware",
    "hp_procurve": "community.network.procurve",
    "aruba_procurve": "community.network.procurve",
    "aruba_osswitch": "community.network.procurve",
    "aruba_aoscx": "arubanetworks.aoscx.aoscx",
    "dell_os10": "dellemc.os10.os10",
}

# Device types that connect over plain SSH and use only the modules built
# into Ansible: they need no collection.
SSH_DEVICE_TYPES: frozenset[str] = frozenset({"linux", "linux_ssh"})

# Every other device type connects through this plugin, so its collection is
# needed as soon as one of them is supported.
NETWORK_CLI_CONNECTION = "ansible.netcommon.network_cli"

# Mapped device types an Ansible task cannot manage from the image, with the
# reason (one sentence, shown in the job log). Their collection is not
# installed. Keep docs/jobs.md ("Ansible collections in the image") in step.
_NO_SUCH_PLUGIN = (
    "the community.network collection has no plugin for this platform, "
    "and it is no longer part of the Ansible community package."
)
UNSUPPORTED_DEVICE_TYPES: dict[str, str] = {
    "hp_comware": _NO_SUCH_PLUGIN,
    "hp_procurve": _NO_SUCH_PLUGIN,
    "aruba_procurve": _NO_SUCH_PLUGIN,
    "aruba_osswitch": _NO_SUCH_PLUGIN,
    "paloalto_panos": (
        "the paloaltonetworks.panos collection has no SSH plugin for the connection "
        "Plexus sets, and its modules need a Python library the image does not include."
    ),
}


def inventory_hosts_by_key(hosts: Iterable[dict]) -> dict[str, dict]:
    """Use the same ordered host keys to build a job inventory and read its results."""
    by_key: dict[str, dict] = {}
    for host in hosts:
        address = host.get("ip_address") or ""
        key = host.get("hostname") or address
        if key in by_key:
            key = f"{key}_{address}"
        by_key[key] = host
    return by_key


def map_network_os(device_type: str) -> str:
    """The ``ansible_network_os`` of a Netmiko device type (the type itself
    when it is not mapped)."""
    return DEVICE_TYPE_MAP.get(device_type, device_type)


def ansible_connection(device_type: str) -> str:
    """The Ansible connection plugin of a device type."""
    if device_type in SSH_DEVICE_TYPES:
        return "ssh"
    return NETWORK_CLI_CONNECTION


def collection_of(network_os: str) -> str | None:
    """The collection a fully qualified plugin name belongs to
    (``cisco.ios.ios`` -> ``cisco.ios``); None for a built-in name."""
    parts = network_os.split(".")
    if len(parts) < 3:
        return None
    return ".".join(parts[:2])


def unsupported_notices(device_types: Iterable[str]) -> list[str]:
    """One line per unsupported device type among ``device_types``, for the
    job log, in a stable order."""
    return [
        f"Ansible cannot manage device type {device_type} from this install: "
        f"{UNSUPPORTED_DEVICE_TYPES[device_type]} Its hosts are expected to fail."
        for device_type in sorted(set(device_types) & UNSUPPORTED_DEVICE_TYPES.keys())
    ]
