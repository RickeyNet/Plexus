"""Microsoft Hyper-V - what the Windows agent of a Hyper-V server reports.

Plexus asks a Hyper-V server nothing and holds no Windows password. The
Windows server agent (``deploy/windows/server-agent``) reads the server it
runs on and sends a ``virtualization`` report over the agent's own HTTPS
check-in (``netcontrol.routes.server_agents``): its virtual machines with
their size, virtual disks and adapters, its virtual switches and, on a node
of a failover cluster, the cluster and its nodes.

  ``report``   - the report as the agent sends it, strictly bounded
  ``records``  - pure mapping: what a report says about the virtualization
                 records, which cluster a server claims, who vouches for it
  ``sample``   - invented reports of two cluster nodes and a server on its
                 own, for tests

``netcontrol.routes.hyperv_virtualization`` mirrors the stored reports
(``routes.db.hyperv``, migration 0279) as clusters, member hosts and virtual
machines, under the rules of the vSphere sync. Availability, SLA, measured
values and software tracking of Hyper-V are not built yet; the design is in
``docs/superpowers/specs/2026-12-29-vsphere-hyper-v-collection-design.md``.
"""
