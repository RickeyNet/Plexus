# Cisco Catalyst SD-WAN Manager

The read-only collector targets **Manager 20.18.1, single tenant**. It reads
controllers, WAN edges, sites, logical transports and directional tunnels.
Add a live source under **Topology > Sources**, or choose **Load Sample >
Cisco Catalyst SD-WAN** to explore an invented fabric without signing in.
Reloading the sample updates the same entry and never contacts Manager.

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

## Add and manage a source

1. As an administrator, open **Sources > Add Source > Cisco Catalyst SD-WAN**.
   Enter a name, Manager address, user name and password. If needed, paste the
   issuing CA certificates, without private keys.
2. Choose scheduled collection and an interval in minutes. Zero uses the
   default in **Sources**. The global schedule must also be on. You can
   change the interval later or run **Collect Now** with Topology Modify access.
3. Choose **Add Cisco Catalyst SD-WAN**. Plexus saves the source, checks
   access and starts the first collection if the check succeeds. **Test
   Login** on a saved source checks access without publishing a collection.
4. Review the controllers and WAN edges, select the devices and choose an
   inventory group. Nothing is added until you choose **Import**. You can
   close the dialog and return through **Import Devices**. Only devices with
   a unique system IP can be imported. A system IP identifies a device
   within the fabric; it may not be a reachable management address. New
   hosts use source status. Plexus matches an imported host by source and
   device UUID. If another host uses the same address or name, the import
   list shows the conflict and leaves that host alone.
5. Use **Edit** to change settings. Leave the password blank to keep it.
   A change of address or CA requires the password again. Plexus checks new
   login settings before replacing working ones. After a successful login,
   address or CA change, choose **Collect Now** or wait for the next scheduled
   collection before importing. A rejected edit or a schedule change keeps
   the previous device list.
6. **Delete** removes the source, stored password and collections. Imported
   inventory hosts remain.

Plexus encrypts the password and remembers the Manager identity after a
successful check or collection. If a different tenant or unrelated set of
Managers answers, check the address. Add a separate source for a new fabric.

| Message | What to check |
|---|---|
| User name or password refused | Use a local Manager account and re-enter the password. |
| Server certificate not trusted | Check the address, certificate name and expiry, then supply the issuing CA if needed. |
| Account cannot read the inventory | Check the account's read permissions and device scope in the table above. A denied optional read is a warning; other data can still be collected. |

## Who can do what

Managing sources and testing a login require an administrator with Topology
access. Importing devices also requires Inventory access. **Collect Now**
and **Load Sample** require **Modify** for Topology and unrestricted
inventory access.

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
Availability and uptime targets use the stored collection. A failed inventory
read leaves the last successful snapshot in place. Check the collection time
before relying on it. There is no separate fast status check, path quality
measurement, Manager alarm feed, policy or route read.

The response fields, timestamps and model mappings have not been verified
on a live fabric. The collector retains reported software versions and
distinguishes controller roles and two example edge models. An ambiguous
model stays unclassified. **Software Versions** tracks recognized platforms.
Only identified IOS XE edges use the existing Cisco version advisory check;
Manager build suffixes and other product mappings still need qualification. See
[vendor monitoring coverage](vendor-monitoring-coverage.md).

## API

Use `provider: "cisco_sdwan"` with `base_url`, the write-only password in
`api_key`, and `options.username` and optional `options.ca_pem`. The source
schedule fields are `auto_collect` and `collect_interval_seconds`.

```text
GET, POST   /api/sources
PUT, DELETE /api/sources/{id}
POST        /api/sources/{id}/validate
POST        /api/sources/{id}/build
GET         /api/sources/builds/{job_id}
GET         /api/sources/{id}/importable-devices
POST        /api/sources/{id}/import-devices
POST        /api/sources/sample?provider=cisco_sdwan
```
