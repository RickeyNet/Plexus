# Cisco Catalyst SD-WAN Manager

The read-only collector targets **Manager 20.18.1, single tenant**. It reads
controllers, WAN edges, sites, logical transports and directional tunnels.
This is an initial collector for qualification. It has no **Sources** form,
scheduled collection or public Plexus API yet.

## Where it connects and what you need

Use one Manager HTTPS origin, for example `https://manager.example.com`.
Plexus checks the host name and certificate chain. A private certificate
authority can be supplied as a PEM certificate bundle. A redirect is never
followed. The collector does not connect to individual routers.

Use a dedicated local account. The only POST requests sign in and end the
collector's own session. Manager reads use the session cookie and token.
Browser sign-in and single sign-on are outside this collector.

| Read | Starting permissions to verify on Manager |
|---|---|
| Controller and edge lists | Device Inventory: Controller read and Edge read |
| Device status, transport locations (TLOCs) and BFD sessions | Device Monitoring read |
| Site connectivity | RBAC VPN read for the intended VPNs |

These are proposed read permissions, not a verified minimum. A successful
empty response does not prove the account can see the intended devices.
The access check needs the server and inventory reads and a visible Manager
identity. Conflicting roles for one device disqualify it as evidence of
Manager identity. The check reads the first BFD page only and never requests
additional rights after a refusal.

## How to interpret a collection

- **Device** reachability is Manager's view of the device. An authentication
  failure is unknown. It does not mean the site lost connectivity.
- **Site** connectivity comes from three separate lists: full, partial and
  down. If any list fails, site state is unknown. Every member of a site
  must agree for the site to have a known state. If an edge appears at two
  sites, both sites have unknown connectivity.
- **Transport** means one edge and transport color, not a physical port.
  All BFD sessions down outweigh healthy control connections. Without BFD
  counts, control connections alone can supply a reading, labeled control only.
- **Tunnel** means one direction of a BFD session, including both colors and
  the protocol. A missing return path does not prove a failure.

The collector keeps successful sections when another read fails. A refused
read, broken sequence of pages or missing list is distinct from an empty
list. An incomplete inventory cannot replace a complete one. On session
expiry the collector signs in once more, verifies Manager again and starts
the interrupted read from the beginning. A second expiry stops collection.

## Limits

Each dataset has a four-minute budget, with up to 100 BFD pages of 1,000
rows by default and 16 MiB decoded per response. A Manager rate limit can
delay or stop a pass. Plexus stores the retry deadline for that HTTPS origin,
so a new collection on another process also waits before signing in.
Measurements, alerts, policy and route reads are outside this pass.

The response fields, timestamps and model mappings have not been verified
on a live fabric. The collector retains reported software versions and
distinguishes controller roles and two example edge models. An ambiguous
model stays unclassified. There is no persisted availability, SLA evaluation,
software history or advisory matching from this collector. See
[vendor monitoring coverage](vendor-monitoring-coverage.md).
