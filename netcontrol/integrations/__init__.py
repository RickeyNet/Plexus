"""Stateful vendor-API integrations (REST/cloud clients).

Distinct from ``netcontrol.drivers.*``, which are *stateless* command
builders that do no network I/O.  Integrations here own connections,
auth tokens, and sessions - they talk to off-box / on-box management
APIs and normalise the results into Plexus's existing tables so the
monitoring, drift, topology, and compliance engines work unchanged.

One subpackage per vendor or cloud (``meraki``, ``cato``, ``cisco_fdm``,
``fmc``, ``panorama``, ``appgate``, ``opnsense``, ``aws``, ``azure``,
``gcp``, ``vsphere``, ``bigip``; ``apc`` and ``synology`` read SNMP; ``apps`` checks applications
over their HTTP APIs), plus shared parts: software and CVE tracking (``software``, ``os_cves``), path trace
(``pathtrace``) and cross-vendor modules such as ``availability`` and
``http_common``.
"""
