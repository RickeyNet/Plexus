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

This package is the reader only. Storing what it returns (bindings,
observations, placement history), availability and SLA, software tracking
and the source setup screens are separate work described in
``docs/superpowers/specs/2026-12-29-vsphere-hyper-v-collection-design.md``.
"""
