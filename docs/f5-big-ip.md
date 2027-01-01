# F5 BIG-IP

Add a BIG-IP management address to see the appliance and its peers on the
map. Plexus reads iControl REST without changing the device configuration.
To try it without a device, open **Topology > Sources > Load Sample > F5
BIG-IP**. **Reload Sample** refreshes the same invented pair. Sample data
needs no password and is never collected on a schedule.

## Where it is and what you need

1. As an administrator, open **Topology > Sources > Add Source > F5 BIG-IP**.
2. Give the source a name and an HTTPS management address, for example
   `https://bigip-a.example.com`. Include the port if it differs from 443.
3. Enter a read-only account and password. The account needs API access
   and read rights in the partitions you want to collect. Leave **Login
   provider** at `tmos` unless the account uses another provider.
4. If the management server uses a private certificate authority, paste
   its CA certificate in PEM form. Never paste a private key. Plexus always
   verifies the server certificate.
5. Choose **Add F5 BIG-IP**. Plexus saves the source, checks access and
   starts the first collection. Review the management addresses, choose
   an inventory group and select **Import** to add the selected devices.
   Closing the dialog skips import. Use **Import Devices** on the source
   later. Existing hosts keep their settings.

## Collection and changes

**Collect Now** refreshes the source once. To collect periodically, turn on
**Auto-collect sources** and save the schedule. In **Edit**, leave
**Auto-collect** on and choose an interval of 5 to 1440 minutes, or 0 for
the shared interval. Wait for a running collection to finish before editing
or deleting the source.

The password is stored encrypted. Leave it empty on an edit to keep it.
Changing the address or trusted CA requires entering it again. The first
collection records the **Chassis ID** when available. A different ID stops
collection. After confirming a replacement, clear the ID and save. Editing
the schedule keeps the recorded ID. If another save conflicts with yours,
reopen **Edit** to review the current settings before trying again.
**Delete** removes the source, stored password and collections. Imported
inventory hosts remain.

## Test Login

If the appliance does not report its version in the device list, **Test
Login** also checks access to software volumes and reads the active version.

| Message | What to check |
|---|---|
| User name or password refused | Check both fields and the login provider. |
| Certificate not trusted | Check the host name, expiry and issuing CA. |
| Missing permission | Check API access, the account's role and its partition access. A successful sign-in alone does not prove it can read the devices. |

If the device list cannot be read, the previous snapshot stays on the map.
If only part of a collection fails, open the warning count to see which
read failed.

## Availability and SLA

Open **Monitoring > Availability & SLA > Integrations** and choose
**F5 BIG-IP**. Open a row for outage history and uptime. Under **Configure
> SLA Targets**, choose **Integration**, **F5 BIG-IP** and **Uptime %**.
You can cover everything or choose one of these groups:

| Applies to | How Plexus reads the state |
|---|---|
| Devices | Active and standby are up. Forced offline is degraded, offline is down. |
| Traffic groups and configuration sync | Each floating traffic group has a role per device. Switching between active and standby raises a failover alert even if both stay up. A lone working member is degraded. Pending changes, sync failure and disconnection degrade sync without counting a traffic outage. |
| Virtual servers, pools and pool members | Available is up, temporarily unavailable is degraded, offline is down. A working pool with an enabled member down is degraded. Names include the partition and each member belongs to its own pool. |

Degraded time counts as available. Disabled services, forced-offline members
and unknown health are excluded from uptime. A disabled member does not
lower its pool's state. A failed read leaves the last observation in place;
an unreachable management address does not mark the services down.
Plexus records changes on collection and resolves state alerts on recovery.
An SLA alert resolves when the measured window meets its target again.

Where reported, the service history shows current connections and traffic
in and out, with daily summaries. Traffic is the average in bits per second
between collections. The first reading, a counter reset or a gap over
three hours gives no rate. The source does not measure latency, jitter or loss.

## Limits

New inventory hosts get their status from this source. To ping them
independently, set their monitoring mode to **Ping**. The collection
reports software versions; advisories need manual entry or import.
There is no separate status pass between collections.
Releases before 13.1 are refused when identified.
The sample is based on documentation; live release and role coverage
has not been verified.

## Who can do what

Administrators add, edit, test, import and delete sources. Users with
**Modify** for Topology and unrestricted inventory access can collect
sources and load sample data.

## API

Use the shared [API](api-reference.md) with provider `bigip`. The password
goes in `api_key`; `username`, `login_provider` and `ca_pem` go in `options`.

```text
GET    /api/sources
POST   /api/sources
PUT    /api/sources/{org_ref}
POST   /api/sources/{org_ref}/validate
POST   /api/sources/{org_ref}/build
GET    /api/sources/{org_ref}/importable-devices
POST   /api/sources/{org_ref}/import-devices
POST   /api/sources/sample?provider=bigip
DELETE /api/sources/{org_ref}
```
