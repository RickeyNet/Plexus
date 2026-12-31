"""VMware vSphere - reading the inventory of a vCenter or of one ESXi host.

Plexus signs in with a read-only account over the vendor's SOAP service
(``https://<host>/sdk``) and reads the data centers, clusters and standalone
compute resources, hosts, virtual machines, datastores and virtual switches
(the standard switches of each host and the distributed ones). Nothing is
ever changed on the server:

  ``client``     - paced SOAP client: checks the certificate, refuses
                   redirects, sends only the operations in ``READ_METHODS``
  ``collector``  - one pass over the inventory, part by part and page by
                   page; a part that fails is reported and the rest is kept
  ``sample``     - an invented vCenter and ESXi host for tests and previews
  ``source``     - the reader as a source under Sources: its settings, the
                   messages of a failed test, and the snapshot a collection
                   stores (the inventory as read; nothing is drawn)
  ``availability`` - the state of each host, cluster, datastore and virtual
                   machine for the shared availability and SLA tracking

A source is added, tested, collected and removed through
``netcontrol.routes.meraki_topology`` (provider ``vsphere``). Using what a
collection stored (bindings, observations, placement history) is separate
work; the version of each ESXi host and of the vCenter reaches the software
tracker through ``netcontrol.integrations.software.versions.vsphere_devices``.
The design is in
``docs/superpowers/specs/2026-12-29-vsphere-hyper-v-collection-design.md``.
"""
